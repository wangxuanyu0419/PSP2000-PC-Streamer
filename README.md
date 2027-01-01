# PSP2000 PC Streamer

Low-latency Wi-Fi desktop & game streaming from **Windows / macOS / Linux** to a **Sony PSP-2000 (or PSP-3000 / PSP Go)** at native **`480×272`** resolution, turning the PSP into a wireless handheld screen and controller.

## Key Features

- **Native `480×272` Visual Pipeline**:
  - Two-stage HiDPI/Retina downscaling (`Quartz` nominal-resolution fast grab on macOS, `DXGI Desktop Duplication` on Windows, `mss` fallback) paired with a contrast-preserving micro-unsharp filter tuned specifically for the PSP's `480×272` LCD subpixel readability.
  - **Stationary High-Clarity Refinement**: automatically snaps static/reading scenes (visual novels, RPG menus, desktop text) to `Q84–Q88` sharpness, then pauses duplicate frame transmissions to save 100% of Wi-Fi airtime.
- **Sustained `≥ 30 Hz` Over 802.11b Wi-Fi**:
  - **PSP Media Engine Hardware `sceJpeg` Decoding** (`sceJpegDecodeMJpegYCbCr` + `sceJpegCsc` on the PSP's dedicated AV coprocessor, with automatic fallback to `libturbojpeg`).
  - **3-Thread Concurrent PSP Pipeline**: independent `net` receive thread, dedicated `decode` thread with triple-buffered `512×272` textures, and non-stalling `60 Hz` `sceGu` presentation & pad-polling loop.
  - **16×16 MCU-Aligned Dirty-Rectangle Delta Updates (`VIDEO_RECT`)**: transmits only changed screen regions when `< 55%` of the frame updates, cutting Wi-Fi payload by 60–85% and pushing interactive refresh rates to `35–55+ Hz`.
  - **Congestion-Aware Byte-Budget Controller**: monitors 3-frame in-flight ACK depth to dynamically trim frame byte budgets during fast full-screen motion so refresh rate stays above `30 Hz`.
- **Unobstructed Fullscreen + `START` Overlay Menu**:
  - Pure edge-to-edge `480×272` fullscreen video with **no persistent HUD/parameter bar**.
  - Press **`START`** anytime during streaming to open a translucent **Stream Menu** displaying live telemetry (`Refresh Hz`, `KB/s & frame size`, `RTT ms`, `HW/SW Decode ms`, active input profile, and PSP battery %), toggle PC sound, send a `START` (`Esc`) key pulse to the PC, or disconnect cleanly.
- **Built-in Controller Profiles** (`pc_streamer/profiles.json`):
  - `ARPG (Genshin layout)`
  - `2D action (Hollow Knight layout)`
  - `RPG / Visual Novel (Z/X/Shift/Ctrl)`
  - `Desktop mouse`
  - `Xbox 360 controller` (Windows with ViGEmBus)

---

## Quick Start

### 1. Install on PSP-2000 / 3000 (Custom Firmware such as ARK-4)

Copy the prebuilt `dist/PSP/GAME/PSPStream` directory to `ms0:/PSP/GAME/PSPStream` on your PSP memory stick.

On macOS, connect the PSP in **Settings > USB Connection** mode and run:

```bash
chmod +x scripts/deploy_psp_mac.sh
./scripts/deploy_psp_mac.sh --eject
```

*(Uses `dot_clean` automatically so macOS never leaves `._*` "Corrupted Data" icons on the memory stick.)*

### 2. Zero-Config Auto-Connect & Stream

1. **On your PC / Mac**:
   - **macOS / Linux**:
     ```bash
     ./launch-streamer.sh
     ```
     *(Optional background login daemon on macOS so you never have to start it manually: `./scripts/macos_autostart.sh install`)*
   - **Windows**:
     Double-click **`Launch-PSPStreamer.bat`**.
2. **On the PSP**: Open **Game > Memory Stick > PSP2000 PC Streamer** → select **Wait for the PC** (tip: toggle **Auto-start on launch: On** in the PSP menu once so future launches auto-join your saved Wi-Fi and enter waiting mode with zero clicks!).
3. **Automatic Connection**: The host starts in **Auto Discover** mode by default—listening for the PSP's UDP `PSPS_HELLO` broadcast beacon and scanning your local Wi-Fi `/24` subnet. It automatically discovers the PSP (even if DHCP assigns a new IP) and begins streaming within 1–2 seconds without typing any IP address. Web controls and live telemetry remain available at **`http://127.0.0.1:12581`**.

> **macOS Permissions**: On first run, grant your terminal app **Screen Recording** (to capture desktop windows) and **Accessibility** (to inject PSP button/mouse input) under *System Settings → Privacy & Security*, then restart the terminal. System audio streaming is enabled by default on Windows (WASAPI loopback) and optional on macOS via `brew install blackhole-2ch`.

---

## Controls While Streaming

| PSP Input | Action |
|---|---|
| **`START`** | Open / close the **Stream Menu** (shows live `Hz`, `KB/s`, `RTT ms`, `HW/SW decode ms`, sound toggle, send `START` to PC, disconnect) |
| **`L + R + SELECT`** | Quick-toggle PC sound on/off without opening the menu |
| **`HOME`** | Cleanly exit to PSP XMB |

---

## Project Layout

```text
├── pc_streamer/            # Python host (capture, 480x272 enhancer, delta JPEG coder, input mapper, localhost web UI)
│   └── tests/              # Offline pytest suite (protocol, rate control, delta rects, macOS/Windows backends)
├── psp_client/             # Native PSP C client (sceGu, sceJpeg HW + TurboJPEG SW, triple-buffered pipelined decode)
├── scripts/                # Portable venv bootstrap & safe macOS FAT32 memory-stick deployment
├── dist/PSP/GAME/PSPStream # Ready-to-copy PSP EBOOT.PBP and default stream.cfg
├── launch-streamer.sh      # macOS / Linux launcher
└── Launch-PSPStreamer.bat  # Windows launcher
```

---

## Building from Source & Running Tests

### Host Unit Tests

```bash
python -m pip install -r pc_streamer/requirements.txt
python -m pytest pc_streamer/tests/test_streamer.py -v
```

### Rebuilding `EBOOT.PBP` for PSP

Install the [PSPDEV SDK (`v20261203`+)](https://github.com/pspdev/pspdev/releases) (or Docker) and run:

```bash
chmod +x psp_client/build.sh
./psp_client/build.sh
```

The freshly compiled binary is written to `dist/PSP/GAME/PSPStream/EBOOT.PBP`.

---

## License

Released under the [MIT License](LICENSE). Embedded ASCII font atlas pre-rendered from Noto Sans SC (SIL Open Font License 1.1).
