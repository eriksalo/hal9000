/*
 * WiFi for the HAL display: join a known network, or let a phone provide one.
 *
 * Credentials come from NVS (saved by the setup page) and then from secrets.h.
 * If neither works the display opens the open (no password) "HAL 9000 Eye Setup"
 * hotspot and shows a QR code; scanning it joins the phone to the hotspot,
 * where a captive page asks which WiFi network to use.
 *
 * HAL's brain (the Pi, backend_pipecat/wifi_setup) does the same thing as
 * "HAL 9000 Brain Setup". One form sets up both: whichever half is given the
 * network hops onto the other's hotspot and posts the same form there. While
 * the brain's hotspot is in range the QR code on screen points at it, because
 * the brain checks the password before passing it on.
 */

#ifndef WIFI_SETUP_H
#define WIFI_SETUP_H

#include <Arduino.h>

// Both names and the address are shared with backend_pipecat/wifi_setup/__init__.py.
#define WIFI_SETUP_AP_NAME "HAL 9000 Eye Setup"
#define WIFI_BRAIN_AP_NAME "HAL 9000 Brain Setup"
#define WIFI_BRAIN_SAVE_URL "http://10.42.0.1/save"

// Try the saved (NVS) network, then the one compiled in from secrets.h.
// Returns true once connected.
bool wifi_connect_known(uint32_t timeout_ms_each = 12000);

// Open the hotspot, show the QR code screen, and block until the display is on
// WiFi - either through the setup page or because a known network came back -
// or until the hotspot has been up, unused, for WIFI_SETUP_WINDOW_MS. Returns
// true when online; false when the window ran out (hotspot closed, station mode,
// not connected). Draws on the LVGL screen (takes the LVGL lock itself); the
// caller should have paused anything expensive that renders underneath.
bool wifi_setup_run(void);

// The open hotspot does not stay up for ever.
#define WIFI_SETUP_WINDOW_MS (15UL * 60UL * 1000UL)

// After the window ran out: start (do not wait for) another attempt at the next
// known network. Poll WiFi.status() for the result.
void wifi_begin_next_known(void);

#endif // WIFI_SETUP_H
