#include "wifi_setup.h"

#include <WiFi.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <Preferences.h>
#include <esp_random.h>
#include <lvgl.h>

#include "lvgl_v8_port.h"
#include "secrets.h"

static constexpr int      MAX_LISTED_NETWORKS = 20;
static constexpr uint32_t JOIN_TIMEOUT_MS = 15000;
// With nobody on the hotspot, re-try the known networks this often: the usual
// reason for landing here is a router that was merely rebooting.
static constexpr uint32_t KNOWN_RETRY_MS = 60000;

static constexpr const char *NVS_NS = "hal";
static constexpr const char *NVS_KEY_SSID = "wifi_ssid";
static constexpr const char *NVS_KEY_PASSWORD = "wifi_pass";

static WebServer s_server(80);
static DNSServer s_dns;

static String s_networks[MAX_LISTED_NETWORKS];
static int    s_network_count = 0;
static String s_wanted_ssid;
static String s_wanted_password;
static bool   s_have_request = false;
static String s_notice;              // shown at the top of the form

static lv_obj_t *s_screen = NULL;    // full-screen setup overlay
static lv_obj_t *s_hint = NULL;      // one line of progress under the QR code

// ---- credentials ---------------------------------------------------------------

static void save_credentials(const String &ssid, const String &password)
{
    Preferences prefs;
    if (!prefs.begin(NVS_NS, false)) return;
    prefs.putString(NVS_KEY_SSID, ssid);
    prefs.putString(NVS_KEY_PASSWORD, password);
    prefs.end();
    Serial.printf("WiFi: saved credentials for %s\n", ssid.c_str());
}

static bool load_credentials(String &ssid, String &password)
{
    Preferences prefs;
    if (!prefs.begin(NVS_NS, true)) return false;
    // isKey first: getString on a missing key logs an error every boot.
    bool have = prefs.isKey(NVS_KEY_SSID);
    if (have) {
        ssid = prefs.getString(NVS_KEY_SSID, "");
        password = prefs.getString(NVS_KEY_PASSWORD, "");
    }
    prefs.end();
    return have && ssid.length() > 0;
}

// `serve` keeps the setup page answering while we wait (hotspot stays up).
static bool join(const String &ssid, const String &password, uint32_t timeout_ms, bool serve)
{
    Serial.printf("WiFi: joining %s\n", ssid.c_str());
    WiFi.begin(ssid.c_str(), password.c_str());
    uint32_t start = millis();
    while (WiFi.status() != WL_CONNECTED && millis() - start < timeout_ms) {
        if (serve) {
            s_dns.processNextRequest();
            s_server.handleClient();
            delay(5);
        } else {
            delay(100);
        }
    }
    if (WiFi.status() == WL_CONNECTED) return true;
    WiFi.disconnect(false);          // give up on this network; leaves any hotspot running
    return false;
}

static bool connect_known(uint32_t timeout_ms_each, bool serve)
{
    String ssid, password;
    if (load_credentials(ssid, password) && join(ssid, password, timeout_ms_each, serve)) return true;
#ifdef WIFI_SSID
    if (strlen(WIFI_SSID) > 0 && ssid != WIFI_SSID && join(WIFI_SSID, WIFI_PASSWORD, timeout_ms_each, serve)) return true;
#endif
    return false;
}

bool wifi_connect_known(uint32_t timeout_ms_each)
{
    WiFi.persistent(false);
    WiFi.mode(WIFI_STA);
    return connect_known(timeout_ms_each, false);
}

// ---- setup page ----------------------------------------------------------------

static String html_escape(const String &text)
{
    String out;
    out.reserve(text.length() + 8);
    for (size_t i = 0; i < text.length(); i++) {
        char c = text[i];
        switch (c) {
        case '&':  out += "&amp;";  break;
        case '<':  out += "&lt;";   break;
        case '>':  out += "&gt;";   break;
        case '"':  out += "&quot;"; break;
        case '\'': out += "&#39;";  break;
        default:   out += c;
        }
    }
    return out;
}

// Strongest first (scanNetworks sorts by RSSI), one entry per name.
static void list_networks()
{
    s_network_count = 0;
    int found = WiFi.scanNetworks();
    for (int i = 0; i < found && s_network_count < MAX_LISTED_NETWORKS; i++) {
        String ssid = WiFi.SSID(i);
        if (ssid.length() == 0) continue;
        bool listed = false;
        for (int k = 0; k < s_network_count; k++) listed = listed || s_networks[k] == ssid;
        if (!listed) s_networks[s_network_count++] = ssid;
    }
    WiFi.scanDelete();
    Serial.printf("WiFi setup: %d networks in range\n", s_network_count);
}

static String page(const String &body)
{
    String html = F(
        "<!doctype html><html><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        "<title>HAL 9000 WiFi</title><style>"
        "body{font-family:system-ui,sans-serif;max-width:26em;margin:1.5em auto;padding:0 1em;background:#111;color:#eee}"
        "h2{color:#ff3c28}"
        "label{display:block;margin:1em 0 .3em;font-weight:600}"
        "select,input{width:100%;box-sizing:border-box;font-size:1.1em;padding:.5em}"
        "button{margin-top:1.4em;width:100%;font-size:1.1em;padding:.7em;background:#b3140a;color:#fff;border:0;border-radius:.3em}"
        ".notice{background:#3a1512;border-left:.3em solid #ff3c28;padding:.7em}"
        "</style></head><body><h2>HAL 9000</h2>");
    html += body;
    html += F("</body></html>");
    return html;
}

static void send_form()
{
    String body;
    if (s_notice.length() > 0) body += "<p class=notice>" + html_escape(s_notice) + "</p>";
    body += F("<form method=post action=/save><label for=pick>WiFi network</label><select id=pick name=pick>");
    for (int i = 0; i < s_network_count; i++) {
        String name = html_escape(s_networks[i]);
        body += "<option value=\"" + name + "\">" + name + "</option>";
    }
    body += F("<option value=''>Other (type it below)</option></select>"
              "<label for=other>Network name, if it is not in the list</label>"
              "<input id=other name=other maxlength=32 autocapitalize=off autocorrect=off>"
              "<label for=pass>Password</label>"
              "<input id=pass name=pass type=password maxlength=63 autocapitalize=off autocorrect=off>"
              "<button>Connect</button></form>");
    s_server.send(200, "text/html", page(body));
}

static void handle_save()
{
    String ssid = s_server.arg("other");
    ssid.trim();
    if (ssid.length() == 0) ssid = s_server.arg("pick");
    if (ssid.length() == 0 || ssid.length() > 32 || s_server.arg("pass").length() > 63) {
        s_notice = "Choose a network, or type its name.";
        send_form();
        return;
    }
    s_wanted_ssid = ssid;
    s_wanted_password = s_server.arg("pass");
    s_have_request = true;
    s_server.send(200, "text/html", page(
        "<p>Trying <b>" + html_escape(ssid) + "</b>.</p>"
        "<p>If it works, this hotspot disappears and HAL's eye returns.</p>"
        "<p>If the display still shows the QR code after half a minute, the "
        "password was wrong: join the hotspot again and retry.</p>"));
}

// Phones probe a known URL after joining; anything but the expected reply
// makes them open the page by themselves.
static void redirect_to_form()
{
    s_server.sendHeader("Location", String("http://") + WiFi.softAPIP().toString() + "/");
    s_server.send(302, "text/plain", "");
}

static void serve_for(uint32_t duration_ms)
{
    uint32_t start = millis();
    while (millis() - start < duration_ms) {
        s_dns.processNextRequest();
        s_server.handleClient();
        delay(5);
    }
}

// ---- QR screen -----------------------------------------------------------------

static void set_hint(const String &text)
{
    if (s_hint == NULL) return;
    lvgl_port_lock(-1);
    lv_label_set_text(s_hint, text.c_str());
    lvgl_port_unlock();
}

// Laid out for the 480px round panel: everything sits inside the circle.
static void show_setup_screen(const char *password)
{
    // Standard WiFi QR payload; phone cameras offer to join from it.
    String payload = String("WIFI:T:WPA;S:") + WIFI_SETUP_AP_NAME + ";P:" + password + ";;";
    const lv_color_t red = lv_color_make(255, 60, 40);
    const lv_color_t pale = lv_color_make(255, 225, 200);

    lvgl_port_lock(-1);
    s_screen = lv_obj_create(lv_scr_act());
    lv_obj_remove_style_all(s_screen);
    lv_obj_set_size(s_screen, LV_PCT(100), LV_PCT(100));
    lv_obj_set_style_bg_color(s_screen, lv_color_black(), 0);
    lv_obj_set_style_bg_opa(s_screen, LV_OPA_COVER, 0);
    lv_obj_clear_flag(s_screen, LV_OBJ_FLAG_SCROLLABLE);

    lv_obj_t *title = lv_label_create(s_screen);
    lv_label_set_text(title, "WiFi setup");
    lv_obj_set_style_text_font(title, &lv_font_montserrat_32, 0);
    lv_obj_set_style_text_color(title, red, 0);
    lv_obj_align(title, LV_ALIGN_CENTER, 0, -178);

    lv_obj_t *qr = lv_qrcode_create(s_screen, 220, lv_color_black(), lv_color_white());
    lv_qrcode_update(qr, payload.c_str(), payload.length());
    lv_obj_set_style_border_color(qr, lv_color_white(), 0);   // quiet zone
    lv_obj_set_style_border_width(qr, 10, 0);
    lv_obj_align(qr, LV_ALIGN_CENTER, 0, -28);

    lv_obj_t *net = lv_label_create(s_screen);
    lv_label_set_text_fmt(net, "%s   /   %s", WIFI_SETUP_AP_NAME, password);
    lv_obj_set_style_text_font(net, &lv_font_montserrat_24, 0);
    lv_obj_set_style_text_color(net, pale, 0);
    lv_obj_align(net, LV_ALIGN_CENTER, 0, 118);

    s_hint = lv_label_create(s_screen);
    lv_label_set_long_mode(s_hint, LV_LABEL_LONG_DOT);
    lv_obj_set_width(s_hint, 300);
    lv_obj_set_style_text_align(s_hint, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(s_hint, "Scan with your phone");
    lv_obj_set_style_text_font(s_hint, &lv_font_montserrat_20, 0);
    lv_obj_set_style_text_color(s_hint, red, 0);
    lv_obj_align(s_hint, LV_ALIGN_CENTER, 0, 156);
    lvgl_port_unlock();
}

static void hide_setup_screen()
{
    lvgl_port_lock(-1);
    if (s_screen) lv_obj_del(s_screen);
    s_screen = NULL;
    s_hint = NULL;
    lvgl_port_unlock();
}

static void stop_hotspot()
{
    s_server.stop();
    s_dns.stop();
    WiFi.softAPdisconnect(true);     // also drops back to station-only mode
}

// ---- the setup loop ------------------------------------------------------------

void wifi_setup_run(void)
{
    WiFi.persistent(false);
    WiFi.mode(WIFI_STA);
    list_networks();

    char password[9];
    snprintf(password, sizeof(password), "%08lu", (unsigned long)(esp_random() % 100000000UL));

    WiFi.mode(WIFI_AP_STA);
    if (!WiFi.softAP(WIFI_SETUP_AP_NAME, password, 1, 0, 2)) {
        Serial.println("WiFi setup: could not start the hotspot; restarting");
        delay(2000);
        ESP.restart();
    }
    Serial.printf("WiFi setup: hotspot %s up at %s\n", WIFI_SETUP_AP_NAME, WiFi.softAPIP().toString().c_str());

    s_notice = "";
    s_have_request = false;
    s_dns.start(53, "*", WiFi.softAPIP());
    s_server.on("/", HTTP_GET, send_form);
    s_server.on("/save", HTTP_POST, handle_save);
    s_server.onNotFound(redirect_to_form);
    s_server.begin();

    show_setup_screen(password);

    int stations = 0;
    uint32_t last_known_try = millis();
    while (true) {
        serve_for(200);

        int now_stations = WiFi.softAPgetStationNum();
        if (now_stations != stations) {
            stations = now_stations;
            set_hint(stations > 0 ? "Phone connected: pick your WiFi" : "Scan with your phone");
        }

        if (s_have_request) {
            s_have_request = false;
            serve_for(1500);         // let the "Trying..." page reach the phone
            set_hint("Joining " + s_wanted_ssid + "...");
            if (join(s_wanted_ssid, s_wanted_password, JOIN_TIMEOUT_MS, true)) {
                save_credentials(s_wanted_ssid, s_wanted_password);
                break;
            }
            s_notice = "Could not join " + s_wanted_ssid + ". Check the password and try again.";
            set_hint("Could not join. Try again");
            last_known_try = millis();
        }

        // Nobody is setting it up: maybe the network we already know is back.
        if (stations == 0 && millis() - last_known_try > KNOWN_RETRY_MS) {
            last_known_try = millis();
            if (connect_known(8000, true)) break;
        }
    }

    Serial.printf("WiFi setup: connected to %s\n", WiFi.SSID().c_str());
    stop_hotspot();
    hide_setup_screen();
}
