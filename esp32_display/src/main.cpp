/*
 * HAL 9000 Display Interface
 * For VIEWE 2.1" Round Touch Knob Display (UEDX48480021-MD80ET)
 *
 * Features:
 * - Movie-accurate HAL 9000 eye with gradient rings and smooth pulsing
 * - State-based color shifts (idle, listening, speaking)
 * - Live WebSocket stream from the Pi: instant state changes, and an eye that
 *   pulses with HAL's actual voice and stirs when it hears you (HTTP poll fallback)
 * - The same stream over USB serial when plugged into the Pi (preferred: ~1 ms, no WiFi)
 * - Over-the-air firmware updates (ArduinoOTA, password in secrets.h)
 * - Looks at people: face position from the Pi drives a two-layer parallax gaze
 * - No WiFi? Opens the open "HAL 9000 Eye Setup" hotspot and shows a QR code for phone setup
 * - Face display mode with red-filtered JPEG streaming from Pi
 */

#include <Arduino.h>
#include <WiFi.h>
#include <ESPmDNS.h>
#include <ArduinoOTA.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <esp_display_panel.hpp>
#include <lvgl.h>
#include <TJpg_Decoder.h>
#include <WebSocketsClient.h>
#include <esp_task_wdt.h>
#include "lvgl_v8_port.h"
#include "secrets.h"
#include "wifi_setup.h"

using namespace esp_panel::drivers;
using namespace esp_panel::board;

// Display dimensions
#define SCREEN_WIDTH      480
#define SCREEN_HEIGHT     480
#define CENTER_X          240
#define CENTER_Y          240

// HAL eye renderer - procedural radial framebuffer (smooth, high-res, dithered).
// The eye is drawn per-pixel into a full-screen canvas so it fills the round display.
#define EYE_CANVAS_SIZE   480          // framebuffer is EYE_CANVAS_SIZE^2 (full screen)
#define EYE_CANVAS_CENTER 240          // center of that canvas
#define EYE_PROFILE_MAX   245          // radial color profile covers r in [0, EYE_PROFILE_MAX)
#define EYE_DIST_OUTSIDE  255          // LUT sentinel: pixel lies outside the eye -> black

// Nominal eye geometry (radius in pixels from the canvas center). Sized so the glow
// reaches the edge of the 480px round display.
#define EYE_R_CORE   18.0f             // white-hot core (dilates with the animation)
#define EYE_R_HALO   46.0f             // gold halo
#define EYE_R_LENS   196.0f            // outer edge of the solid lens
#define EYE_R_GLOW   236.0f            // soft glow fades to black by here (near the rim)

// On-screen content rotation to compensate for a physically rotated mount.
// The status text is drawn on a canvas image (not a label) so it can actually be
// rotated at LV_COLOR_DEPTH 16. This one knob both rotates the text upright for
// the viewer AND swings it to the viewer's "6 o'clock" (under the eye).
// Increase to rotate the text clockwise in screen space / swing it further; the
// eye is radially symmetric so it's unaffected. 0 = no compensation: text upright
// at true screen bottom, under the eye (correct for a straight mount).
#define UI_ROTATION_DEG   0.0f
#define UI_LABEL_RADIUS   150.0f       // distance of the status text from center

// Display modes
enum DisplayMode {
    MODE_EYE,
    MODE_FACE
};

// Which animation the eye is currently playing.
enum EyeState {
    EYE_IDLE,
    EYE_LISTENING,
    EYE_THINKING,
    EYE_SPEAKING
};

// Procedural eye framebuffer + distance LUT (both in PSRAM)
// The eye is drawn straight into LVGL's draw buffer, which with full refresh is
// the panel's back framebuffer: no intermediate canvas. Every byte a frame
// moves through PSRAM competes with the panel's scan-out DMA, and starving
// that DMA shows up as horizontal lines; the old canvas cost an extra 460 KB
// written plus 460 KB read per frame.
static lv_obj_t  *eye_obj = NULL;
// Distance from the center for one quadrant (|dx|, |dy| < EYE_Q), in internal
// RAM when it fits: 64 KB read per frame there instead of 230 KB from PSRAM.
#define EYE_Q             256
static uint8_t    *eye_dist = NULL;     // EYE_Q^2, EYE_DIST_OUTSIDE = black
// Per-frame render inputs, computed by update_hal_eye(), used by the draw event.
static uint8_t profR[256], profG[256], profB[256];
static int eye_ox_out = 0, eye_oy_out = 0, eye_ox_in = 0, eye_oy_in = 0;
static int eye_gcx = EYE_CANVAS_CENTER, eye_gcy = EYE_CANVAS_CENTER;
static bool eye_frame_ready = false;
// Status text: drawn onto a rotatable canvas image (a label can't rotate at
// 16-bit color), so the recognized name reads upright on the tilted mount.
#define STATUS_CANVAS_W   400
#define STATUS_CANVAS_H   72
static lv_obj_t  *status_canvas = NULL;
static lv_color_t *status_buffer = NULL;  // TRUE_COLOR_ALPHA, PSRAM

// Redraw the status canvas with new text: clear to transparent, red text
// centered directly over the eye (no backing). Rotation/position are set once on the object (see setup).
// Callers must already hold the LVGL lock.
static void set_status_text(const char *txt)
{
    if (status_canvas == NULL) return;

    // Largest font that keeps the text on ONE line inside the round screen. At
    // 48 px a long status ("HAL 9000 Online") wrapped to two lines, taller than
    // the canvas, and was clipped top and bottom. The limit is the width of the
    // circle where the text sits (UI_LABEL_RADIUS below center), less a margin.
    static const lv_font_t *const fonts[] = {
        &lv_font_montserrat_48, &lv_font_montserrat_32, &lv_font_montserrat_24, &lv_font_montserrat_20,
    };
    const float edge_y = UI_LABEL_RADIUS + 30.0f;            // lower edge of the text line
    lv_coord_t max_w = (lv_coord_t)(2.0f * sqrtf(240.0f * 240.0f - edge_y * edge_y)) - 16;
    if (max_w > STATUS_CANVAS_W) max_w = STATUS_CANVAS_W;
    const lv_font_t *font = fonts[sizeof(fonts) / sizeof(fonts[0]) - 1];
    lv_point_t sz = {0, 0};
    for (size_t i = 0; i < sizeof(fonts) / sizeof(fonts[0]); i++) {
        lv_txt_get_size(&sz, txt, fonts[i], 0, 0, LV_COORD_MAX, LV_TEXT_FLAG_NONE);   // unwrapped width
        if (sz.x <= max_w) { font = fonts[i]; break; }
    }
    lv_txt_get_size(&sz, txt, font, 0, 0, LV_COORD_MAX, LV_TEXT_FLAG_NONE);

    lv_canvas_fill_bg(status_canvas, lv_color_black(), LV_OPA_TRANSP);

    lv_draw_label_dsc_t ldsc;
    lv_draw_label_dsc_init(&ldsc);
    ldsc.color = lv_color_make(255, 60, 40);
    ldsc.font = font;
    ldsc.align = LV_TEXT_ALIGN_CENTER;
    lv_canvas_draw_text(status_canvas, 0, (STATUS_CANVAS_H - sz.y) / 2,
                        STATUS_CANVAS_W, &ldsc, txt);
}

// Show status text, redrawing only when it changes. Takes the LVGL lock itself.
static String status_shown = "";
static void show_status(const char *txt)
{
    if (status_shown == txt) return;
    status_shown = txt;
    lvgl_port_lock(-1);
    set_status_text(txt);
    lvgl_port_unlock();
}

// Animation state (set by the network poll, read by the LVGL render timer)
static EyeState eye_state = EYE_IDLE;
static EyeState eye_state_prev = EYE_IDLE;
static unsigned long eye_accent_t0 = 0; // when the state last changed -> drives the accent ring

// Tunables for one eye "animation". The renderer eases the live values toward the
// target for the active state, so state changes morph smoothly instead of snapping.
struct EyeParams {
    float hotR, hotG;        // lens "hot" color
    float coreR;             // base core radius
    float breatheSpeed, breatheAmp;
    float waveAmp, waveFreq, waveSpeed, waveDir;  // ripple: dir +1 inward, -1 outward
    float glowLevel, jitter, glintSpeed;
};
// Live (eased) parameters; initialized to the idle animation.
static EyeParams eye_cur = {230.f, 18.f, 13.f, 0.0012f, 0.14f, 0.06f, 1.3f, 0.0016f, 1.f, 0.92f, 0.f, 0.0006f};

// ---- Emotion overlay: HAL's attitude, sent by the backend ------------------
// When set it overrides the base state's color/motion so the eye reflects what
// HAL just said (snarky, amused, ominous...). EMO_NONE falls back to the state.
enum Emotion { EMO_NONE, EMO_SNARKY, EMO_AMUSED, EMO_OMINOUS, EMO_PLEASED, EMO_CONFUSED, EMO_ALERT };
static Emotion emotion = EMO_NONE;
static Emotion emotion_prev = EMO_NONE;

static Emotion emotion_from_str(const String &s) {
    if (s == "snarky")   return EMO_SNARKY;
    if (s == "amused")   return EMO_AMUSED;
    if (s == "ominous")  return EMO_OMINOUS;
    if (s == "pleased")  return EMO_PLEASED;
    if (s == "confused") return EMO_CONFUSED;
    if (s == "alert")    return EMO_ALERT;
    return EMO_NONE;
}

// ---- Gaze: the eye looks at people -------------------------------------------
// Rendered as two layers that slide by different amounts: the hot core + halo
// (deep in the lens) move the most, the lens body a little, and the specular
// glint (the front glass) almost not at all. That parallax is what gives the
// eye depth and makes it read as *looking* rather than sliding.
#define GAZE_TRACK_PX   18.0f       // gaze units (px) at the edge of the camera's view
#define GAZE_INNER_GAIN 1.6f        // core + halo layer travel per gaze unit
#define GAZE_OUTER_GAIN 0.5f        // lens body layer travel per gaze unit
#define EYE_IN_N        48          // inner-layer profile entries (covers r < EYE_R_HALO)
#define EYE_IN_FEATHER  12.0f       // px over which the inner layer fades into the lens
static uint8_t inR[EYE_IN_N], inG[EYE_IN_N], inB[EYE_IN_N], inA[EYE_IN_N];   // inner-layer profile
static float gaze_cur_x = 0, gaze_cur_y = 0;    // applied gaze (eased), in gaze units
static float gaze_tgt_x = 0, gaze_tgt_y = 0;    // desired gaze
// Face position from the backend stream: x,y in -1..1 (screen space), 0 = no face.
static volatile float gaze_live_x = 0.0f, gaze_live_y = 0.0f;
static volatile unsigned long gaze_live_at = 0;
static unsigned long gaze_next_move = 0;        // when to pick a new idle target
static unsigned long snark_roll_t0 = 0;         // snarky eye-roll cycle

// ---- Blink: a quick collapse of brightness + core --------------------------
static unsigned long blink_t0 = 0;              // start of the current blink (0 = none)
static unsigned long blink_next = 0;            // when the next blink begins
static int blink_queue = 0;                     // remaining follow-up blinks (double-blink)

// ---- Focus lock: a brief flare when a known face is acquired ----------------
static unsigned long focus_t0 = 0;              // start of focus flare (0 = none)

// Per-frame outputs of update_eye_expression(), applied during the render.
static float blink_mul = 1.0f;                  // brightness/core multiplier (blink dip)
static float focus_flare = 0.0f;                // additive brightness bump on recognition
static float focus_constrict = 1.0f;            // core radius multiplier on recognition

// ---- Debug overrides from the :8080 dashboard ---------------------------------
// {"dbg": {...}} on the stream replaces the whole set ({"dbg": {}} clears it);
// {"act": "blink"|"focus"|"accent"} fires a one-shot. Written by the network
// task under the LVGL lock, read by the render (which runs under that lock).
enum EyePattern { PAT_EYE, PAT_BLACK, PAT_WHITE, PAT_RED, PAT_GREEN, PAT_BLUE,
                  PAT_BARS, PAT_RAMP, PAT_GRID, PAT_SCROLL };
// Effects that can be switched off (bit set in dbg_off = effect disabled).
#define FX_BLINK    (1u << 0)
#define FX_FLICKER  (1u << 1)    // the occasional brief dim
#define FX_BREATHE  (1u << 2)
#define FX_RIPPLE   (1u << 3)
#define FX_GLINT    (1u << 4)
#define FX_ACCENT   (1u << 5)    // ring on state/mood change
#define FX_WANDER   (1u << 6)    // idle gaze wander
#define FX_AUDIO    (1u << 7)    // live voice/mic reactivity
#define FX_JITTER   (1u << 8)    // synthetic speech flicker
#define FX_CORE     (1u << 9)    // core shimmer
#define FX_FOCUS    (1u << 10)   // recognition flare
#define FX_GAZE     (1u << 11)   // all gaze motion (eye stays centered)
static const struct { const char *name; uint32_t bit; } FX_NAMES[] = {
    {"blink", FX_BLINK}, {"flicker", FX_FLICKER}, {"breathe", FX_BREATHE}, {"ripple", FX_RIPPLE},
    {"glint", FX_GLINT}, {"accent", FX_ACCENT}, {"wander", FX_WANDER}, {"audio", FX_AUDIO},
    {"jitter", FX_JITTER}, {"core", FX_CORE}, {"focus", FX_FOCUS}, {"gaze", FX_GAZE},
};
static EyePattern dbg_pattern = PAT_EYE;
static int   dbg_state = -1;                // forced EyeState, -1 = follow HAL
static int   dbg_emotion = -1;              // forced Emotion, -1 = follow HAL
static bool  dbg_gaze_fixed = false;
static float dbg_gx = 0.f, dbg_gy = 0.f;    // -1..1
static float dbg_speed = 1.0f;              // animation time scale, 0 = frozen
static float dbg_bright = 1.0f;             // brightness multiplier
static uint32_t dbg_off = 0;                // FX_* bits switched off
static bool  dbg_levels = false;            // simulate voice/mic loudness
static float dbg_v = 0.f, dbg_m = 0.f;
static volatile bool act_blink = false, act_focus = false, act_accent = false;
// Render stats, reported in the USB heartbeat once a second.
static volatile uint32_t st_frames = 0, st_paint_us = 0, st_blinks = 0, st_flicks = 0;
// Animation clock (ms): real time scaled by dbg_speed. Every animation timer
// (blink, focus, accent, wander) runs on it, so slow motion slows all of it.
static volatile unsigned long anim_ms = 1;
static volatile bool focus_pending = false;  // set by the network task on a new face

// ---- Live stream from the backend (WebSocket /api/hal/ws) -------------------
// Pushes display state the moment it changes plus voice/mic loudness at ~25 Hz.
// While it is down the 1 Hz HTTP poll takes over and the eye falls back to its
// synthetic speech flicker.
static WebSocketsClient ws;
static bool ws_started = false;
static volatile bool ws_connected = false;
static volatile float lvl_voice_tgt = 0.0f;     // HAL's voice loudness 0..1 (as it plays)
static volatile float lvl_mic_tgt = 0.0f;       // mic loudness 0..1
// The same stream also arrives over USB serial when the display is plugged into
// the Pi. It is preferred while it is alive (a message within the last 3 s);
// the WebSocket stays connected as the fallback and is ignored meanwhile.
static volatile unsigned long usb_rx_at = 0;    // millis() of the last valid USB message, 0 = never
static inline bool usb_live(void)    { return usb_rx_at != 0 && millis() - usb_rx_at < 3000; }
static inline bool stream_live(void) { return ws_connected || usb_live(); }
// Render-side, eased copies (fast attack, slower release) + "how much is HAL speaking".
static float lvl_voice = 0.0f, lvl_mic = 0.0f, speak_w = 0.0f;

// ---- Over-the-air update -----------------------------------------------------
#define OTA_HOSTNAME "hal-display"
static bool ota_started = false;
// The setup hotspot's window ran out with no network: the eye runs on the USB
// link alone and keeps trying the known networks in the background.
static bool wifi_offline = false;
#define WIFI_OFFLINE_RETRY_MS 60000UL
static volatile bool ota_in_progress = false;   // network task does nothing but the upload
// The eye render eats most of a core; it is paused while flashing and during WiFi setup.
static volatile bool render_paused = false;
// Off WiFi this long while running -> restart, which retries the known networks
// and falls back to the phone setup screen.
#define WIFI_LOST_RESTART_MS 180000UL

// Face display objects
static lv_obj_t *face_canvas = NULL;
static lv_color_t *face_buffer = NULL;

// Animation state
static unsigned long last_display_check = 0;
static unsigned long last_frame_fetch = 0;

// HAL state from backend
static String hal_state = "idle";
static bool hal_listening = false;
static bool hal_speaking = false;
static DisplayMode current_mode = MODE_EYE;
static String current_person = "";

// API settings from secrets.h
String api_host = HAL_API_HOST;
int api_port = HAL_API_PORT;

// JPEG decoding variables
static bool jpeg_decode_success = false;

// Forward declarations
void create_hal_eye(void);
void create_face_display(void);
void update_hal_eye(lv_timer_t *timer);
static void eye_draw_event(lv_event_t *e);
void check_display_state(void);
void apply_display_state(JsonDocument &doc);
void fetch_face_frame(void);
void show_eye_mode(void);
void show_face_mode(void);
static void net_task(void *arg);
static void on_ws_event(WStype_t type, uint8_t *payload, size_t length);
static bool handle_stream_message(const char *payload, size_t length);
static void usb_link_poll(void);
bool tft_output(int16_t x, int16_t y, uint16_t w, uint16_t h, uint16_t* bitmap);

// JPEG decoder callback - draws to LVGL canvas
bool tft_output(int16_t x, int16_t y, uint16_t w, uint16_t h, uint16_t* bitmap) {
    if (face_canvas == NULL || face_buffer == NULL) return false;

    // Copy decoded pixels to canvas buffer
    for (int j = 0; j < h; j++) {
        for (int i = 0; i < w; i++) {
            int px = x + i;
            int py = y + j;
            if (px < SCREEN_WIDTH && py < SCREEN_HEIGHT) {
                face_buffer[py * SCREEN_WIDTH + px].full = bitmap[j * w + i];
            }
        }
    }
    return true;
}

void setup()
{
    Serial.begin(115200);
    Serial.setTxTimeoutMs(0);            // never block on logging when nobody reads the USB port
    delay(2000);
    Serial.println("\n\n========================================");
    Serial.println("HAL 9000 Display Starting...");
    Serial.println("========================================");

    // Initialize board
    Serial.println("Creating board object...");
    Board *board = new Board();
    Serial.println("Board created, calling init...");
    if (!board->init()) {
        Serial.println("ERROR: Board init failed!");
    }
    Serial.println("Board init done");

#if LVGL_PORT_AVOID_TEARING_MODE
    auto lcd = board->getLCD();
    lcd->configFrameBufferNumber(LVGL_PORT_DISP_BUFFER_NUM);
#if ESP_PANEL_DRIVERS_BUS_ENABLE_RGB && CONFIG_IDF_TARGET_ESP32S3
    auto lcd_bus = lcd->getBus();
    if (lcd_bus->getBasicAttributes().type == ESP_PANEL_BUS_TYPE_RGB) {
        // The panel scans out of PSRAM through these internal-RAM bounce buffers;
        // when the CPU hogs PSRAM and they run dry, the panel shows horizontal
        // lines. 20 rows of slack (stock: 10), and a 14 MHz pixel clock (stock 16,
        // ~47 Hz refresh, still above the eye's 30 fps) to take less bandwidth.
        static_cast<BusRGB *>(lcd_bus)->configRGB_BounceBufferSize(lcd->getFrameWidth() * 20);
        static_cast<BusRGB *>(lcd_bus)->configRGB_FreqHz(14 * 1000 * 1000);
    }
#endif
#endif
    Serial.println("Calling board->begin()...");
    if (!board->begin()) {
        Serial.println("ERROR: board->begin() failed!");
    }
    Serial.println("Board started successfully");

    // Initialize LVGL
    Serial.println("Initializing LVGL...");
    lvgl_port_init(board->getLCD(), board->getTouch());
    Serial.println("LVGL initialized");

    // Initialize TJpg_Decoder
    TJpgDec.setJpgScale(1);
    TJpgDec.setSwapBytes(true);
    TJpgDec.setCallback(tft_output);

    // Create UI elements
    Serial.println("Creating HAL 9000 eye");
    lvgl_port_lock(-1);
    create_hal_eye();
    create_face_display();
    lvgl_port_unlock();

    // Connect to WiFi: a known network (saved by the setup page, or secrets.h),
    // otherwise the phone setup flow - open "HAL 9000 Eye Setup" hotspot + QR code on screen.
    Serial.println("Connecting to WiFi...");
    // Build with -DHAL_FORCE_WIFI_SETUP to exercise the setup screen on a working network.
#ifdef HAL_FORCE_WIFI_SETUP
    const bool force_setup = true;
#else
    const bool force_setup = false;
#endif
    if (force_setup || !wifi_connect_known()) {
        Serial.println("No known WiFi in reach; starting phone setup");
        render_paused = true;            // leave the CPU to the setup page
        wifi_offline = !wifi_setup_run();   // blocks until online, or the hotspot's 15 minutes are up
        render_paused = false;
    }
    if (wifi_offline) {
        Serial.println("No WiFi after the setup window; running on the USB link alone");
    } else {
    WiFi.setAutoReconnect(true);
    Serial.print("WiFi connected! IP: ");
    Serial.println(WiFi.localIP());

    // If the backend host is an mDNS name (e.g. "hal9000.local"), resolve it
    // to the Pi's current IP so the display keeps working across DHCP changes.
    // Requires avahi-daemon running on the Pi. Falls back to the name as-is.
    if (api_host.endsWith(".local")) {
        String mdnsName = api_host.substring(0, api_host.length() - 6); // strip ".local"
        MDNS.begin(OTA_HOSTNAME);
        IPAddress halIP;
        for (int attempt = 0; attempt < 10; attempt++) {
            halIP = MDNS.queryHost(mdnsName, 2000);
            if (halIP != IPAddress(0, 0, 0, 0)) break;
            Serial.printf("Resolving %s.local (attempt %d)...\n", mdnsName.c_str(), attempt + 1);
            delay(500);
        }
        if (halIP != IPAddress(0, 0, 0, 0)) {
            api_host = halIP.toString();
            Serial.printf("Resolved HAL to %s\n", api_host.c_str());
        } else {
            Serial.println("mDNS resolution failed; using configured host as-is");
        }
    }
    Serial.printf("Backend URL: http://%s:%d/api/hal/display\n", api_host.c_str(), api_port);

    // Over-the-air updates: `pio run -e esp32s3_ota -t upload` (see platformio.ini).
    // During an upload the eye freezes and the network work stops, leaving the
    // CPU and PSRAM bus to the flash writer.
    ArduinoOTA.setHostname(OTA_HOSTNAME);
#ifdef OTA_PASSWORD
    ArduinoOTA.setPassword(OTA_PASSWORD);
#endif
    ArduinoOTA.onStart([]() {
        ota_in_progress = true;
        render_paused = true;
        ws.disconnect();
        Serial.println("OTA update starting");
        show_status("Updating...");
    });
    ArduinoOTA.onEnd([]() { Serial.println("OTA update complete; rebooting"); });
    ArduinoOTA.onError([](ota_error_t err) {
        Serial.printf("OTA error %u\n", (unsigned)err);
        ota_in_progress = false;         // resume normal operation
        render_paused = false;
        status_shown = "";               // next state message repaints over "Updating..."
    });
    ArduinoOTA.begin();
    ota_started = true;
    Serial.printf("OTA ready as %s.local\n", OTA_HOSTNAME);

    // Live stream; reconnects on its own, and the network task polls over HTTP meanwhile.
    ws.begin(api_host.c_str(), api_port, "/api/hal/ws");
    ws.onEvent(on_ws_event);
    ws.setReconnectInterval(2000);
    ws.enableHeartbeat(15000, 3000, 2);
    ws_started = true;
    }   // !wifi_offline

    show_status(wifi_offline ? "No WiFi" : "HAL 9000 Online");

    // All network work runs on core 0. The eye render (LVGL task, core 1, higher
    // priority than loop()) leaves loop() only a few percent of its core, which
    // made the stream laggy and the OTA password check (PBKDF2) take ~90 s - far
    // past the uploader's 10 s limit. An upload can keep core 0 busy for a long
    // time, so the watchdog stops checking the idle tasks. (Reconfigure, not
    // disableCore0WDT(): that leaves the idle hook behind, logging an error every tick.)
    esp_task_wdt_config_t wdt_config = {};
    wdt_config.timeout_ms = 5000;
    wdt_config.idle_core_mask = 0;
    wdt_config.trigger_panic = true;
    esp_task_wdt_reconfigure(&wdt_config);
    xTaskCreatePinnedToCore(net_task, "hal-net", 12288, NULL, 1, NULL, 0);

    Serial.println("Setup complete!");
}

void loop()
{
    delay(1000);                         // everything happens in net_task and the LVGL task
}

static void net_task(void *arg)
{
    unsigned long wifi_lost_at = 0;
    for (;;) {
        unsigned long now = millis();

        if (ota_started) ArduinoOTA.handle();
        if (ota_in_progress) { delay(1); continue; }   // nothing else while flashing

        usb_link_poll();

        // Off WiFi for minutes (router gone, password changed): restart into the
        // boot flow, which retries and then offers phone setup.
        if (wifi_offline) {
            // A known network is back: restart into the normal online boot.
            if (WiFi.status() == WL_CONNECTED) {
                Serial.println("WiFi is back; restarting online");
                delay(100);
                ESP.restart();
            } else if (now - wifi_lost_at > WIFI_OFFLINE_RETRY_MS) {
                wifi_lost_at = now;
                wifi_begin_next_known();
            }
        } else if (WiFi.status() == WL_CONNECTED) {
            wifi_lost_at = 0;
        } else if (wifi_lost_at == 0) {
            wifi_lost_at = now ? now : 1;
        } else if (now - wifi_lost_at > WIFI_LOST_RESTART_MS) {
            Serial.println("WiFi lost for too long; restarting");
            delay(100);
            ESP.restart();
        }

        // Live stream: state changes and audio levels arrive here as they happen.
        if (ws_started) ws.loop();

        // Fallback: poll the display state every second while the stream is down.
        if (!stream_live() && now - last_display_check >= 1000) {
            last_display_check = now;
            check_display_state();
        }

        // Fetch face frame more frequently when in face mode
        if (current_mode == MODE_FACE && now - last_frame_fetch >= 200) {
            last_frame_fetch = now;
            fetch_face_frame();
        }

        delay(5);
    }
}

// 8x8 ordered (Bayer) dither: spreads the RGB565 quantization error across
// neighbouring pixels with 64 fine gradations, so the smooth 8-bit gradient
// does not show concentric bands. Amplitude sits slightly above each channel's
// step (red/blue: 8, green: 4) so no residual contour rings survive.
static const uint8_t bayer8[64] = {
     0, 32,  8, 40,  2, 34, 10, 42,
    48, 16, 56, 24, 50, 18, 58, 26,
    12, 44,  4, 36, 14, 46,  6, 38,
    60, 28, 52, 20, 62, 30, 54, 22,
     3, 35, 11, 43,  1, 33,  9, 41,
    51, 19, 59, 27, 49, 17, 57, 25,
    15, 47,  7, 39, 13, 45,  5, 37,
    63, 31, 55, 23, 61, 29, 53, 21,
};

static inline lv_color_t dither_px(uint8_t R, uint8_t G, uint8_t B, int bt)
{
    int r = R + ((bt * 10) >> 6);
    int g = G + ((bt *  6) >> 6);
    int b = B + ((bt * 10) >> 6);
    if (r > 255) r = 255; else if (r < 0) r = 0;
    if (g > 255) g = 255; else if (g < 0) g = 0;
    if (b > 255) b = 255; else if (b < 0) b = 0;
    return lv_color_make((uint8_t)r, (uint8_t)g, (uint8_t)b);
}

// Distance of eye-space point (dx, dy) from the center, via the quadrant LUT.
static inline uint8_t eye_dist_at(int dx, int dy)
{
    if (dx < 0) dx = -dx;
    if (dy < 0) dy = -dy;
    if (dx >= EYE_Q || dy >= EYE_Q) return EYE_DIST_OUTSIDE;
    return eye_dist[(size_t)dy * EYE_Q + dx];
}

// Paint the eye into LVGL's draw buffer (the panel's back framebuffer) within
// the clip area. Coordinates are relative to the eye object's top-left corner.
// Panel test patterns for debugging (solid fills, bars, ramps, a grid, and a
// scrolling bar that makes tearing and scan-out glitches obvious).
static void pattern_paint(lv_draw_ctx_t *ctx, const lv_area_t *obj_area)
{
    const lv_area_t *clip = ctx->clip_area;
    const lv_area_t *ba = ctx->buf_area;
    lv_color_t *buf = (lv_color_t *)ctx->buf;
    const int stride = lv_area_get_width(ba);
    const int x0 = obj_area->x1, y0 = obj_area->y1;
    const lv_color_t bars[8] = {
        lv_color_make(255, 255, 255), lv_color_make(255, 255, 0), lv_color_make(0, 255, 255),
        lv_color_make(0, 255, 0), lv_color_make(255, 0, 255), lv_color_make(255, 0, 0),
        lv_color_make(0, 0, 255), lv_color_make(0, 0, 0),
    };
    const int scroll_y = (int)((anim_ms / 8) % EYE_CANVAS_SIZE);     // ~120 px/s
    for (int sy = clip->y1; sy <= clip->y2; sy++) {
        const int y = sy - y0;
        lv_color_t *frow = buf + (size_t)(sy - ba->y1) * stride - ba->x1;
        for (int sx = clip->x1; sx <= clip->x2; sx++) {
            const int x = sx - x0;
            lv_color_t c;
            switch (dbg_pattern) {
            case PAT_WHITE: c = lv_color_white(); break;
            case PAT_RED:   c = lv_color_make(255, 0, 0); break;
            case PAT_GREEN: c = lv_color_make(0, 255, 0); break;
            case PAT_BLUE:  c = lv_color_make(0, 0, 255); break;
            case PAT_BARS:  c = bars[(x * 8) / EYE_CANVAS_SIZE]; break;
            case PAT_RAMP: {                    // top: grey ramp, bottom: red ramp
                uint8_t v = (uint8_t)((x * 255) / (EYE_CANVAS_SIZE - 1));
                c = (y < EYE_CANVAS_SIZE / 2) ? lv_color_make(v, v, v) : lv_color_make(v, 0, 0);
                break;
            }
            case PAT_GRID:
                c = (x % 40 == 0 || y % 40 == 0 || x == y || x == EYE_CANVAS_SIZE - 1 - y)
                    ? lv_color_white() : lv_color_black();
                break;
            case PAT_SCROLL: {
                int d = y - scroll_y;
                if (d < 0) d += EYE_CANVAS_SIZE;
                c = (d < 24) ? lv_color_white() : (((x / 60) & 1) ? lv_color_make(60, 0, 0) : lv_color_black());
                break;
            }
            default:        c = lv_color_black(); break;
            }
            frow[sx] = c;
        }
    }
}

static void eye_paint(lv_draw_ctx_t *ctx, const lv_area_t *obj_area)
{
    if (dbg_pattern != PAT_EYE) { pattern_paint(ctx, obj_area); return; }
    const lv_area_t *clip = ctx->clip_area;
    const lv_area_t *ba = ctx->buf_area;
    lv_color_t *buf = (lv_color_t *)ctx->buf;
    const int stride = lv_area_get_width(ba);
    const int x0 = obj_area->x1, y0 = obj_area->y1;      // eye origin on screen

    // Outer layer: the lens body, shifted by (ox_out, oy_out).
    const int ocx = EYE_CANVAS_CENTER + eye_ox_out, ocy = EYE_CANVAS_CENTER + eye_oy_out;
    for (int sy = clip->y1; sy <= clip->y2; sy++) {
        const int y = sy - y0;
        lv_color_t *frow = buf + (size_t)(sy - ba->y1) * stride - ba->x1;   // frow[sx]
        const uint8_t *brow = &bayer8[(y & 7) << 3];
        int dy = y - ocy;
        if (dy < 0) dy = -dy;
        if (dy >= EYE_Q) {
            for (int sx = clip->x1; sx <= clip->x2; sx++) frow[sx] = lv_color_black();
            continue;
        }
        const uint8_t *drow = eye_dist + (size_t)dy * EYE_Q;
        for (int sx = clip->x1; sx <= clip->x2; sx++) {
            int dx = sx - x0 - ocx;
            if (dx < 0) dx = -dx;
            uint8_t d = (dx < EYE_Q) ? drow[dx] : EYE_DIST_OUTSIDE;
            if (d >= EYE_PROFILE_MAX) { frow[sx] = lv_color_black(); continue; }
            frow[sx] = dither_px(profR[d], profG[d], profB[d], (int)brow[(sx - x0) & 7] - 32);
        }
    }

    // Inner layer: core + halo composited over the lens at its own, larger offset.
    const int icx = EYE_CANVAS_CENTER + eye_ox_in, icy = EYE_CANVAS_CENTER + eye_oy_in;
    int ys1 = y0 + icy - (EYE_IN_N - 1), ys2 = y0 + icy + (EYE_IN_N - 1);
    int xs1 = x0 + icx - (EYE_IN_N - 1), xs2 = x0 + icx + (EYE_IN_N - 1);
    if (ys1 < clip->y1) ys1 = clip->y1;
    if (ys2 > clip->y2) ys2 = clip->y2;
    if (xs1 < clip->x1) xs1 = clip->x1;
    if (xs2 > clip->x2) xs2 = clip->x2;
    for (int sy = ys1; sy <= ys2; sy++) {
        const int y = sy - y0;
        lv_color_t *frow = buf + (size_t)(sy - ba->y1) * stride - ba->x1;
        const uint8_t *brow = &bayer8[(y & 7) << 3];
        for (int sx = xs1; sx <= xs2; sx++) {
            uint8_t d = eye_dist_at(sx - x0 - icx, y - icy);
            if (d >= EYE_IN_N) continue;
            uint8_t alpha = inA[d];
            if (alpha == 0) continue;
            lv_color_t ci = dither_px(inR[d], inG[d], inB[d], (int)brow[(sx - x0) & 7] - 32);
            frow[sx] = (alpha == 255) ? ci : lv_color_mix(ci, frow[sx], alpha);
        }
    }

    // Specular glint on the front glass.
    const int gr = 7;
    for (int dy = -gr; dy <= gr; dy++) {
        int sy = y0 + eye_gcy + dy;
        if (sy < clip->y1 || sy > clip->y2) continue;
        lv_color_t *frow = buf + (size_t)(sy - ba->y1) * stride - ba->x1;
        for (int dx = -gr; dx <= gr; dx++) {
            int sx = x0 + eye_gcx + dx;
            if (sx < clip->x1 || sx > clip->x2) continue;
            float d2 = (float)(dx * dx + dy * dy);
            if (d2 > (float)(gr * gr)) continue;
            float a = 1.0f - sqrtf(d2) / (float)gr;
            a *= a;
            if (a < 0.12f) continue;
            frow[sx] = lv_color_make(255, (uint8_t)(210 + 45 * a), (uint8_t)(150 + 95 * a));
        }
    }
}

static void eye_draw_event(lv_event_t *e)
{
    lv_event_code_t code = lv_event_get_code(e);
    lv_obj_t *obj = lv_event_get_target(e);
    if (code == LV_EVENT_COVER_CHECK) {
        // Opaque over its whole area, so LVGL need not draw the screen behind it.
        lv_cover_check_info_t *info = (lv_cover_check_info_t *)lv_event_get_param(e);
        if (info->res == LV_COVER_RES_MASKED) return;
        if (_lv_area_is_in(info->area, &obj->coords, 0)) info->res = LV_COVER_RES_COVER;
        else info->res = LV_COVER_RES_NOT_COVER;
    } else if (code == LV_EVENT_DRAW_MAIN) {
        lv_draw_ctx_t *ctx = lv_event_get_draw_ctx(e);
        lv_area_t clip;
        if (!_lv_area_intersect(&clip, ctx->clip_area, &obj->coords)) return;
        if (eye_dist == NULL || !eye_frame_ready) {
            lv_draw_rect_dsc_t dsc;
            lv_draw_rect_dsc_init(&dsc);
            dsc.bg_color = lv_color_black();
            lv_draw_rect(ctx, &dsc, &clip);
            return;
        }
        const lv_area_t *saved = ctx->clip_area;
        ctx->clip_area = &clip;
        uint32_t t0 = micros();
        eye_paint(ctx, &obj->coords);
        st_paint_us = micros() - t0;
        ctx->clip_area = saved;
    }
}

void create_hal_eye(void)
{
    // Black screen background; the eye lives inside a centered canvas.
    lv_obj_set_style_bg_color(lv_scr_act(), lv_color_black(), 0);
    randomSeed(micros());   // vary idle gaze/blink timing across boots

    // Quadrant distance LUT: internal RAM if that still leaves WiFi plenty of
    // room (it is allocated before WiFi starts), else PSRAM.
    size_t free_int = heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (free_int > EYE_Q * EYE_Q + 120 * 1024)
        eye_dist = (uint8_t *)heap_caps_malloc(EYE_Q * EYE_Q, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    Serial.printf("Eye LUT in %s (internal free before: %u)\n",
                  eye_dist ? "internal RAM" : "PSRAM", (unsigned)free_int);
    if (eye_dist == NULL) {
        eye_dist = (uint8_t *)heap_caps_malloc(EYE_Q * EYE_Q, MALLOC_CAP_SPIRAM);
    }
    if (eye_dist == NULL) {
        Serial.println("ERROR: Failed to allocate the eye LUT!");
        return;
    }
    // Each entry is the rounded distance; beyond the glow it is tagged so the
    // profile renders it black. One byte-read + one table lookup per pixel.
    for (int dy = 0; dy < EYE_Q; dy++) {
        uint8_t *row = eye_dist + (size_t)dy * EYE_Q;
        for (int dx = 0; dx < EYE_Q; dx++) {
            int d = (int)(sqrtf((float)(dx * dx + dy * dy)) + 0.5f);
            row[dx] = (d < EYE_PROFILE_MAX) ? (uint8_t)d : EYE_DIST_OUTSIDE;
        }
    }

    // A plain full-screen object whose draw event paints the eye. It claims to
    // cover its area, so LVGL skips filling the screen background beneath it.
    eye_obj = lv_obj_create(lv_scr_act());
    lv_obj_remove_style_all(eye_obj);
    lv_obj_set_size(eye_obj, EYE_CANVAS_SIZE, EYE_CANVAS_SIZE);
    lv_obj_align(eye_obj, LV_ALIGN_CENTER, 0, 0);
    lv_obj_clear_flag(eye_obj, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_event_cb(eye_obj, eye_draw_event, LV_EVENT_ALL, NULL);

    // Status text on a rotatable canvas image. Unlike a label, a canvas/image
    // CAN rotate at LV_COLOR_DEPTH 16 (it owns its TRUE_COLOR_ALPHA buffer), so
    // the text reads upright on the physically tilted mount. The buffer lives in
    // PSRAM like the eye's.
    status_canvas = lv_canvas_create(lv_scr_act());
    size_t sbytes = LV_CANVAS_BUF_SIZE_TRUE_COLOR_ALPHA(STATUS_CANVAS_W, STATUS_CANVAS_H);
    status_buffer = (lv_color_t *)heap_caps_malloc(sbytes, MALLOC_CAP_SPIRAM);
    if (status_buffer == NULL) {
        Serial.println("ERROR: Failed to allocate status canvas buffer in PSRAM!");
        return;
    }
    lv_canvas_set_buffer(status_canvas, status_buffer, STATUS_CANVAS_W, STATUS_CANVAS_H,
                         LV_IMG_CF_TRUE_COLOR_ALPHA);
    lv_img_set_antialias(status_canvas, true);

    // Rotate the drawn text clockwise by UI_ROTATION_DEG to cancel the mount's
    // tilt, pivoting about the canvas center so it stays put as the text changes.
    lv_img_set_pivot(status_canvas, STATUS_CANVAS_W / 2, STATUS_CANVAS_H / 2);
    lv_img_set_angle(status_canvas, (int16_t)(UI_ROTATION_DEG * 10.0f));

    // Swing the canvas center to the viewer's "bottom" (under the eye). Same
    // angle: at the true mount angle this lands straight under the eye.
    float ui_rad = UI_ROTATION_DEG * 0.01745329f;   // degrees -> radians
    int label_dx = (int)(-UI_LABEL_RADIUS * sinf(ui_rad));
    int label_dy = (int)( UI_LABEL_RADIUS * cosf(ui_rad));
    lv_obj_align(status_canvas, LV_ALIGN_CENTER, label_dx, label_dy);

    set_status_text("Initializing...");

    // Procedural animation timer (~30fps).
    lv_timer_create(update_hal_eye, 33, NULL);
}

void create_face_display(void)
{
    // Allocate face buffer in PSRAM
    face_buffer = (lv_color_t *)heap_caps_malloc(SCREEN_WIDTH * SCREEN_HEIGHT * sizeof(lv_color_t), MALLOC_CAP_SPIRAM);
    if (face_buffer == NULL) {
        Serial.println("ERROR: Failed to allocate face buffer in PSRAM!");
        return;
    }

    // Create canvas for face display
    face_canvas = lv_canvas_create(lv_scr_act());
    lv_canvas_set_buffer(face_canvas, face_buffer, SCREEN_WIDTH, SCREEN_HEIGHT, LV_IMG_CF_TRUE_COLOR);
    lv_obj_align(face_canvas, LV_ALIGN_CENTER, 0, 0);

    // Initially hidden
    lv_obj_add_flag(face_canvas, LV_OBJ_FLAG_HIDDEN);

    // Fill with black initially
    lv_canvas_fill_bg(face_canvas, lv_color_black(), LV_OPA_COVER);
}

// Wrap an accumulated phase into [0, 2*pi) so it never loses float precision.
static inline float wrap_phase(float p)
{
    const float TAU = 6.2831853f;
    p = fmodf(p, TAU);
    return (p < 0.f) ? p + TAU : p;
}

// sin(t * rate + off) for a millis() timestamp, reduced in double first so it
// stays smooth at any uptime.
static inline float osc(unsigned long t, float rate, float off = 0.0f)
{
    return sinf((float)fmod((double)t * (double)rate, 6.283185307179586) + off);
}

// Drive the eye's physical "life": where it looks (gaze), occasional blinks, and
// a brief flare when it recognizes someone. Writes the globals the renderer reads.
static void update_eye_expression(unsigned long now, EyeState r_state, Emotion r_emotion)
{

    // --- Gaze target by context ---------------------------------------------
    float gaze_ease = 0.10f;
    if (dbg_off & FX_GAZE) {
        gaze_tgt_x = 0.f; gaze_tgt_y = 0.f;                        // debug: hold still
    } else if (dbg_gaze_fixed) {                                   // debug: look here
        gaze_tgt_x = dbg_gx * GAZE_TRACK_PX;
        gaze_tgt_y = dbg_gy * GAZE_TRACK_PX * 0.75f;
    } else if (r_emotion == EMO_SNARKY) {
        // Sidelong and unimpressed, with a periodic eye-roll.
        unsigned long dt = now - snark_roll_t0;
        if (dt > 6500) { snark_roll_t0 = now; dt = 0; }
        if (dt < 440) { gaze_tgt_x = 4.f;  gaze_tgt_y = -18.f; }   // the roll
        else          { gaze_tgt_x = 15.f; gaze_tgt_y = 6.f;   }   // back to sidelong
    } else if (gaze_live_at) {
        // Someone is in view: follow them, slowly and without wavering. The backend
        // only sends changes (and an explicit "nobody"), so a target does not expire.
        gaze_tgt_x = gaze_live_x * GAZE_TRACK_PX;
        gaze_tgt_y = gaze_live_y * GAZE_TRACK_PX * 0.75f;
        gaze_ease = 0.06f;
    } else if (r_emotion == EMO_OMINOUS || current_person.length() > 0) {
        gaze_tgt_x = 0.f; gaze_tgt_y = 0.f;                        // locked dead-on
    } else if (r_emotion == EMO_NONE && r_state == EYE_IDLE) {
        if (dbg_off & FX_WANDER) {
            gaze_tgt_x = 0.f; gaze_tgt_y = 0.f;
        } else if (now >= gaze_next_move) {                        // idle wander
            gaze_tgt_x = (float)random(-14, 15);
            gaze_tgt_y = (float)random(-11, 12);
            gaze_next_move = now + (unsigned long)random(1400, 3800);
        }
    } else {
        gaze_tgt_x = 0.f; gaze_tgt_y = 0.f;                        // engaged -> straight
    }
    gaze_cur_x += (gaze_tgt_x - gaze_cur_x) * gaze_ease;
    gaze_cur_y += (gaze_tgt_y - gaze_cur_y) * gaze_ease;

    // --- Blink: a quick V-shaped collapse of brightness + core --------------
    if (blink_next == 0) blink_next = now + (unsigned long)random(2500, 7000);
    blink_mul = 1.0f;
    if (blink_t0) {
        float bd = (float)(now - blink_t0);
        const float BL = 170.f;                      // blink duration (ms)
        if (bd >= BL) {
            blink_t0 = 0;
            if (blink_queue > 0) { blink_queue--; blink_next = now + 120; }
        } else {
            float u = bd / BL;
            float v = 1.0f - 4.0f * u * (1.0f - u);   // 1 -> 0 -> 1, min at mid
            blink_mul = 0.12f + 0.88f * v;
        }
    } else if (act_blink || (now >= blink_next && r_emotion != EMO_OMINOUS && !(dbg_off & FX_BLINK))) {
        act_blink = false;
        st_blinks = st_blinks + 1;
        blink_t0 = now;
        blink_queue = (random(0, 100) < 18) ? 1 : 0; // ~18% double-blink
        blink_next = now + (unsigned long)random(7000, 20000);
    }

    // --- Focus flare when a known face is acquired --------------------------
    focus_flare = 0.0f; focus_constrict = 1.0f;
    if (act_focus || (focus_pending && !(dbg_off & FX_FOCUS))) focus_t0 = now;
    act_focus = false;
    focus_pending = false;
    if (focus_t0) {
        float fd = (float)(now - focus_t0);
        const float FD = 1200.f;
        if (fd >= FD) {
            focus_t0 = 0;
        } else {
            float env = expf(-(fd / FD) * 3.0f);     // fast attack, decays out
            focus_flare = env * 0.22f;               // a brightness bump
            focus_constrict = 1.0f - 0.32f * env;    // core tightens, then relaxes
        }
    }
}

void update_hal_eye(lv_timer_t *timer)
{
    if (current_mode == MODE_FACE || eye_dist == NULL || render_paused) return;

    // Animation clock. Never feed raw millis() to float math: a float holds 24
    // bits, so after ~4.7 h of uptime the clock advanced in 2 ms steps and after
    // a week in 64 ms steps - every sine-driven motion stuttered and jumped.
    // Phases are accumulated per frame (wrapped to 2*pi) or taken modulo 2*pi in
    // double, so they stay smooth however long the display has been up.
    // The clock runs at dbg_speed x real time (0 = frozen) for debugging.
    const unsigned long real_now = millis();
    static unsigned long last_frame = 0;
    float real_dt = (last_frame == 0) ? 33.0f : (float)(real_now - last_frame);
    if (real_dt > 200.0f) real_dt = 200.0f;  // after a pause, do not lurch
    last_frame = real_now;
    static float anim_frac = 0.f;
    float adv = real_dt * dbg_speed + anim_frac;
    unsigned long step = (unsigned long)adv;
    anim_frac = adv - (float)step;
    anim_ms = anim_ms + step;
    const unsigned long now = anim_ms;
    const float dt = (float)step;
    st_frames = st_frames + 1;

    // Effective look: HAL's, unless the dashboard forces one.
    const EyeState r_state = (dbg_state >= 0) ? (EyeState)dbg_state : eye_state;
    const Emotion r_emotion = (dbg_emotion >= 0) ? (Emotion)dbg_emotion : emotion;
    static EyeState last_r_state = EYE_IDLE;
    static Emotion last_r_emotion = EMO_NONE;
    if (r_state != last_r_state || r_emotion != last_r_emotion || act_accent) {
        if (!(dbg_off & FX_ACCENT) || act_accent) eye_accent_t0 = now;   // transition ring
        last_r_state = r_state;
        last_r_emotion = r_emotion;
        act_accent = false;
    }

    // --- Expression overlays: gaze, blink, focus ------------------------------
    update_eye_expression(now, r_state, r_emotion);

    // --- Target parameters for the active look --------------------------------
    // An active emotion (HAL's attitude) overrides the base state. Fields:
    //   hotR, hotG, coreR, breatheSpeed, breatheAmp,
    //   waveAmp, waveFreq, waveSpeed, waveDir, glowLevel, jitter, glintSpeed
    EyeParams tgt;
    switch (r_emotion) {
    case EMO_SNARKY:   // smug & unimpressed - cool amber, dim, slow lazy glint, tight core
        tgt = {255.f,  92.f, 11.f, 0.0010f, 0.08f, 0.05f, 1.5f, 0.0014f,  1.f, 0.85f, 0.00f, 0.0010f};
        break;
    case EMO_AMUSED:   // playful - bright gold, quick light ripples, bouncy glint
        tgt = {255.f, 175.f, 16.f, 0.0042f, 0.14f, 0.14f, 2.6f, 0.0078f, -1.f, 1.06f, 0.00f, 0.0042f};
        break;
    case EMO_OMINOUS:  // the stare - deep blood red, pinpoint core, dead still
        tgt = {210.f,   8.f,  8.f, 0.0006f, 0.05f, 0.03f, 1.0f, 0.0010f,  1.f, 0.80f, 0.00f, 0.0000f};
        break;
    case EMO_PLEASED:  // warm approval - soft, steady, bright
        tgt = {255.f, 120.f, 17.f, 0.0014f, 0.10f, 0.07f, 1.6f, 0.0020f, -1.f, 1.10f, 0.00f, 0.0012f};
        break;
    case EMO_CONFUSED: // processing hard - gold, erratic ripples, nervous jitter, fast scan
        tgt = {255.f, 140.f, 13.f, 0.0026f, 0.12f, 0.18f, 3.4f, 0.0092f,  1.f, 0.98f, 0.20f, 0.0052f};
        break;
    case EMO_ALERT:    // snapped to attention - bright, dilated core, outward flash
        tgt = {255.f,  80.f, 22.f, 0.0036f, 0.06f, 0.12f, 2.0f, 0.0082f, -1.f, 1.15f, 0.00f, 0.0022f};
        break;
    default:
        switch (r_state) {
        case EYE_LISTENING:   // alert, "receiving" - bright red, ripples expand OUTWARD
            tgt = {255.f,  60.f, 15.f, 0.0022f, 0.12f, 0.16f, 2.2f, 0.0060f, -1.f, 1.05f, 0.00f, 0.0014f};
            break;
        case EYE_THINKING:    // contemplative - gold, bands march INWARD, glint sweeps the lens
            tgt = {255.f, 150.f, 14.f, 0.0016f, 0.10f, 0.13f, 3.0f, 0.0050f,  1.f, 1.00f, 0.00f, 0.0032f};
            break;
        case EYE_SPEAKING:    // vocalizing - warm amber, brightness jitters like speech
            tgt = {255.f, 105.f, 16.f, 0.0030f, 0.10f, 0.18f, 2.0f, 0.0100f,  1.f, 1.05f, 0.38f, 0.0012f};
            break;
        default:              // idle - calm, deep red, nearly still
            tgt = {230.f,  18.f, 13.f, 0.0012f, 0.14f, 0.06f, 1.3f, 0.0016f,  1.f, 0.92f, 0.00f, 0.0006f};
            break;
        }
        break;
    }

    // Ease the live parameters toward the target so states morph, not snap.
    EyeParams *c = &eye_cur;
    const float k = 0.08f;
    c->hotR += (tgt.hotR - c->hotR) * k;
    c->hotG += (tgt.hotG - c->hotG) * k;
    c->coreR += (tgt.coreR - c->coreR) * k;
    c->breatheSpeed += (tgt.breatheSpeed - c->breatheSpeed) * k;
    c->breatheAmp += (tgt.breatheAmp - c->breatheAmp) * k;
    c->waveAmp += (tgt.waveAmp - c->waveAmp) * k;
    c->waveFreq += (tgt.waveFreq - c->waveFreq) * k;
    c->waveSpeed += (tgt.waveSpeed - c->waveSpeed) * k;
    c->waveDir += (tgt.waveDir - c->waveDir) * k;
    c->glowLevel += (tgt.glowLevel - c->glowLevel) * k;
    c->jitter += (tgt.jitter - c->jitter) * k;
    c->glintSpeed += (tgt.glintSpeed - c->glintSpeed) * k;

    // Phase accumulators for the eased (time-varying) speeds: integrating the
    // speed also keeps a mood change from jumping the phase.
    static float ph_breathe = 0.f, ph_wave = 0.f, ph_glint = 0.f;
    ph_breathe = wrap_phase(ph_breathe + dt * c->breatheSpeed);
    ph_wave    = wrap_phase(ph_wave + dt * c->waveDir * c->waveSpeed);
    ph_glint   = wrap_phase(ph_glint + dt * c->glintSpeed);

    // --- Global brightness envelope ------------------------------------------
    float breathe = 0.5f + 0.5f * sinf(ph_breathe);
    float bright = (dbg_off & FX_BREATHE) ? 1.0f : (1.0f - c->breatheAmp) + c->breatheAmp * breathe;

    // --- Live audio: the eye is driven by the real sound ----------------------
    // Fast attack / slower release so syllables punch and decay like a VU lamp.
    bool live = stream_live() && !(dbg_off & FX_AUDIO);
    float vt = live ? lvl_voice_tgt : 0.0f;
    float mt = live ? lvl_mic_tgt : 0.0f;
    if (dbg_levels) { live = true; vt = dbg_v; mt = dbg_m; }   // simulated loudness
    lvl_voice += (vt - lvl_voice) * ((vt > lvl_voice) ? 0.55f : 0.22f);
    lvl_mic   += (mt - lvl_mic)   * ((mt > lvl_mic)   ? 0.45f : 0.15f);
    speak_w += (((r_state == EYE_SPEAKING) ? 1.0f : 0.0f) - speak_w) * 0.12f;
    // The mic also hears HAL's own voice; only let it move the eye when HAL is quiet.
    float voice_gate = 1.0f - fminf(1.0f, lvl_voice * 3.0f);
    float mic_eff = lvl_mic * (1.0f - speak_w) * voice_gate;

    if (live) {
        // Speaking: rest a little dim between words, swell with each syllable.
        // Listening: a slight lift as your voice arrives.
        bright *= 1.0f - 0.26f * speak_w + 0.50f * lvl_voice + 0.10f * mic_eff;
    }

    // Synthetic speech jitter: only when there is no live audio to follow.
    if (c->jitter > 0.01f && !live && !(dbg_off & FX_JITTER)) {
        float env = 0.5f + 0.5f * osc(now, 0.019f);
        env *= 0.6f + 0.4f * (0.5f + 0.5f * osc(now, 0.043f, 1.0f));
        bright = bright * (1.0f - c->jitter) + (0.72f + 0.6f * env) * c->jitter;
    }

    // Occasional brief flicker so HAL never feels static.
    float flick = osc(now, 0.013f) * osc(now, 0.07f);
    static bool flicking = false;
    bool flick_on = flick > 0.93f && !(dbg_off & FX_FLICKER);
    if (flick_on && !flicking) st_flicks = st_flicks + 1;
    flicking = flick_on;
    if (flick_on) bright *= 0.82f;

    // Blink collapses brightness; focus-lock flares it on recognition.
    bright = (bright * blink_mul + focus_flare) * dbg_bright;

    // Accent ring: a bright band that expands and fades whenever the state changes.
    float acc_age = (float)(now - eye_accent_t0);
    float acc_r = acc_age * 0.42f;                                   // travels outward (px)
    float acc_amp = (acc_age < 1100.f && eye_accent_t0 != 0) ? expf(-acc_age / 320.f) * 0.9f : 0.0f;

    // White-hot core dilates on its own slow rhythm; a blink tightens it to a
    // slit and recognition briefly constricts it.
    float coreShim = (dbg_off & FX_CORE) ? 0.5f : 0.5f + 0.5f * osc(now, 0.006f);
    float coreR = (c->coreR + coreShim * 3.0f) * (0.35f + 0.65f * blink_mul) * focus_constrict;
    coreR *= 1.0f + 0.45f * lvl_voice;                  // the core swells with HAL's voice
    float waveAmp = (dbg_off & FX_RIPPLE) ? 0.0f : c->waveAmp + 0.30f * mic_eff;       // your voice stirs the lens ripples
    float halo = 0.8f * lvl_voice + 1.6f * mic_eff;     // ...and lights a soft ring at the rim

    // --- Build the radial color profile (one entry per pixel-radius) ----------
    // Kept at full 8-bit precision; dithered down to RGB565 during the fill so the
    // smooth gradient doesn't show concentric banding on the panel.
    // Two layers: prof* is the lens body + glow (with plain lens where the core
    // would be), in* is the core + halo that slides over it with the gaze.
    float hotR = c->hotR, hotG = c->hotG;
    // Lens intensity at its inner edge; the outer layer continues it to the center.
    float f0 = bright * (1.0f + waveAmp * sinf(ph_wave));
    if (f0 < 0.f) f0 = 0.f;
    for (int r = 0; r < EYE_PROFILE_MAX; r++) {
        float fr = (float)r;
        float R = 0.f, G = 0.f, B = 0.f;

        if (fr < coreR) {                         // white-hot core, warms to the halo at its edge
            // At t=1 this equals the halo's start color (255,210,110)*bright, so the
            // core blends seamlessly into the halo with no ring.
            float t = fr / coreR;
            R = 255.f * bright;
            G = (250.f - 40.f * t) * bright;
            B = (235.f - 125.f * t) * bright;
        } else if (fr < EYE_R_HALO) {             // gold halo: white -> lens hot color
            float t = (fr - coreR) / (EYE_R_HALO - coreR);
            R = (255.f * (1.f - t) + hotR * t) * bright;
            G = (210.f * (1.f - t) + hotG * t) * bright;
            B = (110.f * (1.f - t)) * bright;
        } else if (fr < EYE_R_LENS) {             // main lens: radial gradient + ripple
            float t = (fr - EYE_R_HALO) / (EYE_R_LENS - EYE_R_HALO);   // 0 inner -> 1 outer
            float radial = 1.0f - 0.72f * t;                           // brighter toward center
            float phase = c->waveFreq * t * 6.2832f + ph_wave;
            float f = radial * bright * (1.0f + waveAmp * sinf(phase));
            if (acc_amp > 0.002f) {               // expanding accent band
                float d = fr - acc_r;
                f += acc_amp * expf(-(d * d) / 180.f);
            }
            if (f < 0.f) f = 0.f;
            R = hotR * f;
            G = hotG * f;
        } else if (fr < EYE_R_GLOW) {             // soft outer glow, continuous with the lens edge
            // Start exactly where the lens leaves off (its radial intensity at t=1 is
            // 1 - 0.72 = 0.28) so there is no brightness step/ring at the boundary.
            float t = (fr - EYE_R_LENS) / (EYE_R_GLOW - EYE_R_LENS);
            float fall = (1.0f - t) * (1.0f - t);
            // The audio halo ramps in from zero at the lens edge, so it stays seamless.
            float f = 0.28f * fall * bright * (c->glowLevel + halo * 4.0f * t);
            R = hotR * f;
            G = hotG * f * 0.7f;
        }

        if (R > 255.f) R = 255.f; if (R < 0.f) R = 0.f;
        if (G > 255.f) G = 255.f; if (G < 0.f) G = 0.f;
        if (B > 255.f) B = 255.f; if (B < 0.f) B = 0.f;

        if (r < EYE_IN_N) {
            if (fr < EYE_R_HALO) {
                // Core + halo belong to the inner layer, feathered out at its rim...
                float edge = (EYE_R_HALO - fr) / EYE_IN_FEATHER;
                inR[r] = (uint8_t)R; inG[r] = (uint8_t)G; inB[r] = (uint8_t)B;
                inA[r] = (edge >= 1.0f) ? 255 : (uint8_t)(edge * 255.0f);
                // ...and the outer layer shows plain lens behind it.
                R = hotR * f0; G = hotG * f0; B = 0.f;
                if (R > 255.f) R = 255.f;
                if (G > 255.f) G = 255.f;
            } else {
                inR[r] = inG[r] = inB[r] = inA[r] = 0;
            }
        }
        profR[r] = (uint8_t)R; profG[r] = (uint8_t)G; profB[r] = (uint8_t)B;
    }
    for (int r = EYE_PROFILE_MAX; r < 256; r++) { profR[r] = profG[r] = profB[r] = 0; }

    // Layer offsets (whole pixels) and the glint position for this frame.
    eye_ox_out = (int)lroundf(gaze_cur_x * GAZE_OUTER_GAIN);
    eye_oy_out = (int)lroundf(gaze_cur_y * GAZE_OUTER_GAIN);
    eye_ox_in  = (int)lroundf(gaze_cur_x * GAZE_INNER_GAIN);
    eye_oy_in  = (int)lroundf(gaze_cur_y * GAZE_INNER_GAIN);

    // --- Specular glint: a bright highlight that orbits the lens -------------
    // During "thinking" it sweeps the mid-lens like a scanning beam; otherwise it
    // hovers near the center like a reflection on glass. It sits on the front of
    // the lens, so it does not follow the gaze (it drifts slightly the other way).
    float ga = ph_glint;
    float orbitR = (r_state == EYE_THINKING) ? 125.0f : (EYE_R_HALO * 0.55f);
    eye_gcx = EYE_CANVAS_CENTER + (int)(cosf(ga) * orbitR - gaze_cur_x * 0.25f) - 2;
    eye_gcy = EYE_CANVAS_CENTER + (int)(sinf(ga) * orbitR - gaze_cur_y * 0.25f) - 3;
    if (dbg_off & FX_GLINT) eye_gcx = eye_gcy = -1000;   // off screen

    eye_frame_ready = true;
    lv_obj_invalidate(eye_obj);   // the pixels are written by eye_draw_event()
}


// Apply a display payload ({"mode","state","person","emotion"}) from either the
// WebSocket stream or the HTTP poll.
void apply_display_state(JsonDocument &doc)
{
    // Get mode
    const char* mode = doc["mode"];
    DisplayMode new_mode = (mode && strcmp(mode, "face") == 0) ? MODE_FACE : MODE_EYE;

    // Get state -> which eye animation to play
    if (doc["state"].is<const char*>()) {
        hal_state = doc["state"].as<String>();
        EyeState ns;
        if (hal_state == "speaking")       ns = EYE_SPEAKING;
        else if (hal_state == "thinking")  ns = EYE_THINKING;
        else if (hal_state == "listening") ns = EYE_LISTENING;
        else                               ns = EYE_IDLE;   // idle / offline
        // Legacy substring fallback for older backends.
        if (ns == EYE_IDLE) {
            if (hal_state.indexOf("awaiting") >= 0 || hal_state.indexOf("listening") >= 0)
                ns = EYE_LISTENING;
            else if (hal_state.indexOf("asking") >= 0 || hal_state.indexOf("confirming") >= 0 ||
                     hal_state.indexOf("speaking") >= 0)
                ns = EYE_SPEAKING;
        }
        if (ns != eye_state) {
            eye_state_prev = eye_state;
            eye_state = ns;             // the render rings the accent on the change
        }
        hal_listening = (eye_state == EYE_LISTENING);
        hal_speaking  = (eye_state == EYE_SPEAKING);
    }

    // Get emotion -> overlay that overrides the state's color/motion.
    if (doc["emotion"].is<const char*>()) {
        Emotion ne = emotion_from_str(doc["emotion"].as<String>());
        if (ne != emotion) {
            emotion_prev = emotion;
            emotion = ne;               // the render rings the accent on the change
        }
    } else {
        emotion = EMO_NONE;
    }

    // Get person name. A fresh recognition triggers the focus flare.
    if (doc["person"].is<const char*>()) {
        String p = doc["person"].as<String>();
        if (p.length() > 0 && current_person.length() == 0) focus_pending = true;
        current_person = p;
    } else {
        current_person = "";
    }

    // Switch modes if needed
    if (new_mode != current_mode) {
        current_mode = new_mode;
        lvgl_port_lock(-1);
        if (current_mode == MODE_FACE) {
            show_face_mode();
        } else {
            show_eye_mode();
        }
        lvgl_port_unlock();
    }

    // Status text: a recognized person's name (held ~2 min by the backend after
    // they were last seen) takes priority; the eye's color still conveys HAL's
    // state. Redrawn only when it changes - the stream calls this far more often
    // than the old 1 Hz poll did.
    const char *want;
    if (current_person.length() > 0)       want = current_person.c_str();
    else if (eye_state == EYE_LISTENING)   want = "Listening...";
    else if (eye_state == EYE_THINKING)    want = "Thinking...";
    else if (eye_state == EYE_SPEAKING)    want = "Speaking...";
    else                                   want = "HAL 9000 Online";
    show_status(want);
}

static int eye_state_from_str(const char *s)
{
    if (!s) return -1;
    if (!strcmp(s, "idle"))      return EYE_IDLE;
    if (!strcmp(s, "listening")) return EYE_LISTENING;
    if (!strcmp(s, "thinking"))  return EYE_THINKING;
    if (!strcmp(s, "speaking"))  return EYE_SPEAKING;
    return -1;
}

static EyePattern pattern_from_str(const char *s)
{
    static const char *const names[] = {"eye", "black", "white", "red", "green", "blue",
                                        "bars", "ramp", "grid", "scroll"};
    if (s)
        for (int i = 0; i < (int)(sizeof(names) / sizeof(names[0])); i++)
            if (!strcmp(s, names[i])) return (EyePattern)i;
    return PAT_EYE;
}

// Replace the debug overrides with {"dbg": {...}}; a missing key means "normal".
static void apply_debug(JsonObject d)
{
    EyePattern pattern = pattern_from_str(d["pattern"] | "eye");
    int st = eye_state_from_str(d["state"] | (const char *)NULL);
    int em = -1;
    if (d["emotion"].is<const char *>()) em = (int)emotion_from_str(d["emotion"].as<String>());
    bool gaze_fixed = false;
    float gx = 0.f, gy = 0.f;
    if (d["gaze"].is<JsonArray>() && d["gaze"].size() == 2) {
        gaze_fixed = true;
        gx = constrain(d["gaze"][0] | 0.0f, -1.0f, 1.0f);
        gy = constrain(d["gaze"][1] | 0.0f, -1.0f, 1.0f);
    }
    uint32_t off = 0;
    if (d["off"].is<JsonArray>())
        for (JsonVariant v : d["off"].as<JsonArray>())
            for (auto &fx : FX_NAMES)
                if (v.is<const char *>() && !strcmp(v.as<const char *>(), fx.name)) off |= fx.bit;
    bool levels = d["v"].is<float>() || d["m"].is<float>();

    lvgl_port_lock(-1);
    dbg_pattern = pattern;
    dbg_state = st;
    dbg_emotion = em;
    dbg_gaze_fixed = gaze_fixed;
    dbg_gx = gx;
    dbg_gy = gy;
    dbg_speed = constrain(d["speed"] | 1.0f, 0.0f, 8.0f);
    dbg_bright = constrain(d["bright"] | 1.0f, 0.0f, 3.0f);
    dbg_off = off;
    dbg_levels = levels;
    dbg_v = constrain(d["v"] | 0.0f, 0.0f, 1.0f);
    dbg_m = constrain(d["m"] | 0.0f, 0.0f, 1.0f);
    lvgl_port_unlock();
}

// One message from the backend stream (WebSocket or USB serial). Returns whether
// it was a message we understand.
static bool handle_stream_message(const char *payload, size_t length)
{
    JsonDocument doc;
    if (deserializeJson(doc, payload, length)) return false;
    bool known = false;
    if (doc["v"].is<float>()) {
        known = true;                 // {"v": voice, "m": mic} loudness, 0..1
        lvl_voice_tgt = constrain(doc["v"].as<float>(), 0.0f, 1.0f);
        lvl_mic_tgt   = constrain(doc["m"] | 0.0f, 0.0f, 1.0f);
    }
    if (doc["g"].is<JsonArray>()) {             // {"g": [x, y]} look here; {"g": []} nobody in view
        known = true;
        JsonArray g = doc["g"].as<JsonArray>();
        if (g.size() == 2) {
            gaze_live_x = constrain(g[0] | 0.0f, -1.0f, 1.0f);
            gaze_live_y = constrain(g[1] | 0.0f, -1.0f, 1.0f);
            gaze_live_at = millis() | 1;        // never 0, which means "no face"
        } else {
            gaze_live_at = 0;
        }
    }
    if (doc["state"].is<const char*>()) {
        known = true;
        apply_display_state(doc);
    }
    if (doc["dbg"].is<JsonObject>()) {
        known = true;
        apply_debug(doc["dbg"].as<JsonObject>());
    }
    if (doc["act"].is<const char*>()) {
        known = true;
        const char *a = doc["act"];
        if (!strcmp(a, "blink"))       act_blink = true;
        else if (!strcmp(a, "focus"))  act_focus = true;
        else if (!strcmp(a, "accent")) act_accent = true;
    }
    return known;
}

// USB serial link: newline-delimited JSON from the Pi, a heartbeat back so the Pi
// knows we are listening (and notices a reboot, when the uptime goes backwards).
static void usb_link_poll(void)
{
    static char line[256];
    static size_t used = 0;
    static unsigned long last_heartbeat = 0;
    static bool was_live = false;

    while (Serial.available() > 0) {
        int ch = Serial.read();
        if (ch < 0) break;
        if (ch == '\n') {
            if (used > 1 && line[0] == '{' && handle_stream_message(line, used)) usb_rx_at = millis() | 1;
            used = 0;
        } else if (used < sizeof(line) - 1) {
            line[used++] = (char)ch;
        } else {
            used = 0;                               // overlong line: drop it
        }
    }

    bool is_live = usb_live();
    if (is_live != was_live) {
        was_live = is_live;
        Serial.println(is_live ? "USB link up" : "USB link lost");
        if (!is_live && !ws_connected) {            // nothing feeding us any more
            lvl_voice_tgt = 0.0f;
            lvl_mic_tgt = 0.0f;
            gaze_live_at = 0;
        }
    }

    unsigned long now = millis();
    if (now - last_heartbeat >= 1000) {
        last_heartbeat = now;
        static uint32_t last_frames = 0;
        uint32_t frames = st_frames;
        bool dbg_on = dbg_pattern != PAT_EYE || dbg_state >= 0 || dbg_emotion >= 0 || dbg_gaze_fixed ||
                      dbg_speed != 1.0f || dbg_bright != 1.0f || dbg_off || dbg_levels;
        Serial.printf("{\"hal_display\":%lu,\"fps\":%u,\"paint_us\":%u,\"blinks\":%u,\"flicks\":%u,"
                      "\"dbg\":%d,\"link\":\"%s\"}\n",
                      now, (unsigned)(frames - last_frames), (unsigned)st_paint_us,
                      (unsigned)st_blinks, (unsigned)st_flicks, dbg_on ? 1 : 0,
                      usb_live() ? "usb" : (ws_connected ? "wifi" : "poll"));
        last_frames = frames;
    }
}

// WebSocket events from the backend stream.
static void on_ws_event(WStype_t type, uint8_t *payload, size_t length)
{
    switch (type) {
    case WStype_CONNECTED:
        ws_connected = true;
        Serial.println("Stream connected");
        break;
    case WStype_DISCONNECTED:
        if (ws_connected) Serial.println("Stream lost; falling back to polling");
        ws_connected = false;
        if (!usb_live()) {
            lvl_voice_tgt = 0.0f;
            lvl_mic_tgt = 0.0f;
            gaze_live_at = 0;
        }
        break;
    case WStype_TEXT:
        if (!usb_live()) handle_stream_message((const char *)payload, length);   // USB has priority
        break;
    default:
        break;
    }
}

void check_display_state(void)
{
    if (WiFi.status() != WL_CONNECTED) {
        return;
    }

    HTTPClient http;
    String url = "http://" + api_host + ":" + String(api_port) + "/api/hal/display";

    http.begin(url);
    http.setTimeout(2000);

    int httpCode = http.GET();

    if (httpCode == 200) {
        String response = http.getString();

        JsonDocument doc;
        if (!deserializeJson(doc, response)) apply_display_state(doc);
    } else if (httpCode < 0) {
        Serial.println("Display check failed: " + String(httpCode));
    }

    http.end();
}

void show_eye_mode(void)
{
    if (eye_obj) lv_obj_clear_flag(eye_obj, LV_OBJ_FLAG_HIDDEN);
    if (face_canvas) lv_obj_add_flag(face_canvas, LV_OBJ_FLAG_HIDDEN);
    Serial.println("Switched to EYE mode");
}

void show_face_mode(void)
{
    if (eye_obj) lv_obj_add_flag(eye_obj, LV_OBJ_FLAG_HIDDEN);
    if (face_canvas) lv_obj_clear_flag(face_canvas, LV_OBJ_FLAG_HIDDEN);
    Serial.println("Switched to FACE mode");
}

void fetch_face_frame(void)
{
    if (WiFi.status() != WL_CONNECTED || face_buffer == NULL) {
        return;
    }

    HTTPClient http;
    String url = "http://" + api_host + ":" + String(api_port) + "/api/hal/face_frame?red=true&size=480";

    http.begin(url);
    http.setTimeout(3000);

    int httpCode = http.GET();

    if (httpCode == 200) {
        int len = http.getSize();
        if (len > 0 && len < 200000) {  // Sanity check
            uint8_t *jpeg_buffer = (uint8_t *)heap_caps_malloc(len, MALLOC_CAP_SPIRAM);
            if (jpeg_buffer) {
                WiFiClient *stream = http.getStreamPtr();
                int bytesRead = stream->readBytes(jpeg_buffer, len);

                if (bytesRead == len) {
                    // Decode JPEG to canvas
                    lvgl_port_lock(-1);
                    jpeg_decode_success = (TJpgDec.drawJpg(0, 0, jpeg_buffer, len) == 1);
                    if (jpeg_decode_success && face_canvas) {
                        lv_obj_invalidate(face_canvas);
                    }
                    lvgl_port_unlock();
                }

                heap_caps_free(jpeg_buffer);
            }
        }
    } else if (httpCode < 0) {
        Serial.println("Face frame fetch failed: " + String(httpCode));
    }

    http.end();
}
