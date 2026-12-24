# Mini HAL camera

Firmware for a Seeed XIAO ESP32S3 Sense that gives the mini HAL eyes. It joins WiFi and posts
800x600 JPEG frames to the headless brain (`backend_pipecat`, `CAMERA_TYPE=remote`), which does
the face recognition, presence, eye gaze and the `analyze_camera` tool. The board does no vision
itself.

The brain answers each frame with how long to wait before the next one: about a second when
nobody is in view, a third of a second while someone is there or HAL is talking.

## Build and flash

```bash
cp src/secrets.h.example src/secrets.h     # WiFi, brain URL, DEVICE_TOKEN, OTA password
pio run -e xiao -t upload                  # first time, over USB
pio device monitor                         # joins WiFi, then posts quietly
```

Once it is in the case, update it over WiFi:

```bash
HAL_OTA_PASSWORD=<OTA_PASSWORD from secrets.h> pio run -e xiao_ota -t upload
```

`hal-mini-cam.local` may not resolve from Windows; pass `--upload-port <ip>` then.

## Notes

- Plain `http://` on the LAN is the normal case, the same as the mini's own link. For an
  `https://` URL set `HAL_ROOT_CA` in `secrets.h`; without it the camera will not send.
- If the picture is upside down in the case, set `CAMERA_ROTATE_180=true` on the brain.
- Leave the stick-on heatsink off: it does not fit behind the faceplate, and at these frame
  rates the board does not need it.
- The camera mount is in `../mini_case` (lens hole in the faceplate, `camclip` strap).

## No picture?

If the sensor does not start, the board says so: the brain's dashboard shows the reason in
the camera panel, and the board retries every 10 seconds.
