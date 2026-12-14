# Python scripts

These are standalone iterations and tools for logging data from the Hypermotard 821 ECU. The logger variants share some code, but differ in which PIDs they poll, how they sample them, and what they display or save.

## ECU loggers and dashboards

| File | What it does | How it differs |
| --- | --- | --- |
| `DucatiFastLoggerApp.py` | Basic live ECU logger. | Polls all configured PIDs on every cycle; no rotating schedule or adaptive-timing command. |
| `DucatiFastLoggerApp_rotating_ATAT2_noMAP.py` | Faster, rotating-PID logger. | Reads RPM, speed, and TPS each cycle, rotates through four slower PIDs, and enables `ATAT2`. Labels PID 3D neutrally rather than assuming it is MAP. |
| `DucatiFastLoggerApp_test_further_sensors_to_find_MAP.py` | Diagnostic extension of the rotating logger. | Also samples candidate pressure PIDs 38, 3F, 40, and 5B to investigate MAP/pressure readings. |
| `DucatiFastLoggerApp_test_AFR.py` | Expanded sensor logger. | Rotates through twistgrip, injector-related, fuel-trim, and O2 PIDs; samples oil temperature and PID 38 every 40 cycles; writes a second raw request/reply CSV. Uses `ATAT2`, but not `ATST14`. |
| `DucatiFastLoggerApp_test (1).py` | Same expanded logger as `DucatiFastLoggerApp_test_AFR.py`. | Its distinguishing change is `ATST14` initialization, shortening the adapter response timeout. |
| `Ducati_dashboard_logger.py` | Expanded logger with a graphical dashboard. | Adds a speed display and RPM gauge with a gear indicator (currently supplied as `N`) to the expanded logger; retains the main and raw CSV output. |
| `ducati_turn_by_turn_dashboard.py` | Integrated ride dashboard and navigation app. | Adds live GPS, destination search, route/turn guidance, nearby streets, and optional ride logging alongside the motorcycle dashboard. |
| `dashboard-fastlogger-defined-folder` | Dashboard/navigation app variant (the filename has no extension). | Adds a paired-Bluetooth-device picker and a CSV sink that selects Downloads, app storage, or the script folder depending on the platform. |
| `hypermotard_logger_all.py` | Full-range ECU scanner and logger. | First scans service 21 identifiers 0x01–0xFE, then logs every responding PID to a CSV in Android Downloads when available. |

## Diagnostic probes

| File | What it does | How it differs |
| --- | --- | --- |
| `DucatiProbeApp.py` | Read-only ECU probe. | Tests extra OBD-II/UDS requests, scans service 21 identifiers 0x01–0xFE, classifies replies, and captures discovered block-type PIDs across staged engine conditions. |
| `DucatiProbeApp (1).py` | Same probe and capture flow as `DucatiProbeApp.py`. | Adds `ATST14` initialization to use a shorter adapter response timeout. |

## Choosing a script

- For ordinary live logging, start with `DucatiFastLoggerApp.py`; for more sensor channels and raw ECU replies, use one of the `test_AFR` variants.
- Use the `ProbeApp` scripts to discover and capture ECU data, and `hypermotard_logger_all.py` for broad PID scanning and logging.
- Use a dashboard script for on-screen instrumentation; choose a turn-by-turn variant when navigation is needed.

Many logger variants create timestamped `hypermotard_fastlog_*.csv` files, so choose the script based on the data and display features you need rather than treating the filenames as interchangeable.
