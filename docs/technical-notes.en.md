# Mid technical notes

[简体中文](technical-notes.zh-CN.md) · **English** · [日本語](technical-notes.ja.md) · [Project overview](../README.md)

[Source and versions](#source-map) · [Voice tools](#speech) · [Audio algorithms](#audio) · [Display and games](#display-games) · [Vision](#vision) · [Communication](#communication) · [Implementation scope](#implementation-status)

These notes primarily follow current repository source. Course demonstrations, desktop copies, and slides establish historical context; features from different versions are not combined into an assumed validated system.

<a id="source-map"></a>

## Modules, files, and versions

| Module | Main files | Confirmed responsibility |
| :--- | :--- | :--- |
| S3 startup/transport | [main.cc](../esp32-s3r16n8-idf/main/main.cc), [application.cc](../esp32-s3r16n8-idf/main/application.cc) | UART1 initialization, XiaoZhi sessions/state machine, network audio, MCP dispatch. |
| Voice tool | [mcp_server.cc](../esp32-s3r16n8-idf/main/mcp_server.cc) | Registers `self.device.set_light_mode`, schedules mode numbers, toggles music analysis. |
| Audio processing | [audio_service.cc](../esp32-s3r16n8-idf/main/audio/audio_service.cc), [audio_service.h](../esp32-s3r16n8-idf/main/audio/audio_service.h) | Input/output/Opus tasks and queues; FFT and serial transmission from playback PCM. |
| WROOM entry | [Main sketch](../esp32-wroom-32-arduino/esp32-wroom-32-arduino.ino) | Wi-Fi/Blinker startup, three serial inputs, mode initialization, display updates. |
| Display | [MatrixLayout.h](../esp32-wroom-32-arduino/MatrixLayout.h), [DisplayManager.h](../esp32-wroom-32-arduino/DisplayManager.h) | Shared serpentine mapping, pixels, glyphs, faces, display presets 1–14. |
| Spectrum renderer | [SpectrumManager.h](../esp32-wroom-32-arduino/SpectrumManager.h) | Seventeen-integer parsing, column decay, bottom-up drawing, beat-color overlay. |
| Games/phone | [GameEngine.h](../esp32-wroom-32-arduino/GameEngine.h), [BlinkerManager.h](../esp32-wroom-32-arduino/BlinkerManager.h) | Snake, Tetris, scores up to 9999, six button callbacks. |
| Vision | [run_gesture2.py](../jetson-nano-py36/run_gesture2.py), [face_system_cn.py](../jetson-nano-py36/face_system_cn.py) | Separate gesture and face-enrollment programs emitting UART mode numbers. |

The maintained firmware uses the single 16×16 mapping and includes fixes for the protocol, silence decay and game boundaries. Course photographs and the local `LightSystem3` copy document the earlier four-tile hardware. Build results below apply to the current firmware.

Reproduce each vision program from the current repository. Compare older py36 and LightSystem1/3 copies by version rather than using them to overwrite maintained files. The S3 tree includes upstream XiaoZhi boards/examples whose presence does not establish prototype support. Nested upstream READMEs do not replace this project’s deployment conditions.

<a id="speech"></a>

## Online speech, MCP, and state

`app_main → Application::Initialize/Run` starts the application. Input tasks feed microphone data to wake/audio processing and Opus encoding; network services return audio and MCP messages. Playback consumes decoded PCM. A complete offline-reproducible server for recognition, dialogue, synthesis, and music is not distributed here.

`self.device.set_light_mode` declares an integer range of 0–22 and rejects 17 and 18. The S3 accepts `19.0` as 19 but rejects `19.7` before scheduling a UART command. It maps both 15 and 16 to WROOM mode 15. The scheduled task calls `SetMusicMode` and sends the mode number followed by a newline. Entering or leaving music mode increments `spectrum_epoch_` to invalidate the previous spectrum window. The music branch returns instructions requesting server-side `%search_music`/`%play_music`; it is not a local music downloader and does not guarantee arbitrary song availability. Other modes disable S3 music analysis.

WROOM mode 16 displays a yellow smile, but no automatic `16` transmission was found in the S3 wake path, so automatic matrix wake feedback is not established. The S3 tool maps arguments 15/16 to 15 and rejects 17/18; the receiver permits only 0–16 and 19–22. Commented A2DP/`play_online_music` code is not a working Bluetooth-speaker feature.

The S3 passes a 200 ms timeout directly to the ESP-IDF I²S read function. The capture task records the session ID before reading the microphone. The audio front end (AFE) checks it under the input buffer lock, so a quick release and press cannot carry samples from a pending read into the next turn. When listening resumes, the AFE discards any partial frame from the previous turn and resets voice activity detection. Each frame holds 960 samples at 16 kHz (60 ms). Stopping the processor invalidates the current session. The worker clears its partial frame on the next turn. It checks the session after fetching audio and again after waiting for encoder queue space. A full audio service shutdown also clears pending outbound audio and timestamps.

The audio service checks for idle channels once a second with a 15-second threshold. It uses one mutex for channel activation, tracking transfers and updating activity timestamps. It releases the mutex while waiting for I²S data. The timer skips a check if the mutex is busy or a write is in progress and keeps RX enabled during reads. Duplex mode also retains the TX clock while RX is active. [Host tests](../tests/test_tts.py) trigger an idle check just before the first write and cover reactivation, continuous playback and shutdown after a failed read.

Wake word detection uses a separate session ID. The S3 checks it before accepting microphone data and again when an asynchronous AFE result returns. A stop or restart invalidates pending detections. The main loop consumes each detection once. A wake event cannot switch a push-to-talk session to automatic listening.

On release, the S3 stops voice processing, clears queued packets and timestamps, and rejects late Opus output from that turn. Setup recordings use a separate counter. The input task snapshots it before reading the microphone and checks it again after waiting for encoder space. The encoder checks it before adding a packet to the clip. On release or at the duration limit, only packets already in that clip go to playback. At the limit of 166 packets (60 ms each), the main loop checks on each timer tick that the playback queues have drained and decoding and output have finished. It then exits the test and starts activation if Wi-Fi is still connected.

MQTT can deliver the MCP tool request `self.upgrade_firmware` even with the audio channel closed. After a failed manual update, `UpgradeFirmware` returns to `Idle` once the audio service restarts, without waiting for a channel-close event. A queued close from an earlier request cannot cancel a newer connection. During startup, activation completes before the normal transition to `Idle`. The [host tests](../tests/test_tts.py) simulate update failure with the channel open and closed, then exercise chat toggle, push-to-talk and the audio restart failure path.

The main task handles TTS start, network audio and stop in queue order, with up to 40 audio packets awaiting dispatch. Outside real-time mode, the start callback pauses voice processing immediately. Even if the start and stop callbacks run in the same batch, automatic mode still waits for playback and calls `SendStartListening` once. Each turn resets the decoder and output resampler. A generation check prevents late decode results from the previous turn from entering the playback queue. The output task sets `playing_` as it removes a packet and clears it after PCM output and spectrum processing. On normal completion, automatic listening waits for both queues and any active decoding or playback to finish. On interruption, `AbortSpeaking` resets the decoder and clears both queues. A PCM write already in progress can finish.

On `tts stop`, non-manual sessions return to Listening; closing the audio channel returns to Idle. This client state flow is not permanent offline continuous recognition. Speech SDK, Opus, and MCP foundations are upstream work; project extensions mainly connect mode tools and playback analysis.

<a id="audio"></a>

## FFT of playback audio and visualization

### Source and windows

FFT runs in `AudioOutputTask` after `codec_->OutputData(task->pcm)`, using the same PCM. `OpusCodecTask` decodes and, if needed, resamples to the codec output rate. The local, untracked `sdkconfig` selects `BREAD_COMPACT_WIFI`, whose configuration uses 16 kHz input and 24 kHz output. Other board choices require rechecking the output rate.

Analysis requires music mode and available PCM. N=512; ESP-DSP generates a Hann window and performs a complex radix-2 FFT with zero imaginary input, followed by bit reversal and magnitudes. For int16 PCM s[n]:

```math
u[n]=s[n]/32768,\quad w[n]=\tfrac12\left(1-\cos\frac{2\pi n}{N-1}\right),\quad
X[k]=\sum_{n=0}^{N-1}u[n]w[n]e^{-j2\pi kn/N}
```

RMS is computed on **unwindowed** u[n]. Below 0.005 RMS, the sender emits a zero frame, resets the peak and beat history, and removes only the current 512 samples. It continues through any remaining full windows and keeps a partial tail. Windows are contiguous and non-overlapping. Two packets of 1,440 samples yield five complete windows and 320 samples for the next packet. A change of music mode or decoder reset invalidates the previous tail and beat history. At 24 kHz, the theoretical window duration is 21.33 ms and bin spacing is 46.875 Hz; neither is measured compute latency or a guaranteed packet rate.

The S3 initializes the FFT on the first non-silent window. If initialization fails, it retries on the next non-silent window. A failure during initialization, the transform or bit reversal suppresses the frame for that window and leaves the peak and beat history intact. Playback continues. [The host test](../tests/test_tts.py) injects all three failures and checks that the next valid window in the same packet still produces a frame.

### Bands, amplitude, and beat rule

Edges are `[1,2,3,4,5,7,9,12,16,22,30,41,56,76,103,140,200]`. Each half-open interval produces the **mean magnitude**. DC and bins 200–255 are omitted. This is not a standard Mel/Bark filter bank or compression of all 256 bins. At 24 kHz, used bin centers span approximately 46.875–9328.125 Hz.

For band mean a_i and shared peak tracker P, initialized to 0.01:

```math
P_t=\max(0.98P_{t-1},\max_i a_i,0.01),\qquad
v_i=\left\lfloor15\frac{\ln(1+10a_i/P_t)}{\ln11}\right\rfloor
```

Integer values at indices 13–15 are then halved and clamped to 0–15. The multiplier for indices >=10 is 1.0, not extra gain. Low-frequency quantity L is the **sum of magnitudes**, not squared energy, at bins 1–4: approximately 46.875–187.5 Hz at 24 kHz.

```math
\mathrm{beat}_t=[L_t>1.3E_{t-1}]\land[L_t>0.15]\land[\mathrm{RMS}>0.015],\qquad
E_t=0.6L_t+0.4E_{t-1}
```

This is a heuristic low-frequency transient flag, not an evaluated beat/BPM/drum classifier. The previous 1.45 ratio, RMS>0.08, and 0–120 Hz descriptions do not match the source.

### WROOM columns

A valid frame requires beat plus sixteen bands after `f,`: seventeen integers. When any band is nonzero and column 0 is <=1, it becomes `min(15, column 1 + 1)`; beat=1 forces column 0 to 15. All-zero silence frames do not trigger this first-column compensation. These visual adjustments are not calibrated acoustic measurements.

Rising values follow input immediately. Each render call applies fixed-step plus proportional decay to falling values; valid packets trigger rendering, and `tick()` continues it every 30 ms after 500 ms without input:

```math
h_i'=\begin{cases}b_i,&b_i\ge h_i\\h_i-(0.4+0.05h_i),&b_i\lt h_i\end{cases}
```

If h_i'<b_i+0.2 and b_i<=2, the falling branch sets the result to b_i, then clamps it to zero or above. There is no velocity state or time step: this is empirical decay smoothing. Only `current_height>0` draws `y=0..current_height` at physical row `15-y`; zero height does not force a bottom pixel, while previous pixels fade progressively. Beats add the cyan component `CRGB(0,25,25)`, not white.

<a id="display-games"></a>

## Coordinates, modes, and games

### Single-panel serpentine mapping

`MatrixLayout::PixelIndex` returns -1 outside the panel and is shared by ordinary drawing and spectra. The front-view origin is top-left, with even rows left-to-right and odd rows reversed:

```math
i(x,y)=16y+\begin{cases}x,&y\bmod2=0\\15-x,&y\bmod2=1\end{cases},\qquad 0\le x,y<16
```

Examples: (0,0)→0, (15,0)→15, (0,1)→31, (15,1)→16. This does not match the four-tile wiring in course photographs or validate that historical wiring. The implementation uses no lookup table, but no nanosecond benchmark exists.

### Actual modes

| ID | Action | Entry and scope |
| :--- | :--- | :--- |
| 0 | Clear/standby | A complete valid serial/tool command exits music immediately; the old UART guard no longer rejects it. |
| 1/2/3 | Red/blue/green | Serial/tool; faces send only 1/2. |
| 4/5/6/7 | Rainbow/breathing/meteor/stars | Gestures target 5/6/7; effects use FastLED helpers. |
| 8/9/10 | Color wash/random rain/radial ripple | 8 uses uniform HSV, 9 random pixels; only 10 computes radial distance. |
| 11/12/13/14 | Smile/sad/neutral/alternating face | Circular outline and fixed eye/mouth pixels; 14 alternates smile/sad with hue. |
| 15 | Spectrum | Valid packets drive rendering; stale input decays on a timer. Sending 15 alone creates no audio. |
| 16 | Yellow smile | Defined on WROOM; tool argument 16 becomes 15 on S3. |
| 19/20 | Snake/score | E or tool 19; self-collision enters 20. |
| 21/22 | Tetris/score | F or tool 21; spawn collision enters 22. |
| 17/18 and others | Unsupported/rejected | The receiver whitelist permits only 0–16 and 19–22; these are not implemented display modes. |

### Game mechanics and limits

Snake now selects food from bounded unoccupied cells, preserves the old tail when growing, and ends at full capacity. A direction request is applied once per tick and cannot reverse the last committed direction. The 450 ms initial/80 ms minimum intervals and Tetris rules remain; these fixes are not performance measurements.

Tetris stores a 16×16 array and uses x=3..12 as a ten-column playfield with side walls. Seven shapes have four stored rotations. Collision checks horizontal bounds, floor, and settled cells. Initial drop interval is 800 ms; each cleared row adds one point and subtracts 30 ms, down to 100 ms. A cleared row is rechecked after shifting. W rotates, S moves down one cell, and A/D move sideways. Wall kicks, hard drop, and rotation interpolation are absent.

`drawGameScore` keeps two digits below 100, then uses three or four digits up to 9999. Higher scores display as 9999 without changing the game counter. `initializeSelectedMode` starts a game on entry or when that game has just ended, even if the score frame has not run yet. A repeated start during play preserves the current game.

<a id="vision"></a>

## Jetson vision events

![Face and victory-gesture scenes in the course demonstration](images/demo_edge_vision.png)

These are interaction scenes, without recognition-window or timing evidence; they do not establish accuracy, algorithm output, or 30 FPS throughput.

- [run_gesture.py](../jetson-nano-py36/run_gesture.py): MediaPipe Hands for one hand; compares thumb x and other fingertips/joints in y, emitting finger counts 0–5.
- `run_gesture2.py`: adds a 0.02 y threshold for four fingers; victory takes priority as 6, fist as 7, open hand as 5, and other poses still emit counts 1–4. Rules depend on orientation/mirroring; no rotation-invariant classifier or project-trained gesture network exists. Successful writes suppress duplicates until the gesture changes or the hand disappears. There is no temporal voting.
- `face_system_cn.py`: Haar detection, grayscale 100×100 crops, OpenCV LBPH training/prediction; full local retraining at startup and T. S saves a uniquely named crop only when one face is detected. Q or five consecutive failed reads after warm-up release the camera and serial port. `conf<80` is a distance threshold, not 80% probability. `ylk→1` means red and `zzc→2` means blue.
- [face_system.py](../jetson-nano-py36/face_system.py): headless by default, threshold 95, an additional 0.05 s loop sleep, and no enrollment keys. It is not an equivalent substitute for the preceding script.
- [face_pyserial.py](../jetson-nano-py36/face_pyserial.py): earlier enrollment version without later uniform crop sizing; the `pickle` import and `DATA_FILE` do not implement model persistence.

The three face scripts train only on readable samples and skip prediction with an empty dataset. Each frame requests at most one mode. Unmapped faces add no command, and conflicting requests leave the current mode unchanged. All five scripts share [vision_io.py](../jetson-nano-py36/vision_io.py). A short or failed local write can be retried on the next two frames if the same input persists. A NUL followed by LF discards any partial command before the next write. A complete write does not confirm execution by the WROOM. Run `python3 tests/test_vision_io.py` from the repository root with OpenCV contrib and NumPy.

There is no `recognizer.update` or saved model, so this is not online incremental learning. Only `faces/ylk/.gitkeep` and `faces/zzc/.gitkeep` are tracked, without face images or trained weights. Main scripts share a camera and `/dev/ttyTHS1` and should run separately; no process resource arbitration is implemented. MediaPipe performs inference, with no code evidence of CUDA acceleration.

<a id="communication"></a>

## Communication and mode arbitration

S3 UART1/WROOM Serial1 and Jetson Serial2 use 115200 8N1. Modes are decimal plus CR/LF; spectra are `f,beat,b0,...,b15` plus CR/LF. Beat is 0/1 and bands are 0–15. State changes only after complete validation. The protocol has no checksum, sequence number, ACK or ACK-based retransmission.

Ordinary display submissions retain the >30 ms gate. Spectrum rendering follows valid input and continues decaying after input stops. These are scheduling settings, not measured FPS or hard-real-time guarantees.

| Path | Actual behavior | Limitation |
| :--- | :--- | :--- |
| S3 | Bounded frames, field/range and mode validation; explicit mode commands can exit music. | No hardware ACK or delivery-rate evidence. |
| Jetson/USB | CR/LF is required; a 50 ms timeout no longer promotes partial input to a command. | Update older senders that omit newlines. |
| Blinker | W/S/A/D control active games; E/F enter games. | E/F always reject in mode 15; no color picker, full effects menu, or music-exit button. |

A fixed 96-byte frame buffer replaces `String.reserve`; oversized frames are discarded. Temporary `String(line)`, audio vectors and third-party libraries may still allocate; zero-allocation operation is not claimed.

With one-digit beat and bands 0–15, valid spectrum text occupies roughly 36–52 bytes. At 8N1/115200 its wire serialization is about 3.13–4.51 ms, excluding processing/queues; this is not measured end-to-end delay. FastLED's 5 V/1200 mA setting is an estimated software power budget, not measured current, a hardware current regulator, or supply rating.

<a id="implementation-status"></a>

## Validation scope, known issues, and further work

Verification includes 34 WebAssembly checks and tests of AFE turn boundaries, I²S idle shutdown, TTS sequencing and wake clip recovery. Both WROOM and S3 firmware builds passed. The S3 build used ESP-IDF v5.5.4, the `bread-compact-wifi` board profile, a local `sdkconfig` and locally installed dependencies.

| Area | Current implementation or limit | Validation boundary |
| :--- | :--- | :--- |
| Silence/bands | 17 values; beat 0/1, bands 0–15; malformed input rejected. | Offline protocol tests pass. |
| Music exit/stale input | Explicit valid modes exit music; decay continues after 500 ms without input. | No board-to-board test. |
| Pins | S3 TX17→WROOM RX16; reverse UART disabled. | Disconnect the old reverse wire; GPIO18 belongs to the lamp controller. |
| Panel revision | Current single-panel mapping differs from historical tiled photographs. | No physical panel validation. |
| S3 environment | ESP-IDF >=5.5.2 is required. `sdkconfig`, `dependencies.lock` and `managed_components` are untracked. | The local build produced `xiaozhi.bin`. A fresh clone requires dependencies, configuration and assets. |
| Games | Food placement, growth, turning and immediate restarts | Tests cover the score digits and both restart paths. |
| Vision | Scripts still share camera/serial; face samples/models are not distributed. | No unified arbitration or new recognition results. |

Previous precise latency, 100% delivery, 0% accidental switching, endurance testing, electrical isolation, a rated 3 A supply and nanosecond mapping lack reproducible records and are not claimed. Next, verify the board configuration and record the panel revision, UART wiring, test inputs, timing and recognition trials. Library capabilities are not project benchmarks.

Course slides list Liu, Zhang, and Yang with broad roles; Bluetooth, enclosure, and module descriptions do not fully match the current implementation. This document covers team work, with individual module authorship still requiring confirmation. Third-party framework capabilities are not individual original research.

The firmware sends a beat flag and sixteen bands in silence frames and validates spectrum field count/ranges before updating. After 500 ms without a valid frame, decay continues every 30 ms; zero input no longer forces a lit bottom row. Serial reception uses a fixed 96-byte buffer, discards oversized frames and frames containing NUL through the next delimiter, permits modes 0–16 and 19–22, and requires CR/LF from every sender. Explicit valid mode commands, including 0, can exit music immediately instead of being discarded by the old guard.

34 WebAssembly checks cover the protocol parser, PCM windows, Snake boundaries and immediate restarts in both games. A silent window consumes only its own 512 samples. The next window can reach the FFT in the same packet, and a partial window carries over to the next packet. The score test compares all scores from 0 to 9,999 and both out-of-range neighbors against the digit font, pixel by pixel. [test_logic.py](../tests/test_logic.py) · [test_tts.py](../tests/test_tts.py)

With placeholder credentials, Arduino ESP32 3.3.8, FastLED 3.9.15, Blinker 0.3.10230510 and ArduinoJson 7.4.3, the WROOM build uses 1,348,237 bytes of program storage and 60,588 bytes of static RAM. This build uses 4 MiB Flash and `min_spiffs` (1,966,080 bytes for the application). Check the board capacity and partition scheme before uploading.
