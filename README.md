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
Go and visualize your log file [here!](https://matfroh.github.io/hypermotard_821_logger/)
<img width="1325" height="700" alt="image" src="https://github.com/user-attachments/assets/aff31e4f-142e-4ede-9ba4-f52dbbc4f7f5" />


## sample AFR visualized

<img width="1289" height="470" alt="download" src="https://github.com/user-attachments/assets/fc2b9c26-b48e-4557-925b-59e0da3d6f32" />
<img width="1548" height="587" alt="image" src="https://github.com/user-attachments/assets/d5eda755-492b-4a61-9c06-50f2fd0c1d04" />
<img width="1427" height="647" alt="image" src="https://github.com/user-attachments/assets/6ac4aafd-7b3f-4933-9920-78ad2583ba6f" />

## ducati turn by turn dashboard

<img width="2560" height="1440" alt="image" src="https://github.com/user-attachments/assets/05dd3617-3367-4bfd-994b-a4691c2af964" />

![til](./assets/Code_Generated_Image.gif)

Android app APK now available in the release! 

Quick setup (Pydroid 3 on Android)

1. Install the app
Install Pydroid 3 from the Play Store. Open it once so it finishes its first-time setup.

2. Install the Python packages
Open the menu (☰) → Pip → install these one at a time and wait for each to finish:

Package	Why
kivy	The dashboard UI
pyjnius	Bluetooth and GPS access on Android
requests	Maps, routing and destination search (also installs urllib3)

If kivy or pyjnius fail to install, open the Pydroid menu → Pip → Quick install and pick them from the list. Those are prebuilt for Android.

3. Phone settings

Turn on Location in Android.
Go to Settings → Apps → Pydroid 3 → Permissions → Location → Allow (precise).
On Android 12 or newer, also allow Nearby devices (Bluetooth).
Pair your OBD adapter in Android's Bluetooth settings before starting the app.

4. Run
Open ducati_turn_by_turn_dashboard.py in Pydroid 3 and press the yellow ▶ button.

5. First launch checklist

The bottom of the left panel should read Free Drive. It first says "Waiting for GPS" or "Searching for satellites…". A first fix can take 1–2 minutes, ideally outdoors.
You need an internet connection for the map streets, destination search and routing.
Type a destination in the search bar to start navigation, and tap ✕ to go back to Free Drive.

If something doesn't work

"Location permission not granted": redo step 3.
"Turn on Location in Android settings": switch the phone's Location toggle on.
No OBD data: check that the adapter is paired and powered (ignition on).

6. Turn by turn logging with gear and RPM visualization

Data collected with the dashboard can enable track visualisation combining RPM, gear position and more. Race track analysis could be envision which such data.
<img width="1045" height="694" alt="image" src="https://github.com/user-attachments/assets/092d7996-b0eb-49c8-b743-c1222c54efcb" />



