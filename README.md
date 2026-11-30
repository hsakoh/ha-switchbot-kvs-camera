# SwitchBot KVS Camera Custom Component for Home Assistant

Custom Component for Integrating SwitchBot Pan/Tilt Cam **Plus** with Home Assistant

## Supported devices

| Device(ProductPage)                                                                                        | Support |
| ---------------------------------------------------------------------------------------------------------- | :-----: |
| [Outdoor Spotlight Cam 1080P][OutdoorSpotlightCam1080PProduct] [[JP][OutdoorSpotlightCam1080PProductJP]]   |    -    |
| [Outdoor Spotlight Cam 2K(3MP)][OutdoorSpotlightCam2K3MPProduct] [[JP][OutdoorSpotlightCam2K3MPProductJP]] |    -    |
| [Pan/Tilt Cam][PanTiltCamProduct] [[JP][PanTiltCamProductJP]]                                              |    -    |
| [Pan/Tilt Cam 2K(3MP)][PanTiltCam2K3MPProduct] [[JP][PanTiltCam2K3MPProductJP]]                            |    -    |
| [Pan/Tilt Cam Plus 2K(3MP)][PanTiltCamPlus3MPProduct] [[JP][PanTiltCamPlus3MPProductJP]]                   |    ✅    |
| [Pan/Tilt Cam Plus 3K(5MP)][PanTiltCamPlus5MPProduct] [[JP][PanTiltCamPlus5MPProductJP]]                   |    ✅    |
| [Outdoor Pan/Tilt Cam 3K(5MP)][OutdoorPanTiltCam3K5MPProduct] [[JP][OutdoorPanTiltCam3K5MPProductJP]]      |    ✅    |
| [Indoor Cam][IndoorCamProduct] [[JP][IndoorCamProductJP]]                                                  |    -    |
| [Video Doorbell][VideoDoorbellProduct] [[JP][VideoDoorbellProductJP]]                                      |    ✅    |

[OutdoorSpotlightCam1080PProduct]: https://www.switch-bot.com/products/switchbot-outdoor-spotlight-cam?variant=43002833338535
[OutdoorSpotlightCam1080PProductJP]: https://www.switchbot.jp/products/switchbot-outdoor-spotlight-cam
[OutdoorSpotlightCam2K3MPProduct]: https://www.switch-bot.com/products/switchbot-outdoor-spotlight-cam?variant=45882280738983
[OutdoorSpotlightCam2K3MPProductJP]: https://www.switchbot.jp/products/switchbot-outdoor-spotlight-cam-3mp
[PanTiltCamProduct]: https://switch-bot.com/pages/switchbot-pan-tilt-cam
[PanTiltCamProductJP]: https://www.switchbot.jp/products/switchbot-pan-tilt-cam
[PanTiltCam2K3MPProduct]: https://switch-bot.com/pages/switchbot-pan-tilt-cam-2k
[PanTiltCam2K3MPProductJP]: https://www.switchbot.jp/products/switchbot-pan-tilt-cam-3mp
[PanTiltCamPlus3MPProduct]: https://us.switch-bot.com/pages/switchbot-pan-tilt-cam-plus-2k
[PanTiltCamPlus3MPProductJP]: https://www.switchbot.jp/products/switchbot-pan-tilt-cam-plus-3mp
[PanTiltCamPlus5MPProduct]: https://us.switch-bot.com/pages/switchbot-pan-tilt-cam-plus-3k
[PanTiltCamPlus5MPProductJP]: https://www.switchbot.jp/products/switchbot-pan-tilt-cam-plus-5mp
[OutdoorPanTiltCam3K5MPProduct]: https://www.switch-bot.com/products/outdoor-ptc-3k5mp
[OutdoorPanTiltCam3K5MPProductJP]: https://www.switchbot.jp/products/switchbot-outdoor-pan-tilt-cam-5mp
[IndoorCamProduct]: https://www.switch-bot.com/pages/switchbot-indoor-cam
[IndoorCamProductJP]: https://www.switchbot.jp/products/switchbot-indoor-cam
[VideoDoorbellProduct]: https://www.switch-bot.com/products/switchbot-video-doorbell
[VideoDoorbellProductJP]: https://www.switchbot.jp/products/switchbot-smart-video-doorbell

> [!TIP]
> If you want to integrate unsupported devices into Home Assistant:
>
> 1. These devices use TuyaSDK.
> 2. Remove the camera from the SwitchBot app.
> 3. Register the camera in the [Smart Life app](https://play.google.com/store/apps/details?id=com.tuya.smartlife&hl=en).
> 4. You can use the [Tuya integration](https://www.home-assistant.io/integrations/tuya/).

> [!IMPORTANT]
> The following support documentation has been published.
>
> [How to View My SwitchBot Camera's Videos via Home Assistant? – SwitchBot Help Center](https://support.switch-bot.com/hc/en-us/articles/31984833990423-How-to-View-My-SwitchBot-Camera-s-Videos-via-Home-Assistant) [[JP]](https://support.switch-bot.com/hc/ja/articles/31984833990423-Home-Assistant%E3%81%ABSwitchBot%E3%82%AB%E3%83%A1%E3%83%A9%E6%98%A0%E5%83%8F%E3%82%92%E8%A1%A8%E7%A4%BA%E3%81%99%E3%82%8B)
>
> It appears that an official feature enabling operation as an ONVIF/RTSP camera will be offered in the future.
>
> (As of now—June 10, 2025—it was not yet configurable.)

## Supported features for Video Doorbell

| Feature       | Description                |
| ------------- | -------------------------- |
| Camera Stream | Displays the camera Stream |

Currently, **Audio is not supported**. This is due to two reasons:

- Specifying an audio codec other than AAC causes the camera to respond with a broken SDP.
- go2rtc (pion?) does not support the AAC codec in WebRTC.

## Supported features for Pan/Tilt Cam Plus & Outdoor Pan/Tilt Cam 3K

| Feature              | Description                                                                           |
| -------------------- | ------------------------------------------------------------------------------------- |
| Camera Stream        | Displays the camera Stream                                                            |
| Pan/Tilt             | Currently, pressing the button once behaves the same as tapping in the smartphone app |
| Pan/Tilt Calibration |                                                                                       |
| Motion Tracking      | Sets motion tracking                                                                  |
| Night Vision         | Sets night vision                                                                     |
| Night Full Color     | Sets night full color                                                                 |
| Privacy Mode         | Sets privacy mode                                                                     |
| Time Watermark       | Sets the display of date, time, and logo                                              |
| Anti Flicker         | Select anti-flicker 　 mode                                                           |
| **Preset**           | --                                                                                    |
| Create Preset        | Saves the current Pan/Tilt position as a preset with a name                           |
| Remove Preset        | Removes the selected preset from the dropdown                                         |
| Move To Preset       | Moves to the selected preset from the dropdown                                        |
| **Recording**        | --                                                                                    |
| Local Recording      | Sets recording to the SD card                                                         |
| Recording Mode       | Select recording mode                                                                 |
| Mute Recording       | Sets whether to record audio during recording                                         |
| **Configuration**    | --                                                                                    |
| Auto Upgrade         | Sets whether to perform automatic firmware updates                                    |
| Intercom Mode        | Sets the direction of communication                                                   |
| Volume Level         | Sets the communication volume                                                         |
| Cruise Mode          | Sets cruise mode                                                                      |
| Flip View            | Sets the inversion of the video                                                       |
| Motion Detection     | Sets motion detection                                                                 |
| Sensitivity Level    | Sets the sensitivity level of motion detection                                        |
| Detect Human         | Sets human detection for motion detection                                             |
| Indicator Light      | Sets the indicator light                                                              |
| **Diagnostics**      | --                                                                                    |
| IP Address           | Displays the camera's IP address                                                      |
| WiFi Signal          | Displays the WiFi signal strength                                                     |
| WiFi Name            | Displays the SSID of the connected WiFi                                               |
| SdCard Free(GB)      | Displays the free space on the SD card                                                |
| SdCard Total(GB)     | Displays the total space of the SD card                                               |
| SdCard Used(GB)      | Displays the used space on the SD card                                                |

Currently, **Audio is not supported**. This is due to two reasons:

- Specifying an audio codec other than AAC causes the camera to respond with a broken SDP.
- go2rtc (pion?) does not support the AAC codec in WebRTC.

The following features are not currently implemented. Pull requests are welcome:

- Triggering alerts
- Enumerating events
- Viewing event and recorded footage
- Setting detection time zones, detection areas, and detection alerts for motion detection
- Setting preset points
- Cloud storage-related operations (requires a paid subscription)

## Installation

### Requirement

#### Pan/Tilt Cam Plus
- Ensure that the version of Home Assistant Core is **2025.4.1** or later.
  - This is because the [go2rtc](https://github.com/AlexxIT/go2rtc) integrated into Home Assistant Core needs to be version [v1.9.9](https://github.com/AlexxIT/go2rtc/releases/tag/v1.9.9) or later.
  - If you are using a self-hosted go2rtc with Home Assistant, update the self-hosted go2rtc version to v1.9.9 or later.
    - Self-hosted refers to configuring go2rtc/url as described on [here](https://www.home-assistant.io/integrations/go2rtc/).

#### Video Doorbell
- Ensure that the version of Home Assistant Core is **2025.11.0** or later.
  - This is because the [go2rtc](https://github.com/AlexxIT/go2rtc) integrated into Home Assistant Core needs to be version [v1.9.11](https://github.com/AlexxIT/go2rtc/releases/tag/v1.9.11) or later.
  - If you are using a self-hosted go2rtc with Home Assistant, update the self-hosted go2rtc version to v1.9.11 or later.
    - Self-hosted refers to configuring go2rtc/url as described on [here](https://www.home-assistant.io/integrations/go2rtc/).

### With HACS

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=hsakoh&repository=ha-switchbot-kvs-camera&category=integration)

### Manual

1. Copy the `switchbot_camera` directory from `custom_components` in this repository and place inside your Home Assistant's `custom_components` directory.
2. Restart Home Assistant
3. Follow the instructions in the `Setup` section

### Setup

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=switchbot_camera)

## Configuration

- Configure the integration via UI Config Flow.

  - Enter your SwitchBot account ID and password.

- Optionally, you can configure the following settings:

  | Option                 | Description                                                                                                                                                                            |
  | ---------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
  | Camera Resolution      | Sets the camera resolution. You can choose between SD and HD.                                                                                                                          |
  | Snapshot Enable        | Specifies whether to generate snapshots for display on cards, etc.<br>However, frequent snapshot retrieval may affect connection stability as it also establishes a WebRTC connection. |
  | Snapshot Cache Expires | Regardless of the card update frequency, the component internally caches snapshots and responds.<br>Specify the cache duration in seconds.                                             |

![image](_images/01.png)

## Two-way talk (TALK)

This integration provides the `switchbot_camera.talk` service and the
`switchbot_camera_talk_result` event. It does not add a button, change camera
volume or intercom settings, or change the existing go2rtc video path.
TALK is experimental and firmware-dependent. It has been validated on the
**Outdoor Pan/Tilt Cam 3K** (W1156000) only; the service is available on every
camera entity, but other models are untested and may not play audio.

### Requirements and isolation

The existing integration account, token refresh, discovered device metadata and
normalized login identity are reused. TALK requests temporary native AWS
credentials with `awsCredentials/getForDevice`; it deliberately does not fall
back to `connectAsViewer` or channel-name discovery. Credentials and signed URLs
stay in memory and cross an anonymous stdin pipe, never command arguments or
files. No separate account, phone, credential manager or microphone is needed.

TALK runs in a dedicated Python virtual environment (tested on Python 3.13 and
HAOS Core Python 3.14.6 / aarch64 Alpine). The legacy DCEP shim
uses aiortc **1.15.0** private interfaces and refuses other versions. The tested
runtime uses **av 17.0.0** (within aiortc 1.15.0's declared `av<18` range).
HA Core's upstream `stream` manifest currently pins
**av 19.0.0**, so adding these requirements to the integration manifest would
risk breaking Core's resolver or media stack. The main manifest is unchanged;
HA never imports aiortc/av from the TALK worker. See
[Core stream requirements](https://github.com/home-assistant/core/blob/dev/homeassistant/components/stream/manifest.json).

Create the helper environment **inside the same host/container filesystem and
architecture as HA**, without changing HA's Python environment:

```sh
python3.13 -m venv /config/talk-venv
/config/talk-venv/bin/python -m pip install -r /config/custom_components/switchbot_camera/talk/requirements.txt
```

Set the integration option **TALK virtual environment path** to
`/config/talk-venv` (the directory, not its Python executable). An empty option
leaves video working but TALK returns `FAILED`. HA OS users need a separately
provisioned environment visible inside Core; a venv created on an unrelated host
or add-on is not sufficient. Automatic environment installation is not provided.
For HAOS, create it using Core's own interpreter, for example from an SSH app
with Docker access:

```sh
docker exec homeassistant uv venv --python /usr/local/bin/python /config/talk-venv
docker exec homeassistant uv pip install --python /config/talk-venv/bin/python --index-strategy unsafe-best-match -r /config/custom_components/switchbot_camera/talk/requirements.txt
docker exec homeassistant /config/talk-venv/bin/python -c 'import aiortc,av,pylibsrtp,cryptography,ssl; print(av.Codec("aac", "w"))'
```

The index strategy permits the pinned packages from PyPI when HA's trusted
additional wheel index has only other versions. Native AAC is provided by PyAV;
no libfaac/libfdk encoder or changes to Core's own packages are needed.
The signaling adapter imports `RTCIceServer` directly from aiortc, rather than
relying on a re-export from the candidate helper.

### Usage

Target exactly one camera entity or its HA device ID. Supply exactly one source:
`tone: beep`, or `media_file` naming a local file. A tone takes `hz` (default
700), `level` (default 1.0, full scale) and `length` (default 4.8 seconds). A
media file takes an optional `duration`; omit it to send the whole file.
`use_two_way` defaults to true. False chooses half-duplex ON control; it is not a
persistent camera mode setting. Do not run a native app TALK session at the same
time.

```yaml
action: switchbot_camera.talk
target:
  entity_id: camera.your_camera
data:
  tone: beep
  length: 4.8
  use_two_way: true
response_variable: talk_result
```

For a file, replace the tone fields with `media_file: talk/announcement.wav`.
Relative paths are resolved under HA's configuration directory. Absolute paths
and symlink targets must be under the configuration directory or an
`allowlist_external_dirs` entry; HA enforces this with `is_allowed_path` after
resolving symlinks. The file is decoded by the TALK helper with PyAV, so any
format that PyAV can read works (WAV, MP3, FLAC and others); the helper resamples
to 48 kHz mono. Prefer `config/talk` for private audio: files under `config/www`
may be served publicly by HA. No audio is played locally or recorded from a
microphone.

### Results and validation

The optional service response and `switchbot_camera_talk_result` event contain
`entity_id`, `audio_sent`, `on_sack`, `off_sack`, `ack`, `outcome` and
`acoustic: UNKNOWN`. Setup/worker errors may add a fixed `error` code.
Failures also include bounded `error_code`, `error_type`, and `error_message`
when available, and the same sanitized summary is logged by HA. Exception
messages use a fixed public vocabulary, never raw SDK/exception text, signed
URLs, credentials or SDP. Worker stdout is JSON-only; raw worker stderr is not
persisted or forwarded. `AWS_WSS_FAILURE` + `AttributeError`, for example,
identifies a missing runtime attribute at the signaling boundary.

- `audio_sent`: real outbound audio RTP sender statistics advanced, not merely a
  local pre-SRTP send hook or queued PCM.
- `on_sack` / `off_sack`: authenticated SCTP SACK delivered the exact current
  association's audioTrack ON/OFF text. Local send is not SACK delivery.
- `ack`: integer application reply codes whose type and identifier match this
  session. Empty means not observed; code semantics are undocumented. Neither
  an application reply nor SACK establishes successful decoding or audibility.
- `VALID`: audio was sent, the entire admitted PCM budget was emitted, and both
  real ON and OFF SACKs were observed without an execution failure.
- `STALLED`: a timeout or incomplete transport/audio/control sequence. It is not
  an acoustic negative.
- `FAILED`: invalid configuration, local dependency, signaling or execution
  failure. Invalid schema/target/permission requests are rejected before running.

Only one TALK can run per physical camera; concurrent calls return `FAILED`
with `CAMERA_BUSY` rather than queueing. Entity unload cancels its owned worker.
Startup and the ON-SACK gate are finite. The session ends at a cutoff derived
from the decoded audio length plus fixed readiness and cleanup allowances; there
is no outer timer cutting audio short. Cleanup disables PCM before OFF and waits finitely for real OFF SACK
before closing the peer. Cancellation sends SIGTERM for cooperative cleanup,
then kills/reaps an unresponsive helper after 15 seconds. A network loss can
prevent remote OFF delivery; this is never reported as acknowledged silence.

About **40% of observed sessions stalled**, sometimes after DCEP OPEN delivery.
If `STALLED`, retry the identical request **once** after completion. There is no
automatic retry, so an automation cannot accidentally repeat audible audio.
`VALID` is transport validation only. Acoustic validation requires an independent,
fully covered receiver measurement; this service never claims the camera was
audible and does not change its volume.

### Native profile

The AAC/SDP profile comes from native-app capture and comparison, not from an
assumption that the camera implements generic AAC-hbr: audio PT96 `AAC/16000`,
no AAC fmtp, sendrecv, the native codec list, video H264127 first, SHA256-only
wire fingerprint, raw AAC-LC mono 16 kHz at 10 kb/s, timestamp increments of
1024 and RTP marker only on the first packet. PCM starts after real ON SACK plus
a 300 ms settle period. The legacy KVS DCEP shim labels its local opening as
`legacy_assumed_open` only after delivery of our exact OPEN; it never fabricates
a remote DCEP ACK. Answer compatibility derives omitted transport attributes
only from an explicit, consistent BUNDLE in that same answer and retains DTLS
fingerprint verification; conflicts are refused. Native-app observations
describe interoperability, not vendor support.

### Development checks

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -m pytest -q
# Optional real codec + authenticated localhost SRTP coverage:
.venv/bin/python -m pip install -r custom_components/switchbot_camera/talk/requirements.txt
.venv/bin/python -m pytest -q
.venv/bin/ruff check custom_components/switchbot_camera/talk custom_components/switchbot_camera/talk_service.py tests
.venv/bin/ruff format --check custom_components/switchbot_camera/talk custom_components/switchbot_camera/talk_service.py tests
```

Tests run without a Home Assistant runtime; codec tests use `importorskip` when
aiortc/av are absent. The loopback test denies non-localhost socket traffic.
