# Hypermotard 821 ECU/BBS Logger & Dashboard

A lightweight telemetry logger, turn-by-turn dashboard, and analysis suite for the **Ducati Hypermotard 821** (should be identical for the Hypermotard 939).

## Highlights

- **Android App (APK)** — Download the latest signed APK directly from **GitHub Releases**. Includes a Panigale-inspired dashboard, track-up navigation, high-speed AFR logging, log sharing (Email / OneDrive), and built-in GPS track & 3D AFR viewers.
- **Web Visualizer** — Open [**matfroh.github.io/hypermotard_821_logger**](https://matfroh.github.io/hypermotard_821_logger/) to analyze your CSV logs locally in the browser (nothing is uploaded).
- **PID Discovery & Tuning Guide** — See [`Ducati_Hypermotard_821_OBD2_KWP2000_Tuning_Guide.md`](./Ducati_Hypermotard_821_OBD2_KWP2000_Tuning_Guide.md) for documented Marelli 7SM / ECU (`7E0`) PIDs and findings.

## Repository Structure

| Path | Description |
| --- | --- |
| **Releases (APK)** | Ready-to-install Android dashboard & logger APK (built with Buildozer via GitHub Actions). |
| `app/` | Source code for the Android app (`main.py`, `buildozer.spec`). |
| `Ducati_Hypermotard_821_OBD2_KWP2000_Tuning_Guide.md` | Current findings from OBD2 / KWP2000 PID discovery and tuning notes. |
| `python_scripts/` | Standalone Python scripts (including Pydroid 3 versions) for logging and dashboard use. |
| `ipynb_visuals/` | Jupyter notebooks for offline telemetry, virtual dyno, GPS track, and AFR analysis. |

---

## Android App (Recommended — APK from Releases)

### Prerequisites
- Android device (Android 10+ recommended for public `Downloads/` saving & sharing)
- Reliable Bluetooth ELM327 adapter (recommended: **Lonelec**)
- Location enabled on the phone

> On iOS, a BLE-compatible ELM327 adapter is required.

### What the App Does
- **Dashboard & Navigation**: RPM tachometer with gear indicator and shift flash, speed, oil & air temperature, and track-up street map with destination search and turn-by-turn guidance.
- **Streamlined AFR Logging**: Writes a single compact CSV (no raw log file) containing only the channels needed for GPS track, virtual dyno, and closed-loop AFR analysis.
- **Settings Menu (bottom-left gear icon)**:
  - **Log Files & Share** — Browse saved CSV logs and share them via Android's share sheet (Email, OneDrive, Drive, etc.).
  - **Bluetooth Adapter** — Switch between paired OBD adapters or *No adapter* mode.
  - **GPS Track Viewer** — Plot routes colored by RPM, speed, or TPS with gear change badges (map tiles optional for fast loading).
  - **3D AFR Viewer** — Interactive 3D RPM × TPS × Base AFR surface, 2D heatmap, and driving coverage view for Cylinder 1 & 2.

### Ducati Turn-by-Turn Dashboard

<img width="2560" height="1440" alt="image" src="https://github.com/user-attachments/assets/05dd3617-3367-4bfd-994b-a4691c2af964" />

![til](./assets/Code_Generated_Image.gif)

### First Launch Checklist
1. Pair your ELM327 adapter in Android's Bluetooth settings before opening the app.
2. Install the APK from **Releases** and allow **Location** (precise) and **Nearby devices (Bluetooth)** permissions when prompted.
3. The left panel starts in **Free Drive** and waits for a GPS fix (first fix can take 1–2 minutes outdoors).
4. An internet connection is needed for map streets, destination search, and routing. Type a destination in the search bar to navigate, and tap **✕** to return to Free Drive.

### Troubleshooting
- **"Location permission not granted"**: enable precise Location in Android → Settings → Apps → Permissions.
- **"Turn on Location in Android settings"**: switch the phone's Location toggle on.
- **No OBD data**: confirm the adapter is paired, selected in the app menu, and powered (ignition on).

### Planned features
- imperial/metric switch button
- speed limits from OpenStreetMap
- virtual fuel gauge and estimate range (requires further PID validation)
- generic BLE Tire pressure management system (TPMS)
- cool app icon
- always on screen and moving content by a few pixels to avoid screen burn
  

---

## Web Interface & Logged Data

Output filename (saved in Android `Downloads/`):

```text
hypermotard_fastlog_YYYYMMDD_HHMMSS.csv
```

Logged columns (12 columns):

```text
Timestamp_ms, RPM, Speed_kmh, TPS_pct, Gear, GPS_Lat, GPS_Lon, Twistgrip_pct, OilTemp_C, SlowPID, STFT1_pct, STFT2_pct
```

Visualize your log file directly in your browser [**here!**](https://matfroh.github.io/hypermotard_821_logger/)

<img width="1325" height="700" alt="image" src="https://github.com/user-attachments/assets/aff31e4f-142e-4ede-9ba4-f52dbbc4f7f5" />

### Sample AFR Visualized

<img width="1289" height="470" alt="download" src="https://github.com/user-attachments/assets/fc2b9c26-b48e-4557-925b-59e0da3d6f32" />
<img width="1548" height="587" alt="image" src="https://github.com/user-attachments/assets/d5eda755-492b-4a61-9c06-50f2fd0c1d04" />
<img width="1427" height="647" alt="image" src="https://github.com/user-attachments/assets/6ac4aafd-7b3f-4933-9920-78ad2583ba6f" />

### Track Visualization (Gear & RPM)

Data collected with the dashboard enables track visualization combining RPM, gear position, speed, and GPS path — useful for street diagnostics and race track analysis.

<img width="1045" height="694" alt="image" src="https://github.com/user-attachments/assets/092d7996-b0eb-49c8-b743-c1222c54efcb" />

---

## PID Discovery & Tuning Notes

Detailed findings on the Ducati Hypermotard 821 Marelli 7SM / OBD2 / KWP2000 protocol, verified Engine ECU (`7E0`) PIDs, scaling formulas, and closed-loop fuel-trim discovery are documented in:

- [`Ducati_Hypermotard_821_OBD2_KWP2000_Tuning_Guide.md`](./Ducati_Hypermotard_821_OBD2_KWP2000_Tuning_Guide.md)

---

## Standalone Python Scripts (`python_scripts/`) — Pydroid 3 Setup

If you prefer running the scripts directly instead of using the compiled APK:

### Prerequisites
- Android device with **Pydroid 3** (Play Store)
- **Pydroid repository plugin**
- **Pydroid permission plugin**
- Reliable Bluetooth ELM327 adapter (recommended: **Lonelec**)
- Location enabled

### Quick Setup
1. **Install Pydroid 3** and open it once so it finishes first-time setup.
2. **Install Python packages** via Menu (`☰`) → **Pip** (one at a time):

   | Package | Purpose |
   | --- | --- |
   | `kivy` | Dashboard UI |
   | `pyjnius` | Bluetooth and GPS access on Android |
   | `requests` | Maps, routing, and destination search (also installs `urllib3`) |

   *If `kivy` or `pyjnius` fail to install, use Menu → Pip → **Quick install** for prebuilt Android packages.*
3. **Phone permissions**:
   - Turn on Location.
   - Settings → Apps → Pydroid 3 → Permissions → **Location → Allow (precise)**.
   - On Android 12+, also allow **Nearby devices (Bluetooth)**.
   - Pair your OBD adapter in Android Bluetooth settings.
4. **Run**: open the desired script from `python_scripts/` (e.g. `ducati_turn_by_turn_dashboard.py`) in Pydroid 3 and press the yellow **▶** button.

---

## Jupyter Notebooks (`ipynb_visuals/`)

The `ipynb_visuals/` folder contains notebooks for deeper offline visualization and exploration of logged CSV files (RPM/speed timelines, virtual road dyno, GPS route overlays, and 2D/3D AFR maps).
