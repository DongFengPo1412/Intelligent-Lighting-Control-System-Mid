# Intelligent Lighting Control System — Mid

A multimodal lighting prototype combining two ESP32 controllers, Jetson Nano, online speech, and playback-spectrum visualization.

[简体中文](README_ZH.md) · **English** · [日本語](README_JA.md)

**Explore:** [Modules and versions](docs/technical-notes.en.md#source-map) · [Audio processing](docs/technical-notes.en.md#audio) · [Display and games](docs/technical-notes.en.md#display-games) · [Vision](docs/technical-notes.en.md#vision) · [Setup](docs/setup.en.md)

Mid, also called “智光魔方”, is the intermediate course prototype in **Basic → Mid → Pro**. An ESP32-S3 uses the open-source XiaoZhi client for online speech services, an ESP32-WROOM-32 runs effects and games, and Jetson Nano recognizes predefined gestures and enrolled faces, sending display-mode commands over UART.

Building on [Basic](https://github.com/DongFengPo1412/Intelligent-Lighting-Control-System-Basic)'s fixed offline commands and random music effects, this stage adds server-side voice tool calls, FFT analysis of actual playback audio, vision controls, and Tetris. [Pro](https://github.com/DongFengPo1412/Intelligent-Lighting-Control-System-Pro) is a separate implementation; this page covers Mid only.

![Course prototype with two ESP32 boards, speaker, and tiled panels](docs/images/hardware_overview.jpg)

The course photograph shows four 8×8 tiles. The current firmware maps a single 16×16 panel in serpentine rows. Both WROOM and S3 firmware builds passed locally.

## System architecture

```mermaid
flowchart LR
    User[User speech] --> S3[ESP32-S3 XiaoZhi client]
    S3 <--> Service[Online speech service and MCP tool calls]
    S3 --> DSP[512-point FFT of playback PCM]
    DSP -->|UART band data| WROOM[ESP32-WROOM-32 modes and display]
    S3 -->|UART mode number| WROOM
    Camera[Camera] --> Jetson[Jetson gesture or face script]
    Jetson -->|UART mode number| WROOM
    Phone[Phone Blinker six buttons] -->|Wi-Fi| WROOM
    WROOM --> Matrix[16x16 WS2812B]
```

The S3 handles the speech client and playback analysis; WROOM handles pixels, serial dispatch, and game updates. Vision scripts are launched separately, without a unified face/gesture fusion scheduler. Online dialogue and song requests depend on external services; basic serial effects and game logic execute on WROOM.

## Features and implementation

| Feature | Implementation | Scope |
| :--- | :--- | :--- |
| **Voice control** | XiaoZhi handles audio and sessions. `self.device.set_light_mode` checks for a supported integer mode before sending it over UART. | Integrates an existing speech framework; no locally trained project LLM. Music search/playback requires server-side tools. |
| **Effects and expressions** | FastLED fill, HSV, sinusoidal, and fading functions combined with custom pixel geometry. | Modes 1–14 include solid colors, rainbow, breathing, meteor, stars, rain, ripples, and faces; not all are animations. |
| **Playback spectrum** | Hann window, 512-point FFT, sixteen band averages, normalization, and logarithmic amplitude compression on playback-queue PCM. | Visualizes speaker-bound audio rather than ambient sound; WROOM applies empirical decay and color overlays. |
| **Two matrix games** | Snake implements wrapping, self-collision, and food-driven speed changes. Tetris implements seven shapes, rotation, collision, and line clearing. | Modes 19/21 start each game. Modes 20/22 show scores up to 9999 using 5×3 glyphs. Both games accept immediate restarts after game over. |
| **Phone control** | `BLINKER_WIFI` binds W/S/A/D/E/F buttons. | Direction/rotation/down and two game launchers; no phone color picker or general effect-selector callback. |
| **Gesture and face events** | Rules on MediaPipe Hands landmarks; Haar detection followed by OpenCV LBPH matching against enrolled images. | Open hand/victory/fist map to 5/6/7; enrolled names `ylk`/`zzc` map to 1/2, red/blue. Conflicting face commands in the same frame leave the current mode unchanged. |

[Modes, algorithms, source references, and limitations](docs/technical-notes.en.md)

## Engineering design

- **Task allocation across nodes:** speech/playback analysis, vision, and display execution use separate processors connected by a text serial protocol, allowing input paths to be debugged independently.
- **Shared coordinate mapping:** drawing and spectrum output use `MatrixLayout::PixelIndex`, currently computing alternating row directions on one 16×16 panel.
- **Audio-to-display path:** The S3 sends `f,beat,b0,...,b15`. If FFT initialization, the transform or bit reversal fails, it skips that frame and resumes on the next window. WROOM parses and refreshes spectra immediately; ordinary modes submit display updates from the loop at intervals greater than 30 ms.
- **Mode conflict handling:** complete valid UART mode commands from S3, Jetson or USB can switch immediately, including leaving music; the old 1.2 s UART guard is gone. Blinker E/F game launchers still reject mode 15, so arbitration remains input-specific.

Equations, band boundaries, game details, and protocol issues are in the [technical notes](docs/technical-notes.en.md). Deployment and feature checks are in the [operation guide](docs/setup.en.md).

## Course demonstration and current status

| Matrix display frame | Phone game-control frames |
| :---: | :---: |
| ![Matrix display on the course prototype](docs/images/demo_music_spectrum.png) | ![Phone buttons and matrix during the course demonstration](docs/images/demo_retro_arcade.png) |

[Watch the course demonstration](https://www.bilibili.com/video/BV192GR6kEHy). These images and video illustrate the course prototype; they do not establish FFT latency, recognition accuracy, or performance of the current single-panel revision. Vision frames are included in the [technical notes](docs/technical-notes.en.md#vision).

Verification includes 34 WebAssembly checks, [task startup, Wi-Fi setup recording, activation retries, push-to-talk, wake word, AFE turn boundaries, I²S idle shutdown, TTS sequencing, sample-rate recovery and Opus encoder retry tests](tests/test_tts.py). Both WROOM and S3 firmware builds passed. The S3 build used ESP-IDF v5.5.4, the `bread-compact-wifi` board profile, a local `sdkconfig` and locally installed dependencies.

## Quick start

1. Identify whether the hardware matches the current single-panel serpentine mapping or historical tiled layout; verify power and UART wiring.
2. WROOM uses Arduino ESP32, FastLED and Blinker. Keep `Config.h`, copy `Config.example.h` to `Config.private.h` and fill in the credentials locally.
3. The S3 uses ESP-IDF; the current dependency manifest requires **>=5.5.2**. Select the actual board, audio pins, and assets before building; `set-target` alone does not configure the hardware.
4. Jetson needs compatible OpenCV contrib, MediaPipe, NumPy, pyserial, a camera, and a display environment. Check serial communication before launching either the gesture or face program.

Commands, configuration snippets, keys, and prerequisites are in [setup and operation](docs/setup.en.md).

## Team, further work, and license

This is a team course project maintained by **Chaoran Liu / 刘超然**. Course slides list Liu, Zichen Zhang / 张子琛, and Like Yang / 杨立科, but do not establish individual authorship of each module. The software is not attributed entirely to one person.

Next, check Flash capacity, partitioning, panel layout and UART wiring on the target hardware, then verify the different mode-switching policies for phone and UART input. Offline tests cover silence frames, protocol validation and game boundaries.

[Technical notes](docs/technical-notes.en.md) · [Setup](docs/setup.en.md) · [Basic](https://github.com/DongFengPo1412/Intelligent-Lighting-Control-System-Basic) · [Pro](https://github.com/DongFengPo1412/Intelligent-Lighting-Control-System-Pro)

The repository uses the [MIT License](LICENSE). The S3 tree retains XiaoZhi client code and upstream documentation. ESP-DSP, ESP-SR, FastLED, Blinker, OpenCV, MediaPipe, and other dependencies retain their own licenses. Project work covers application integration, control protocols, spectrum rendering, games, and vision-triggered interaction; library algorithms are not presented as original project algorithms.

## Maintenance and validation

The firmware sends a beat flag and sixteen bands in silence frames and validates spectrum field count/ranges before updating. After 500 ms without a valid frame, decay continues every 30 ms; zero input no longer forces a lit bottom row. Serial reception uses a fixed 96-byte buffer, discards oversized frames and frames containing NUL through the next delimiter, permits modes 0–16 and 19–22, and requires CR/LF from every sender. Explicit valid mode commands, including 0, can exit music immediately instead of being discarded by the old guard.

Connect S3 GPIO17 TX to WROOM GPIO16 RX with signal ground. Reverse UART is unused: WROOM TX is -1 and S3 does not assign GPIO18 to RX. GPIO18 remains available to the lamp controller; remove the old WROOM-to-S3 reverse wire. Confirm the actual board wiring before operation.

The S3 starts audio only when the input, output and Opus tasks and the power timer are ready. If an AFE task fails to start, the affected wake word or voice processing path stays inactive and retries the next time it is enabled.

When a setup recording reaches its limit, the S3 exits the test after playback without another BOOT press. On exit, the S3 starts activation if Wi-Fi is connected. If the activation task cannot start, the S3 retries twice on successive clock ticks, then prompts the user to reconnect or restart.

If a manual OTA update fails, the S3 returns to standby and re-enables wake-word detection once the audio service restarts. Updates at startup still follow the activation sequence.

The S3 uses a 200 ms timeout for I²S microphone reads. When listening resumes, the audio front end (AFE) discards late samples and partial frames from the previous turn and resets voice activity detection. Each frame holds 960 samples at 16 kHz (60 ms). The S3 can shut down audio channels after more than 15 seconds of inactivity. It enables the required channel before capture or playback and keeps it active until the transfer finishes.

The S3 drops late wake word samples and AFE detection results after a restart. Push-to-talk takes priority when a button event and a wake word arrive together. Releasing the push-to-talk button before the audio channel opens cancels manual listening. During manual listening, releasing the button discards unsent audio before the stop command. The S3 can wake on a new or reused channel. If opening the channel fails, it returns to standby and resumes wake word detection. If the AFE or Custom wake word detector cannot start its encoder or encode a valid Opus frame, the S3 stops sending that clip and proceeds with the wake notification. The next wake uses fresh audio.

The S3 validates the MQTT `hello` response before applying the session ID, mono Opus settings and UDP parameters together. It starts listening once UDP is connected and the control link is still up. An invalid `hello` or a handshake timeout requires a new MQTT client on retry. WebSocket retries use a new connection. A control disconnect or receive timeout closes the audio channel. Queued `goodbye` messages apply only to the session that received them. [Channel tests](tests/test_channels.py) cover incomplete replies, disconnects, delayed callbacks and retries.

For WebSocket audio, the S3 checks the mono Opus settings before accepting the session. Omitted sample rate and frame duration default to 24 kHz and 60 ms. Version 1 carries raw Opus. Versions 2 and 3 require a complete audio header and an exact match between the declared and received payload lengths. Each connection reads the protocol version afresh. A missing or zero value selects version 1. The client rejects any other value outside 1–3 before connecting.

MQTT accepts TTS only while the audio session is active and checks `session_id` when present. The main task drops queued TTS events and audio packets if the channel closes or a new one opens. The S3 can receive a reply on the same channel after the talk button is released. If the user presses and holds the button again, a queued TTS reply cannot interrupt the new recording. MCP commands remain independent of audio.

The S3 ignores TTS events with a missing, non-string or unknown `state` and preserves the current playback and listening state. The main task processes TTS start, audio packets and stop in queue order, resetting the decoder before accepting the first packet of a new turn. In automatic mode, voice processing pauses at TTS start, even for a short reply. It resumes after the last PCM packet and all complete 512-sample spectrum windows have been processed. An explicit interruption discards queued audio and invalidates pending decode results. Exiting music mode or resetting the decoder discards any partial window.

If the Opus decoder or a required output resampler fails to initialize, the S3 drops that packet and retries on the next one. A failed conversion never sends PCM at the wrong rate to the playback queue.

Before sending microphone audio, the S3 checks the Opus encoder handle, the 60 ms frame size and the output buffer capacity. If setup fails, it drops the current frame and retries on a new frame after at least 500 ms. It never replays discarded audio.

34 WebAssembly checks cover the protocol parser, PCM windows, Snake boundaries and immediate restarts in both games. A silent window consumes only its own 512 samples. The next window can reach the FFT in the same packet, and a partial window carries over to the next packet. The score test compares all scores from 0 to 9,999 and both out-of-range neighbors against the digit font, pixel by pixel.

With placeholder credentials, Arduino ESP32 3.3.8, FastLED 3.9.15, Blinker 0.3.10230510 and ArduinoJson 7.4.3, the WROOM build uses 1,348,237 bytes of program storage and 60,588 bytes of static RAM. This build uses 4 MiB Flash and `min_spiffs` (1,966,080 bytes for the application). Check the board capacity and partition scheme before uploading.
