/*
 * WiFi for the HAL display: join a known network, or let a phone provide one.
 *
 * Credentials come from NVS (saved by the setup page) and then from secrets.h.
 * If neither works the display opens a "hal9000" hotspot and shows a QR code;
 * scanning it joins the phone to the hotspot, where a captive page asks which
 * WiFi network to use. Same flow as the Daily Painting photo frames.
 */

#ifndef WIFI_SETUP_H
#define WIFI_SETUP_H

#include <Arduino.h>

#define WIFI_SETUP_AP_NAME "hal9000"

// Try the saved (NVS) network, then the one compiled in from secrets.h.
// Returns true once connected.
bool wifi_connect_known(uint32_t timeout_ms_each = 12000);

// Open the hotspot, show the QR code screen, and block until the display is on
// WiFi - either through the setup page or because a known network came back.
// Draws on the LVGL screen (takes the LVGL lock itself); the caller should have
// paused anything expensive that renders underneath.
void wifi_setup_run(void);

#endif // WIFI_SETUP_H
