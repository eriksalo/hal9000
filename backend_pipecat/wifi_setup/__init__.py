"""Wi-Fi setup hotspot for HAL's brain (the Raspberry Pi).

When the Pi has no usable network it opens the "HAL 9000 Brain Setup" hotspot and
serves a page that asks which Wi-Fi to join. Standard library only, run with the
system python as root, so it works with no internet, no venv and no hal.service.

    sudo python3 -m wifi_setup            # what hal-wifi-setup.service runs
    python3 -m wifi_setup --dry-run --force-ap   # serve the page, change nothing
"""

BRAIN_AP_SSID = "HAL 9000 Brain Setup"
EYE_AP_SSID = "HAL 9000 Eye Setup"      # esp32_display/src/wifi_setup.h: WIFI_SETUP_AP_NAME
BRAIN_AP_ADDRESS = "10.42.0.1"          # esp32_display/src/wifi_setup.cpp: BRAIN_SAVE_URL
EYE_PORTAL_SAVE_URL = "http://192.168.4.1/save"
