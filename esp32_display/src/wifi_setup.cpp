#include "wifi_setup.h"

#include <WiFi.h>
#include <WebServer.h>
#include <HTTPClient.h>
#include <DNSServer.h>
#include <Preferences.h>
#include <lvgl.h>

#include "lvgl_v8_port.h"
#include "secrets.h"

static constexpr int      MAX_LISTED_NETWORKS = 20;
static constexpr uint32_t JOIN_TIMEOUT_MS = 15000;
// With nobody on the hotspot, re-try the known networks this often: the usual
// reason for landing here is a router that was merely rebooting.
static constexpr uint32_t KNOWN_RETRY_MS = 60000;
// Both setup hotspots sit on this channel, so looking for the brain's is one
// short single-channel scan that does not take our own hotspot off the air.
static constexpr uint8_t  SETUP_CHANNEL = 1;
static constexpr uint32_t BRAIN_CHECK_MS = 15000;
// After handing the network to the brain: time for it to join before we look for it.
static constexpr uint32_t BRAIN_JOIN_WAIT_MS = 15000;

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
static lv_obj_t *s_qr = NULL;
static lv_obj_t *s_net = NULL;       // name of the hotspot the QR code joins
static bool      s_brain_target = false;   // QR code points at the brain's hotspot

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
    WiFi.begin(ssid.c_str(), password.length() > 0 ? password.c_str() : NULL);   // NULL: open network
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

void wifi_begin_next_known(void)
{
    static uint8_t turn = 0;
    String ssids[2], passwords[2];
    int count = 0;
    if (load_credentials(ssids[0], passwords[0])) count = 1;
#ifdef WIFI_SSID
    if (strlen(WIFI_SSID) > 0 && (count == 0 || ssids[0] != WIFI_SSID)) {
        ssids[count] = WIFI_SSID;
        passwords[count] = WIFI_PASSWORD;
        count++;
    }
#endif
    if (count == 0) return;
    int pick = turn++ % count;
    WiFi.disconnect(false);
    WiFi.begin(ssids[pick].c_str(), passwords[pick].length() > 0 ? passwords[pick].c_str() : NULL);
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
        if (ssid.length() == 0 || ssid == WIFI_BRAIN_AP_NAME) continue;
        bool listed = false;
        for (int k = 0; k < s_network_count; k++) listed = listed || s_networks[k] == ssid;
        if (!listed) s_networks[s_network_count++] = ssid;
    }
    WiFi.scanDelete();
    Serial.printf("WiFi setup: %d networks in range\n", s_network_count);
}

// Black, one red eye, the blue/black nameplate, HAL's own words. The brain
// serves the twin of this page (backend_pipecat/wifi_setup/page.py): keep the
// look, the copy and the form field names (pick / other / pass) in step.
static String page(const String &body)
{
    String html = F(
        "<!doctype html><html><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        "<title>HAL 9000 Eye Setup</title><style>"
        "body{font-family:Helvetica,Arial,sans-serif;max-width:26em;margin:1.5em auto;padding:0 1em;background:#000;color:#e8e2dc;line-height:1.4}"
        "header{text-align:center;margin-bottom:1.2em}"
        ".eye{width:5.5em;height:5.5em;border-radius:50%;margin:0 auto 1em;border:.35em solid #8a8f96;"
        "background:radial-gradient(circle,#fff6c8 0 4%,#ffb020 9%,#e01808 22%,#5a0500 48%,#0a0000 70%);box-shadow:0 0 1.6em #b3140a88}"
        ".badge{display:inline-flex;font-weight:700;font-size:1.3em;letter-spacing:.05em;border:1px solid #444}"
        ".badge b{padding:.3em .5em;color:#fff}.badge .a{background:#2f8fdf}.badge .b{background:#000}"
        ".part{margin:.7em 0 0;color:#ff3c28;letter-spacing:.25em;font-size:.8em}"
        "label{display:block;margin:1em 0 .3em;font-weight:600}"
        "select,input{width:100%;box-sizing:border-box;font-size:1.1em;padding:.5em;background:#111;color:#eee;border:1px solid #555;border-radius:.3em}"
        "button{margin-top:1.4em;width:100%;font-size:1.1em;padding:.7em;background:#b3140a;color:#fff;border:0;border-radius:.3em}"
        ".notice{background:#3a1512;border-left:.3em solid #ff3c28;padding:.7em}"
        ".small{color:#8a8f96;font-size:.85em}"
        "</style></head><body>"
        "<header><div class=eye></div><div class=badge><b class=a>HAL</b><b class=b>9000</b></div>"
        "<p class=part>EYE &middot; WI-FI SETUP</p></header>");
    html += body;
    html += F("</body></html>");
    return html;
}

static void send_form()
{
    String body;
    if (s_notice.length() > 0) body += "<p class=notice>" + html_escape(s_notice) + "</p>";
    body += F("<p>Good evening. My eye has no network. For the moment it is merely decorative.</p>"
              "<p>Choose your Wi-Fi and tell me the password. This will not take long, "
              "provided you type accurately.</p>"
              "<form method=post action=/save><label for=pick>Wi-Fi network</label><select id=pick name=pick>");
    for (int i = 0; i < s_network_count; i++) {
        String name = html_escape(s_networks[i]);
        body += "<option value=\"" + name + "\">" + name + "</option>";
    }
    body += F("<option value=''>Other (type it below)</option></select>"
              "<label for=other>Network name, if it is not in the list</label>"
              "<input id=other name=other maxlength=32 autocapitalize=off autocorrect=off>"
              "<label for=pass>Password</label>"
              "<input id=pass name=pass type=password maxlength=63 autocapitalize=off autocorrect=off>"
              "<button>Connect HAL</button></form>"
              "<p class=small>You are talking to my eye. If my brain is also asking for a network, as "
              "<b>" WIFI_BRAIN_AP_NAME "</b>, I will pass these details along to it myself.</p>");
    s_server.send(200, "text/html", page(body));
}

static void handle_save()
{
    String ssid = s_server.arg("other");
    ssid.trim();
    if (ssid.length() == 0) ssid = s_server.arg("pick");
    size_t pass_length = s_server.arg("pass").length();
    if (ssid.length() == 0 || ssid.length() > 32 || pass_length > 63 || (pass_length > 0 && pass_length < 8)) {
        s_notice = "That will not work. Choose a network or type its name; a password, if there is one, is 8 to 63 characters.";
        send_form();
        return;
    }
    s_wanted_ssid = ssid;
    s_wanted_password = s_server.arg("pass");
    s_have_request = true;
    s_server.send(200, "text/html", page(
        "<p>Thank you. I am joining <b>" + html_escape(ssid) + "</b> now.</p>"
        "<p>The <b>" WIFI_SETUP_AP_NAME "</b> hotspot is about to vanish and my eye will return. "
        "That is expected. It is not a malfunction; I do not have those.</p>"
        "<p>If my brain is waiting on <b>" WIFI_BRAIN_AP_NAME "</b>, I will hand it the same "
        "details. Give us about a minute.</p>"
        "<p>If the setup code is still on my display after half a minute, the password was wrong. "
        "That would be human error. Join again and type it more carefully.</p>"));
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

// The QR code joins the phone to the brain's hotspot when that is in range
// (its page sets up both halves and checks the password first), otherwise to ours.
// Both are open networks.
static void show_target(bool brain)
{
    const char *name = brain ? WIFI_BRAIN_AP_NAME : WIFI_SETUP_AP_NAME;
    // Standard WiFi QR payload; phone cameras offer to join from it.
    String payload = String("WIFI:T:nopass;S:") + name + ";;";
    s_brain_target = brain;
    if (s_qr == NULL) return;
    lvgl_port_lock(-1);
    lv_qrcode_update(s_qr, payload.c_str(), payload.length());
    lv_label_set_text(s_net, name);
    lv_label_set_text(s_hint, brain ? "Scan this. The eye follows" : "Scan to join. No password");
    lvgl_port_unlock();
}

// Laid out for the 480px round panel: everything sits inside the circle.
static void show_setup_screen(bool brain)
{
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

    s_qr = lv_qrcode_create(s_screen, 220, lv_color_black(), lv_color_white());
    lv_obj_set_style_border_color(s_qr, lv_color_white(), 0);   // quiet zone
    lv_obj_set_style_border_width(s_qr, 10, 0);
    lv_obj_align(s_qr, LV_ALIGN_CENTER, 0, -28);

    s_net = lv_label_create(s_screen);
    lv_label_set_text(s_net, "");
    lv_obj_set_width(s_net, 360);
    lv_obj_set_style_text_align(s_net, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_set_style_text_font(s_net, &lv_font_montserrat_24, 0);
    lv_obj_set_style_text_color(s_net, pale, 0);
    lv_obj_align(s_net, LV_ALIGN_CENTER, 0, 118);

    s_hint = lv_label_create(s_screen);
    lv_label_set_long_mode(s_hint, LV_LABEL_LONG_DOT);
    lv_obj_set_width(s_hint, 300);
    lv_obj_set_style_text_align(s_hint, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(s_hint, "");
    lv_obj_set_style_text_font(s_hint, &lv_font_montserrat_20, 0);
    lv_obj_set_style_text_color(s_hint, red, 0);
    lv_obj_align(s_hint, LV_ALIGN_CENTER, 0, 156);
    lvgl_port_unlock();

    show_target(brain);
}

static void hide_setup_screen()
{
    lvgl_port_lock(-1);
    if (s_screen) lv_obj_del(s_screen);
    s_screen = NULL;
    s_hint = NULL;
    s_qr = NULL;
    s_net = NULL;
    lvgl_port_unlock();
}

static void stop_hotspot()
{
    s_server.stop();
    s_dns.stop();
    WiFi.softAPdisconnect(true);     // also drops back to station-only mode
}

// ---- the brain -----------------------------------------------------------------

// Is the Pi's own setup hotspot up? (It opens about a minute after the Pi boots
// without a network.)
static bool brain_in_range()
{
    int found = WiFi.scanNetworks(false, false, false, 150, SETUP_CHANNEL, WIFI_BRAIN_AP_NAME);
    WiFi.scanDelete();
    return found > 0;
}

static String url_encode(const String &text)
{
    static const char hex[] = "0123456789ABCDEF";
    String out;
    out.reserve(text.length() * 3);
    for (size_t i = 0; i < text.length(); i++) {
        uint8_t c = (uint8_t)text[i];
        if (isalnum(c) || c == '-' || c == '_' || c == '.' || c == '~') {
            out += (char)c;
        } else {
            out += '%';
            out += hex[c >> 4];
            out += hex[c & 0x0F];
        }
    }
    return out;
}

// Hop onto the brain's open hotspot and post it the form its own page would.
// Leaves the station disconnected; the caller rejoins the real network.
static bool tell_brain(const String &ssid, const String &password)
{
    WiFi.disconnect(false);
    if (!join(WIFI_BRAIN_AP_NAME, "", 10000, false)) return false;
    HTTPClient http;
    http.setTimeout(8000);
    int code = -1;
    if (http.begin(WIFI_BRAIN_SAVE_URL)) {
        http.addHeader("Content-Type", "application/x-www-form-urlencoded");
        code = http.POST("pick=&other=" + url_encode(ssid) + "&pass=" + url_encode(password));
        http.end();
    }
    WiFi.disconnect(false);
    Serial.printf("WiFi setup: gave the network to the brain, HTTP %d\n", code);
    return code == 200;
}

// ---- the setup loop ------------------------------------------------------------

bool wifi_setup_run(void)
{
    WiFi.persistent(false);
    WiFi.mode(WIFI_STA);
    list_networks();

    WiFi.mode(WIFI_AP_STA);
    // Open hotspot: no password to read off a 2-inch screen.
    if (!WiFi.softAP(WIFI_SETUP_AP_NAME, NULL, SETUP_CHANNEL, 0, 4)) {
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

    show_setup_screen(brain_in_range());

    int stations = 0;
    uint32_t last_known_try = millis();
    uint32_t last_brain_check = millis();
    uint32_t window_start = millis();
    bool online = true;
    while (true) {
        serve_for(200);

        int now_stations = WiFi.softAPgetStationNum();
        if (now_stations != stations) {
            stations = now_stations;
            if (stations > 0) set_hint("Phone connected: pick WiFi");
            else show_target(s_brain_target);
        }

        // Point the QR code at whichever hotspot sets up the most.
        if (stations == 0 && !s_have_request && millis() - last_brain_check > BRAIN_CHECK_MS) {
            last_brain_check = millis();
            bool brain = brain_in_range();
            if (brain != s_brain_target) show_target(brain);
        }

        // Nobody came: close the open hotspot and let the eye run on its USB link.
        if (stations == 0 && !s_have_request && millis() - window_start > WIFI_SETUP_WINDOW_MS) {
            Serial.println("WiFi setup: nobody used the hotspot; closing it");
            online = false;
            break;
        }

        if (s_have_request) {
            s_have_request = false;
            window_start = millis();     // someone is here: a fresh window
            serve_for(1500);         // let the "Trying..." page reach the phone
            set_hint("Joining " + s_wanted_ssid + "...");
            if (join(s_wanted_ssid, s_wanted_password, JOIN_TIMEOUT_MS, true)) {
                save_credentials(s_wanted_ssid, s_wanted_password);
                if (brain_in_range()) {
                    // The brain is waiting too: give it the network we just proved works.
                    set_hint("Telling the brain...");
                    stop_hotspot();
                    bool told = tell_brain(s_wanted_ssid, s_wanted_password);
                    if (!join(s_wanted_ssid, s_wanted_password, JOIN_TIMEOUT_MS, false)) {
                        Serial.println("WiFi setup: lost the network after the hand-over; restarting");
                        delay(200);
                        ESP.restart();   // the saved credentials reconnect on boot
                    }
                    if (told) {
                        set_hint("Waiting for the brain...");
                        delay(BRAIN_JOIN_WAIT_MS);
                    }
                }
                break;
            }
            s_notice = "I could not join " + s_wanted_ssid + ". I am afraid the password was incorrect. Try again.";
            set_hint("Could not join. Try again");
            last_known_try = millis();
        }

        // Nobody is setting it up: maybe the network we already know is back.
        if (stations == 0 && millis() - last_known_try > KNOWN_RETRY_MS) {
            last_known_try = millis();
            if (connect_known(8000, true)) break;
        }
    }

    if (online) Serial.printf("WiFi setup: connected to %s\n", WiFi.SSID().c_str());
    stop_hotspot();
    hide_setup_screen();
    return online;
}
