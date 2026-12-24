// Mini HAL camera: a Seeed XIAO ESP32S3 Sense that posts JPEG frames to the
// headless brain. All vision (faces, presence, gaze, "what do you see") runs in
// the brain; this board only captures and sends.
//
//   POST <HAL_CAMERA_URL>      body: one JPEG
//     Authorization: Bearer <HAL_DEVICE_TOKEN>
//     Device-Id: <MAC>
//   200 {"interval_ms": N}     how long to wait before the next frame
//
// If the camera does not start, the same POST goes out with an empty body and an
// X-Camera-Error header, so the dashboard can say why there is no picture, and
// the start is retried.
//
// The brain sets the pace: about one frame a second when the room is empty,
// faster while someone is in view or HAL is talking. That keeps the board cool
// inside the case.

#include <Arduino.h>
#include <ArduinoOTA.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <Wire.h>

#include "esp_camera.h"
#include "secrets.h"

// XIAO ESP32S3 Sense camera connector
#define PIN_XCLK 10
#define PIN_SIOD 40
#define PIN_SIOC 39
#define PIN_D0 15
#define PIN_D1 17
#define PIN_D2 18
#define PIN_D3 16
#define PIN_D4 14
#define PIN_D5 12
#define PIN_D6 11
#define PIN_D7 48
#define PIN_VSYNC 38
#define PIN_HREF 47
#define PIN_PCLK 13

static const char *HOSTNAME = "hal-mini-cam";
static const uint32_t MIN_INTERVAL_MS = 100;
static const uint32_t MAX_INTERVAL_MS = 10000;
static const uint32_t DEFAULT_INTERVAL_MS = 1000;
static const uint32_t MAX_BACKOFF_MS = 15000;
static const uint32_t WIFI_GIVE_UP_MS = 120000;  // reboot after this long offline
static const uint16_t HTTP_TIMEOUT_MS = 5000;

static WiFiClient plain_client;
static WiFiClientSecure secure_client;
static HTTPClient http;

static const uint32_t CAMERA_RETRY_MS = 10000;

static bool camera_ok = false;
static bool updating = false;
static String camera_problem;
static uint32_t last_camera_try_ms = 0;
static bool url_usable = true;
static uint32_t interval_ms = DEFAULT_INTERVAL_MS;
static uint32_t last_post_ms = 0;
static uint32_t failures = 0;
static uint32_t offline_since_ms = 0;
static String device_id;

static bool is_https() { return String(HAL_CAMERA_URL).startsWith("https://"); }

// One ID register, or -1 if the sensor does not answer. OmniVision's newer sensors
// use 16-bit register addresses, everything else 8-bit.
static int read_register(uint8_t address, uint16_t reg, bool wide) {
  Wire.beginTransmission(address);
  if (wide) Wire.write(reg >> 8);
  Wire.write(reg & 0xff);
  if (Wire.endTransmission() != 0 || Wire.requestFrom(address, (uint8_t)1) != 1) return -1;
  return Wire.read();
}

// What answers on the camera's control bus, with its ID registers; empty if nothing does.
static String describe_sensor() {
  ledcAttach(PIN_XCLK, 20000000, 1);  // sensors need their clock running to answer
  ledcWrite(PIN_XCLK, 1);
  delay(20);
  Wire.begin(PIN_SIOD, PIN_SIOC, 100000);
  String found;
  for (uint8_t address = 0x08; address < 0x78; address++) {
    Wire.beginTransmission(address);
    if (Wire.endTransmission() != 0) continue;
    char line[96];
    snprintf(line, sizeof(line), " addr 0x%02x: 0a/0b=%x/%x f0/f1=%x/%x 300a/300b=%x/%x", address,
             read_register(address, 0x0a, false), read_register(address, 0x0b, false),
             read_register(address, 0xf0, false), read_register(address, 0xf1, false),
             read_register(address, 0x300a, true), read_register(address, 0x300b, true));
    found += line;
  }
  Wire.end();
  ledcDetach(PIN_XCLK);
  return found;
}

static bool init_camera() {
  camera_config_t config = {};
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = PIN_D0;
  config.pin_d1 = PIN_D1;
  config.pin_d2 = PIN_D2;
  config.pin_d3 = PIN_D3;
  config.pin_d4 = PIN_D4;
  config.pin_d5 = PIN_D5;
  config.pin_d6 = PIN_D6;
  config.pin_d7 = PIN_D7;
  config.pin_xclk = PIN_XCLK;
  config.pin_pclk = PIN_PCLK;
  config.pin_vsync = PIN_VSYNC;
  config.pin_href = PIN_HREF;
  config.pin_sccb_sda = PIN_SIOD;
  config.pin_sccb_scl = PIN_SIOC;
  config.pin_pwdn = -1;
  config.pin_reset = -1;
  config.xclk_freq_hz = 20000000;
  config.pixel_format = PIXFORMAT_JPEG;
  config.frame_size = FRAMESIZE_SVGA;  // 800x600: enough for faces across a room
  config.jpeg_quality = 12;
  config.fb_count = 2;
  config.fb_location = CAMERA_FB_IN_PSRAM;
  config.grab_mode = CAMERA_GRAB_LATEST;  // never send a frame that sat in the queue

  if (!psramFound()) {
    camera_problem = "The camera board found no PSRAM. Check memory_type in platformio.ini.";
    Serial.println("camera: no PSRAM found; check board_build.arduino.memory_type");
    return false;
  }
  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {
    // The driver gives the same error for "no sensor" and "unknown sensor", so look.
    String sensor = describe_sensor();
    camera_problem = sensor.length()
                         ? "The camera sensor did not start (" + String(esp_err_to_name(err)) + "). On its bus:" + sensor
                         : String("No camera sensor answers. Reseat the camera ribbon and the Sense board on the XIAO.");
    Serial.printf("camera: init failed 0x%x (is the camera board seated?)\n", err);
    return false;
  }
  sensor_t *sensor = esp_camera_sensor_get();
  if (sensor && sensor->id.PID == OV3660_PID) {
    // Newer Sense boards ship an OV3660, which reads out upside down and oversaturated.
    sensor->set_vflip(sensor, 1);
    sensor->set_brightness(sensor, 1);
    sensor->set_saturation(sensor, -2);
  }
  camera_problem = "";
  Serial.printf("camera: ready (sensor 0x%x)\n", sensor ? sensor->id.PID : 0);
  return true;
}

// The factory MAC, read from eFuse: WiFi.macAddress() is all zeros until the radio is up.
static String factory_mac() {
  uint64_t raw = ESP.getEfuseMac();
  const uint8_t *b = (const uint8_t *)&raw;
  char text[18];
  snprintf(text, sizeof(text), "%02x:%02x:%02x:%02x:%02x:%02x", b[0], b[1], b[2], b[3], b[4], b[5]);
  return String(text);
}

static void start_wifi() {
  WiFi.mode(WIFI_STA);
  WiFi.setHostname(HOSTNAME);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("wifi: joining %s\n", WIFI_SSID);
}

static void start_ota() {
  ArduinoOTA.setHostname(HOSTNAME);
  ArduinoOTA.setPassword(OTA_PASSWORD);
  ArduinoOTA.onStart([]() {
    // The camera and the updater both want the flash and PSRAM; stop capturing.
    updating = true;
    if (camera_ok) {
      esp_camera_deinit();
      camera_ok = false;
    }
    Serial.println("ota: update starting");
  });
  ArduinoOTA.onError([](ota_error_t error) {
    Serial.printf("ota: failed (%u); restarting\n", error);
    ESP.restart();
  });
  ArduinoOTA.begin();
}

// The value of "interval_ms" in a small JSON reply, or 0 if it is not there.
static uint32_t parse_interval_ms(const String &body) {
  int key = body.indexOf("\"interval_ms\"");
  if (key < 0) return 0;
  int colon = body.indexOf(':', key);
  if (colon < 0) return 0;
  long value = body.substring(colon + 1).toInt();
  return value > 0 ? (uint32_t)value : 0;
}

static uint32_t backoff_ms() {
  uint32_t wait = DEFAULT_INTERVAL_MS << min(failures, (uint32_t)4);
  return min(wait, MAX_BACKOFF_MS);
}

// Send one frame, or, when there is none to send, the reason.
static void post_frame() {
  camera_fb_t *frame = camera_ok ? esp_camera_fb_get() : nullptr;
  if (camera_ok && !frame) {
    camera_problem = "The camera started but returned no image.";
    Serial.println("camera: capture failed");
  }

  bool begun = is_https() ? http.begin(secure_client, HAL_CAMERA_URL) : http.begin(plain_client, HAL_CAMERA_URL);
  if (!begun) {
    if (frame) esp_camera_fb_return(frame);
    url_usable = false;
    Serial.println("post: HAL_CAMERA_URL is not a usable URL; not sending");
    return;
  }
  http.setReuse(true);
  http.setTimeout(HTTP_TIMEOUT_MS);
  http.addHeader("Authorization", String("Bearer ") + HAL_DEVICE_TOKEN);
  http.addHeader("Device-Id", device_id);
  int status;
  if (frame) {
    http.addHeader("Content-Type", "image/jpeg");
    status = http.POST(frame->buf, frame->len);
    esp_camera_fb_return(frame);
  } else {
    http.addHeader("X-Camera-Error", camera_problem);
    status = http.POST((uint8_t *)nullptr, 0);
  }

  if (status == 200) {
    uint32_t wanted = parse_interval_ms(http.getString());
    interval_ms = constrain(wanted ? wanted : DEFAULT_INTERVAL_MS, MIN_INTERVAL_MS, MAX_INTERVAL_MS);
    if (failures) Serial.println("post: brain is reachable again");
    failures = 0;
  } else {
    // Log the first failure of a run, not every retry.
    if (failures == 0) {
      Serial.printf("post: failed (%d %s); backing off\n", status,
                    status < 0 ? http.errorToString(status).c_str() : "from the brain");
    }
    failures++;
    interval_ms = backoff_ms();
  }
  http.end();
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("\nmini HAL camera");
  device_id = factory_mac();

  if (is_https()) {
#ifdef HAL_ROOT_CA
    secure_client.setCACert(HAL_ROOT_CA);
#else
    url_usable = false;
    Serial.println("post: https URL but no HAL_ROOT_CA in secrets.h; refusing to send the token unverified");
#endif
  }

  camera_ok = init_camera();
  last_camera_try_ms = millis();
  start_wifi();
  start_ota();
}

void loop() {
  uint32_t now = millis();
  if (WiFi.status() != WL_CONNECTED) {
    if (offline_since_ms == 0) {
      offline_since_ms = now ? now : 1;
      Serial.println("wifi: not connected");
    } else if (now - offline_since_ms > WIFI_GIVE_UP_MS) {
      Serial.println("wifi: offline too long; restarting");
      ESP.restart();
    }
    delay(200);
    return;
  }
  if (offline_since_ms != 0) {
    offline_since_ms = 0;
    Serial.printf("wifi: connected, %s, id %s\n", WiFi.localIP().toString().c_str(), device_id.c_str());
  }

  ArduinoOTA.handle();
  if (!camera_ok && !updating && now - last_camera_try_ms >= CAMERA_RETRY_MS) {
    camera_ok = init_camera();
    last_camera_try_ms = millis();
  }
  if (!updating && url_usable && now - last_post_ms >= interval_ms) {
    last_post_ms = now;
    post_frame();
  }
  delay(5);
}
