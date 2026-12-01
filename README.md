# Hypermotard 821 ECU/BBS Logger

This small project logs ECU and BBS data from a Ducati Hypermotard 821 (which should be identical for a Hypermotard 939).

## Prerequisites

- Android device
- Reliable Bluetooth ELM327 adapter
  - Recommended: Lonelec
- Pydroid 3
- Pydroid repository plugin
- Pydroid permission plugin
- Location enabled

> To use this project on iOS, a BLE-compatible ELM327 adapter is required.

## Project Goal

The end goal is to log motorcycle data on an Android device for later analysis and potential virtual dyno visualization.

The streamlined, high-speed `DucatiFastLoggerApp` script for Pydroid 3 polls only the seven verified Engine ECU (`7E0`) channels required for both virtual road dyno and AFR/closed-loop fuel-trim analysis.

## Logged Data

Output filename:

```text
hypermotard_fastlog_YYYYMMDD_HHMMSS.csv
```
## sample AFR visualized

<img width="1289" height="470" alt="download" src="https://github.com/user-attachments/assets/fc2b9c26-b48e-4557-925b-59e0da3d6f32" />
<img width="1548" height="587" alt="image" src="https://github.com/user-attachments/assets/d5eda755-492b-4a61-9c06-50f2fd0c1d04" />
<img width="1427" height="647" alt="image" src="https://github.com/user-attachments/assets/6ac4aafd-7b3f-4933-9920-78ad2583ba6f" />


