# Ducati Hypermotard 821 (2013–2015) — OBD2 / KWP2000 Telemetry, AFR & Virtual Dyno Guide

Technical reference for logging live engine telemetry from a **2013–2015 Ducati Hypermotard 821 (Magneti Marelli 7SM ECU)** using a Bluetooth **ELM327 v1.5** adapter on Android, macOS, or Windows.

**Revision 25.12.2026 (update 7).** Integrates the stationary probe capture (`hypermotard_probe_capture_20261225_104648.csv`, 4,514 rows across `FLAGS` and `PRESSURE`): confirms kill-switch linkage on `ECU_88`/`8B`, documents `ECU_89` and `ECU_81` clutch/gear transitions, records `ECU_44`–`49` negative RPM correlations (`r = -0.78` to `-0.91`) and `41`/`42`/`4C`/`71` positive correlations, and keeps brake/side-stand pins open.

**Status tags used below**

| Tag | Meaning |
| :--- | :--- |
| **Verified** | Direct evidence in our own logs (raw frames, state changes, known events) |
| **Plausible** | Consistent with the data, but not independently confirmed |
| **Unconfirmed** | Label or scale is a guess |
| **Rejected** | Earlier label shown to be wrong |

---

## 1. Hardware & Wiring Requirements

*(Unchanged from the previous revision, not re-tested in this analysis.)*

### Adapter Compatibility
* **Required Chipset:** ELM327 v1.4 or v1.5 class adapter (e.g., Lonelec Bluetooth v1.5). Adapters that cannot do `ATCAF0` and raw ISO-TP framing will fail to handshake with the Marelli 7SM. The Lonelec v1.5 works with `ATCAF0`.
* **Ducati 4-Pin DDA to 16-Pin OBD2 Pinout:**
  * **Ducati Pin 1** (Red/White) → **OBD2 Pin 16** (+12V Battery)
  * **Ducati Pin 2** (Black) → **OBD2 Pins 4 & 5** (Ground)
  * **Ducati Pin 3** (White/Yellow, CAN-High) → **OBD2 Pin 6** (CAN-H)
  * **Ducati Pin 4** (White/Blue, CAN-Low) → **OBD2 Pin 14** (CAN-L)

### Connection Behavior by Module
* **Engine ECU (`7E0` / `7E8`):** Responds continuously to KWP2000 diagnostic queries both stationary and while riding. Requires ignition key ON and red engine kill-switch in **RUN**.
* **BBS / ABS Module (`7E2` / `7EA`):** Reported to respond only when stationary. Always poll vehicle speed from the Engine ECU (`02217A` → PID `79`) instead. *(Not re-tested.)*

---

## 2. ELM327 Initialization Sequence

The Marelli 7SM answers neither standard OBD-II Mode `01` nor UDS Mode `22`. Both return a negative response with NRC `0x11` (service not supported): `03 7F 01 11` and `03 7F 22 11` (**Verified**, probe 29.11.2026). Service `0x21` (KWP2000) is the only one that returned live data in our tests, and requests need a manual ISO-TP length byte (`ATCAF0`).

```text
ATZ          # Reset ELM327
ATE0         # Echo off
ATL0         # Linefeeds off
ATS0         # Spaces off
ATH0         # Headers off
ATSP6        # Protocol 6: ISO 15765-4 CAN (11-bit ID, 500 kbaud)
ATCAF0       # CAN Auto-Formatting OFF (manual PCI length bytes required)
ATSH7E0      # Set transmit header to Engine ECU (7E0)
ATCRA7E8     # Filter receive address to Engine ECU reply (7E8)
ATAT2        # Aggressive adaptive timing (measured ~11-13 % faster polling)
ATST14       # Reply timeout 20 x 4 ms = 80 ms (validated 30.11: slow requests 17.5 % -> 2.0 %)
021001       # Open KWP2000 Standard Diagnostic Session
```

* **ATAT2:** `ATAT1` gave no measurable change. `ATAT2` shortened the row time from 0.762 s to 0.648 s with 7 requests per row, and from ~0.45 s to ~0.40 s with 4 requests per row (stationary tests). The gain grows after a few seconds of traffic.
* **Session keep-alive:** resend `021001` every ~3 seconds so the diagnostic session does not time out.
* **ATST14 (validated):** `ATST hh` sets the ELM327 reply timeout to `hh × 4 ms` (default `32` hex = 200 ms); with adaptive timing the ELM stays at or below it. With the default timeout 17.5 % of requests took ~204 ms instead of ~51 ms. With `ATST14` (80 ms, placed after `ATAT2` and after `ATZ`, which restores the default) the next ride showed 2.0 % slow requests, a mean request time of 60 ms instead of 86 ms, a row rate of 4.69 Hz instead of 2.85 Hz and **0 bad replies in 15,314 requests** (0.25 % before). `ATST19` was not needed. The init loop discards the replies, so a rejected command (`?`) would only show up as unchanged timing; check the raw log after any change to the init list.
* **Clean session exit:** send `0120` followed by `ATPC` (protocol close) before closing the serial socket.
* **Trailing `1` on commands:** not used and not needed with this approach (see section 6).

---

## 3. Frame Formats and Identifier Space

### Reply formats (**Verified**, 9,476 raw replies from the 29.11.2026 ride, all consistent)

| Type | Raw frame | Decoding |
| :--- | :--- | :--- |
| 16-bit value | `04 61 PP AA BB` | `AA*256 + BB` (big-endian, unsigned) |
| 8-bit value | `03 61 PP AA` | `AA` |
| Negative response | `03 7F 21 31` | NRC `0x31` = request out of range (identifier does not exist) |

`04` / `03` is the ISO-TP single-frame length byte left in place by `ATCAF0`. The PID echoed in every reply matched the PID requested in 100 % of cases, so the parser cannot slip by one position. All replies were single-frame; no multi-frame (`10 xx ...`) replies exist.

### Identifier census (**Verified**, probe 29.11.2026, service `0x21`, IDs `0x01`–`0xFE`)

* **89 identifiers respond**, all inside `0x30`–`0x92`: 61 return 16-bit values and 28 return 8-bit values.
* **165 identifiers return NRC `0x31`** (do not exist), including these gaps inside the range: `39`, `4D`, `4E`, `51`, `52`, `6C`, `6D`, `7C`, `7D`, `8A`.
* **No identifier is multi-frame and none returned a "security / conditions" error.** There is no hidden MAP block in service `0x21`, `0x01` or `0x22`.

---

## 4. PID Map (`0221xx`)

Commands are sent as `0221<PID>` and answered as described in section 3.

### A. Core engine, throttle & speed

| Command | ECU ID | Parameter | Unit | Scaling | Status | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `022130` | `ECU_30` | Engine RPM | rpm | `A*256+B` | **Verified** | 0 engine off; ~1,300–1,700 warm idle |
| `022179` | `ECU_79` | Vehicle speed | km/h | `1.0` | **Plausible** | Integer km/h; not compared with GPS |
| `02213B` | `ECU_3B` | Twistgrip position | % | `(A*256+B)/10` | **Verified** | 0.0 closed to 100.0 % |
| `02213C` | `ECU_3C` | Throttle position 1 (TPS1) | % | `(A*256+B)/10` | **Verified** | 16.5–16.6 % at key-on, ~12.4–13.1 % closed throttle while running. Highest seen 74.6 % |
| `02213E` | `ECU_3E` | Throttle position 2 (TPS2) | % | `(A*256+B)/10` | **Plausible** | Twin of TPS1, within ~0.2 % |

At 100 % twistgrip the TPS reached only ~59–64 % in the 29.11 ride (and 74.6 % in the 14:23 drive), so the throttle is electronically limited.

### B. Temperatures

| Command | ECU ID | Parameter | Unit | Scaling | Status | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `022134` | `ECU_34` | Engine temperature (coolant or oil) | °C | `(A*256+B) - 40` | **Plausible** | Logged 6–90 °C in a 22 min drive and 8–105 °C in the 27.11 scan. `ECU_33` carries identical values |
| `022131` | `ECU_31` | Slow temperature (label uncertain) | °C | `(A*256+B) - 40` | **Unconfirmed** | Rose only 6 → 10 °C while `ECU_34` rose 8 → 105 °C in the same scan, which is unlike a coolant sensor. Possibly an ambient-type temperature |
| `022132` | `ECU_32` | Intake air temperature (IAT) | °C | `(A*256+B) - 40` | **Plausible** | 15 → 30 °C during the scan (heat soak) |
| `022135` | `ECU_35` | Unknown temperature-type value | — | — | **Unconfirmed** | Constant 48 raw throughout |

### C. Fuel, O2 sensors & closed-loop trims

| Command | ECU ID | Parameter | Unit | Scaling | Status | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `022159` | `ECU_59` | Short-term fuel trim, cylinder 1 | % | `((A*256+B) - 40000)/400` | **Verified** (scale), sign **Plausible** | Centered on 40000. Range −15.9 to +10.8 % in the 30.11 ride; exactly 0 in open loop (29 % of samples). **Sign is probably inverted: positive = fuel removed** (section 7); the same response appeared in two rides |
| `02215A` | `ECU_5A` | Short-term fuel trim, cylinder 2 | % | `((A*256+B) - 40000)/400` | **Verified** (pairing), **Anomaly** 25.12 | Same scale and sign convention. Pairs with `ECU_58` in earlier rides; **in both 25.12 runs (`105400` and `110503`), all 268 and 209 raw replies were `04615A9C40||>` (`0x9C40` = 40000 = 0.0 %)** |
| `022157` | `ECU_57` | Narrowband O2 sensor 1 | mV (assumed) | `A*256+B` | **Verified** | **High = rich**: reads 9 % rich in coast and 100 % rich while accelerating. Bimodal (only 6 % of samples between 200 and 600). Pairs with `ECU_59` (r = 0.46 and 0.39 in the two rides). Coast 9–19 % rich, acceleration 100 %, TPS above 20 % 77–95 % rich. Range 19–874 |
| `022158` | `ECU_58` | Narrowband O2 sensor 2 | mV (assumed) | `A*256+B` | **Verified** | Same behavior: 0–15 % rich in coast, 95–100 % while accelerating, 12 % of samples between 200 and 600. Pairs with `ECU_5A`. Range 13–892 |
| `022144` / `022145` | `ECU_44` / `ECU_45` | **Air-pressure-type value, cyl 1 / 2 (candidate MAP)**; formerly "injector pulse" | raw units, mbar if a pressure (the old "ms" figure is raw ÷ 100) | raw `A*256+B` | **Unconfirmed** | 635 / 621 at idle (6.35 / 6.21 on the old scale). Key-on 934–941 or 967–969 depending on where the bike was parked. See notes below |
| `022146` / `022147` | `ECU_46` / `ECU_47` | Pressure-type value, second pair (lower) | raw units | raw `A*256+B` | **Unconfirmed** | Key-on 774 / 779, about 527 / 516 at idle. `44`/`46` ratio 1.20 ± 0.06 |
| `022148` / `022149` | `ECU_48` / `ECU_49` | Pressure-type value, third pair | raw units | raw `A*256+B` | **Unconfirmed** | Key-on 934 / 934, about 636 / 616 at idle |

Notes on `ECU_44`–`ECU_49` (re-evaluated in update 5). They were first taken to be injector pulse widths (raw ÷ 100 = ms). The data fit an air-pressure value in raw mbar better, but this is **not confirmed**:

*For a pressure:*
* **Ceiling at the key-on value.** None of the six channels exceeds its key-on value while running (0 % of running samples in the 27.11 scan). The highest values in pulls reach 0.98–0.99 of the local key-on value (928–934 against 941; 921–924 against 940 near home).
* **Closed throttle:** the value falls as RPM rises (6.2 → 4.4 on the old scale, i.e. 620 → 440; correlation −0.38 to −0.55 in the scan) and never reads 0 on coast (minimum 4.02 / 402).
* **No response to the closed-loop trims** (−0.2 % per 1 % trim, ±0.14), as expected for a pressure but not for a final injector pulse.
* **The key-on value looks like ambient pressure.** It persists across key cycles and takes only 934–935, 940–941 and 967–969; each ride starts at the value the previous one ended with (968/969 → 967/968, 940/941 → 941); and 27.11 gave 934.5 against 940 on 29.11, i.e. +5.5 against a +5.3 hPa station-pressure change (if parked in the same place). 940–941 matches the estimated ambient pressure at home (941–946 hPa).
* **One of two clean altitude tests agrees:** in the 30.11 17:32 ride (key-on 968 → 940) the idle value fell by 32 (expected about −27).

*Against, or open:*
* In the 01.12 ride (key-on 941 → 968) the idle value did not rise (629 → 626, expected about +27).
* The dependence on TPS is weak in the scan (0.08–0.16, TPS only 11–27 %).
* The idle level (~620–635 mbar if a pressure) is higher than a simple closed-throttle manifold would give. A high-overlap engine could explain it, or the quantity is not plain MAP.
* The absolute scale (÷100 = ms, or raw = mbar) has not been verified against an external reference.

*IAWDiag:* its list shows "Air pressure R / F" around 45–46 and "Air pressure C1 / C2" at 6F / 70 (section 4F). `ECU_6F` / `ECU_70` fail a pressure test (0 or ~1,250 at key-on, no ceiling).

*Decisive tests:*
1. Key-on value of `ECU_44` against the MeteoSwiss station pressure at the parking place for six or more key-on events (the slope should be 1 hPa per hPa; the old "9.4 ms" would not move).
2. A ride with a known long descent or climb: the idle level should shift by the pressure change.
3. A firm pull: values approaching the local ambient.

If confirmed, `ECU_44` is a manifold-pressure value in mbar, not a fuelling index; there would still be no readable injector time. The facts that were already established stay valid: `ECU_44` ignores the trims, never reads 0 on coast, and its scale is unverified.

### D. Ignition, load-type values, supply voltage & status

| Command | ECU ID | Parameter | Unit | Scaling | Status | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `022155` / `022156` | `ECU_55` / `ECU_56` | Battery / system voltage | V | `A / 10` (8-bit) | **Verified** | 11.7 V key-on, dips to 8.5 and 10.0 V while cranking, 13.3–14.6 V running |
| `022172` | `ECU_72` | Engine running flag | flag | `A` (8-bit) | **Verified** | 0 engine off, 100 as soon as RPM appears |
| `02214A` | `ECU_4A` | Ignition advance | ° BTDC | `(A*256+B)/10` | **Plausible** | 5.5° at key-on, up to 41.2° in the scan. `ECU_4B` has the same range (second plug/cylinder, likely) |
| `02214F` / `022150` | `ECU_4F` / `ECU_50` | Cylinder air-load type value | raw | `A*256+B` | **Unconfirmed** | 0 engine off; ~1,100–1,300 at idle; correlates 0.56–0.67 with `44`/`46`. Very noisy and not explained by TPS and RPM (cross-validated R² ≤ 0.21) |
| `022165` | `ECU_65` | ECU state flag | raw (8-bit) | `A` | **Plausible** | 0–5, with 255 spikes |
| `022186` | `ECU_86` | Engine stopped / neutral flag | flag (8-bit) | `A` | **Plausible** | 1 engine off, mostly 0 running |

> **Gear position note:** the 2013–2015 Hypermotard 821 has no gear position sensor. Calculate gear in post-processing from `Speed_kmh / (RPM / 1000)` (`1st ≈ 8.7`, `2nd ≈ 12.1`, `3rd ≈ 15.3`, `4th ≈ 18.1`, `5th ≈ 20.5`, `6th ≈ 22.3 km/h per 1,000 RPM`). *(Not re-tested.)*

### E. Channels identified as derived or unknown

| ECU ID | Finding | Status |
| :--- | :--- | :--- |
| `ECU_3D`, `ECU_3F` | **Inverted throttle-sensor tracks** (see section 5) | **Verified** |
| `ECU_36`, `ECU_37`, `ECU_3A` | Raw twistgrip-sensor-type tracks: 204 raw at closed grip, rising to 512–635, correlation 0.79–0.93 with the twistgrip | **Plausible** |
| `ECU_40`–`ECU_43` | **TPS-derived index**, not air charge: smooth function of TPS (`log(PID40)` cross-validated R² 0.84 from TPS and RPM), weak dependence on RPM, engine-off value (67) lies on the running TPS curve | **Plausible** |
| `ECU_38` | **Unreliable two-state value** (see section 5) | **Rejected** as barometer |
| `ECU_5B`, `ECU_5C` | Pressure-like scale (86.0 engine off, clips at 100.0), **rises** with RPM (r 0.74) and speed (r 0.68) | **Unconfirmed** |
| `ECU_7A`, `ECU_7B` | **Unknown flicker channels, not load-related** (tested as MAP candidates and rejected, 01.12.2026): bimodal around ~550 and ~710 with no memory between samples, median 613–643 in every regime, no dependence on TPS, RPM, speed or temperature; key-on 953 on 01.12 vs 1128 on 27.11 | **Rejected** as MAP |
| `ECU_53`, `ECU_54` | 1350 engine off, 1400–1700 running | **Unconfirmed** |
| `ECU_5D`, `ECU_5E`, `ECU_66` | 8-bit counters, 0–5 | **Unconfirmed** |
| `ECU_77`, `ECU_78` | 8-bit, constant 5 | **Unconfirmed** |
| `ECU_7E`, `ECU_7F`, `ECU_80`, `ECU_8C`, `ECU_8D` | 8-bit state values (`7E`: 8 → 4 after start, `80`: 1 → 4, `8C`/`8D`: 1–8, `7F`: spikes to 64–128) | **Unconfirmed** |
| `ECU_81`, `ECU_83`–`ECU_92` | 8-bit flags and constants (e.g. `84` = 255, `90` = 100 with dips to 50, `91`/`92` = 0). Not polled in the live stationary capture, scan values only | **Unconfirmed** |

**There is no confirmed MAP channel.** The best candidate is the pressure-type group `ECU_44`–`ECU_49` (section 4C). Nothing else in the 89 identifiers has the expected MAP behavior (engine-off equal to ambient, far lower at idle, rising toward ambient with throttle, falling with RPM at fixed throttle).

### Test for an analog MAP signal (completed 01.12.2026)

The ECU may digitize the MAP sensor voltage and expose the raw ADC value. A raw 5 V sensor channel would have to show:
1. Two channels (one per cylinder) that read the same at key-on, equivalent to roughly 4.0–4.3 V (about 800–880 counts on a 10-bit ADC, 3,300–3,500 on 12-bit, 4,000–4,300 mV).
2. A key-on value that follows the weather: 5 hPa is about 0.5 %, i.e. about 5 counts between days.
3. About 35–60 % of the key-on value at idle, with large scatter from intake pulses.
4. A rise toward the key-on value as the throttle opens, and a fall with RPM at a given throttle; lowest during engine braking, highest in a firm pull.
5. Possible clipping at the typical rails: 0.25 V / 4.75 V = 51 / 972 counts (10-bit), 205 / 3,891 (12-bit) or 250 / 4,750 mV.

**Result.** The 61 16-bit channels of the 27.11 scan show no rail values and none fits all five signs. The only pair with the right key-on-to-running step, `ECU_7A` / `ECU_7B`, was logged in a dedicated ride (01.12.2026, 1,639 samples each, RPM up to 7,342, TPS up to 74 %, oil 3 → 86 °C) and fails signs 2 and 4: the median is 628 at idle, 613 in coast, 643 while accelerating and 618 above 45 % TPS; correlation with TPS is 0.00 / −0.03 and with RPM −0.09 / −0.03; oil temperature has no effect; the key-on value was 953 against 1128 on 27.11. `ECU_3D` / `ECU_3F` (key-on 855) are throttle-sensor tracks, and `ECU_5B` / `ECU_5C`, `ECU_38` and `ECU_40`–`ECU_43` read the same on different days and do not behave like MAP. **No MAP-type signal is exposed in service `0x21`**; the ECU may simply not publish the raw ADC value. Reading other services or ECU memory is not recommended without documentation.

### F. IAWDiag label cross-reference

IAWDiag (a Windows diagnostic tool for Marelli 7SM ECUs, also used on four-cylinder Aprilias) has a dropdown of labelled channels. The labels below were **transcribed from screenshots by a third party; the screenshots were not seen in this analysis, and the tool has not been connected to this bike.** Named entries line up with the same PID here (the anchors 30, 55–58 and 79 match); the "Unknown NN" counter in the transcription is one lower than the PID.

| ECU ID | IAWDiag label | Our evidence | Verdict |
| :--- | :--- | :--- | :--- |
| `30` | RPM | Verified | match |
| `32` | Air temperature 1 | 15 → 30 °C heat soak in the scan | match (plausible) |
| `34` | Engine temperature 1 | 8 → 105 °C | match |
| `55` / `56` | Voltage 1 / 2 | Verified battery voltage, 0.1 V | match |
| `57` / `58` | Lambda mV 1 / 2 | Verified narrowband O2 | match |
| `59` / `5A` | Unknown 59 / 5A | Verified trims (centered on 40000) | the tool has no label |
| `79` | Speed | integer km/h | match |
| `3D` / `3F` | Throttle 1CF1 / 2CF1 | Inverted throttle-sensor tracks | match |
| `3B` | Unknown 3A | Twistgrip, 0–100 % (verified) | tool label unknown |
| `3C` | Status handlebar | Throttle-plate position (TPS1), not the twistgrip | **conflict**: possibly a one-row shift in the transcription |
| `41` / `42` | Advance ignition corr. 2 / 3 | Correlate 0.99 with each other, 0.73 with TPS | plausible |
| `4C` | Advance ignition 1 | 3–65535 (65535 = invalid marker) | plausible |
| `45` / `46` | Air pressure R / F ("by index") | See section 4C: `44`–`49` fit a pressure value | candidate, unproven |
| `6F` / `70` | Air pressure C1 / C2 | Key-on 0 and 1,246, no ceiling, no throttle dependence | **rejected** as MAP |
| `82` | Status gear | Follows the gear estimated from speed and RPM (4H) | plausible |
| `89` | Status kill switch | Behaves like a clutch or neutral signal (4H) | **conflict** |
| `39`, `4D`, `4E`, `51`, `52`, `6C`, `6D`, `7C`, `7D`, `8A` | labels for multi-cylinder variants | NRC `0x31`: these do not exist on this ECU | consistent |
| `93`–`A1` | Traction control, quickshifter, wheel, track items | The 29.11 probe covered `01`–`FE`: every identifier above `92` returns NRC `0x31` | **do not exist on this bike** |

### G. Scan-only identifiers (previously unlisted, 27.11 scan)

| ECU ID | Range in the scan | Observations | Status |
| :--- | :--- | :--- | :--- |
| `4C` | 3–65535 (127 values) | Spikes to 65535 (`0xFFFF`); IAWDiag "Advance ignition 1" | **Unconfirmed** |
| `5F`, `60` | constant 0 | — | **Unconfirmed** |
| `61`, `62` | constant 223, 224 | consecutive constants (calibration-type) | **Unconfirmed** |
| `73`, `74` | constant 166, 167 | consecutive constants | **Unconfirmed** |
| `75`, `76` | constant 100 | — | **Unconfirmed** |
| `63`, `64` | 0–18,611 and 0–9,046 | 0 with the engine off, ~5,000 / ~2,700 at idle, scatter 22 % | **Unconfirmed** |
| `67`, `68` | 261–1,437 (nearly identical) | key-on 462, idle ~412 | **Unconfirmed** |
| `69` | 739–4,292 | key-on 1,383, idle ~1,237 | **Unconfirmed** |
| `6A`, `6B` | 0–4,289 and 0–4,667 | 0 with the engine off, scatter 42 % at idle | **Unconfirmed** |
| `6E`, `6F` | 0–4,515 and 0–4,470 | 0 with the engine off. IAWDiag labels `6F` "Air pressure C1" (rejected as a pressure) | **Unconfirmed** |
| `70` | 682–3,922 | key-on 1,246, idle 1,282. IAWDiag "Air pressure C2" (rejected) | **Unconfirmed** |
| `71` | 35,480–43,240 | centered on 40000 like the trims but no correlation with them (−0.08 / −0.15); correlates 0.37 with TPS and 0.45 with RPM; −11 to +8 % if read as a trim | **Unconfirmed** |
| `82` | 0–4 | see 4H | **Plausible** |

The `63`–`70` group (ranges up to ~4,700, zero at key-on for six of them, strong scatter at idle) looks like raw sampled values, possibly sensor voltages in mV. None of them fits a pressure channel.

### H. Status and switch flags (8-bit values; 27.11 scan, 163 running rows)

| ECU ID | IAWDiag label | Observation | Status |
| :--- | :--- | :--- | :--- |
| `82` | Status gear | 0 on 58 of 61 stationary rows; when moving it follows the gear estimated from speed/RPM (correlation 0.42, within one gear 76 %, values 0–4). The scan samples channels seconds apart, which blurs the match | **Plausible** |
| `89` | Status kill switch | Flips 0 ↔ 1 about every 10–20 s while the engine runs (1 on 29 % of rows); speed per 1,000 rpm is half as high when it is 1 (6.4 against 13.1); it was 1 while rolling to a stop at the end of the scan. This looks like a **clutch-lever (or neutral) signal**, not a kill switch | **Conflict** |
| `88` | Unknown 87 | 0, except on the one row (t = 1,554 s) just before the engine stopped: a kill-switch-type event | **Plausible** |
| `8B` | Unknown 8A | 1, except on the same row (0): complement of `88` | **Plausible** |
| `86` | — | 1 with the engine off and on the first two stationary rows (neutral or engine stopped) | **Plausible** |
| `85` | Unknown 84 | 0 with the engine off, 3 on every running row: engine state | **Plausible** |
| `72` | — | 0 off, 100 running | **Verified** |
| `65` | — | 0–5 with 253–255 spikes; mean 14 while moving against 2.3 stopped | **Plausible** |
| `90` | Unknown 8F | 100, with dips to 50 on five rows at 48–51 km/h | **Unconfirmed** |

**Probe capture (25.12.2026, `FLAGS`):** `ECU_88`/`8B` toggled on kill-switch transitions; `ECU_89` toggled during clutch/gear stages; `ECU_81` shifted during gear/neutral stages; `ECU_86` dropped from `1` to `0` at `BRAKE_FRONT_1` and stayed `0` through kill-switch stages. **Dedicated brake and side-stand 8-bit PIDs remain unresolved;** `ECU_55`/`56` in `FLAGS` logged raw counts `119–129` (verify scaling before comparing with `0.1 V` tables). They can be found with the key ON and the engine OFF, logging all 28 8-bit identifiers (`55`, `56`, `5D`, `5E`, `65`, `66`, `72`, `77`, `78`, `7E`, `7F`, `80`, `81`, `83`–`92` except the non-existent `8A`) while performing one action at a time with a pause between: pull and release the clutch (×3), shift to neutral and back to first (×3), side stand up and down (×3), front brake lever and rear pedal (×3), kill switch RUN → OFF → RUN. The channel that changes with each action identifies the input.

---

## 5. Rejected Earlier Identifications

| Earlier label | What it really is | Evidence |
| :--- | :--- | :--- |
| **`ECU_3D` "MAP cylinder 1 (horizontal)"**, kPa | Inverted throttle-sensor track: `3D/10 = 101.7 − 0.98 × TPS` | R² 0.995 against TPS alone; the RPM coefficient is ~0.02 kPa per 1000 rpm; predicts the key-on reading exactly (TPS 16.5 % → 85.4, measured 85.4). A real MAP would depend strongly on RPM and would equal ambient with the engine off |
| **`ECU_3F` "MAP cylinder 2 (vertical)"**, kPa | Same, other throttle body: `3F/10 = 102.5 − 1.02 × TPS` | R² 0.964 |
| **`ECU_38` "Barometric pressure"**, kPa | Two-state internal value, not a barometer | Reads 968 at rest and at idle, then flips to 104 (10.4 kPa) during throttle blips (RPM above ~2,150 with TPS ≥ 13.7 %, 11 of 93 running rows); only 104 and 967–969 ever appear. Read the same 968 on 27.11 and 29.11 although station pressure differed by ~5 hPa. Do not use for ambient/altitude pressure correction |
| **`ECU_36` "Battery voltage"**, `×0.0625` | Twistgrip-sensor-type raw track | Correlates 0.79 with the twistgrip and 0.80 with TPS; real voltage is `ECU_55`/`ECU_56` |
| **`ECU_44` "Actual injector pulse (final, includes trims), 0 ms on DFCO"** | Pulse-type value that ignores the closed-loop trims | −0.2 % response to a 1 % trim; minimum 4.02 ms in a 22 min drive, including 380 coasting rows. It is probably a pressure-type value, not a pulse (section 4C) |
| **`ECU_46`/`ECU_47` "base fuel table pulse"** | Pulse-type value, label unproven | See section 4C |
| **Formula: total enrichment = (44/46 − 1) × 100** | Not a measure of trim or enrichment | The ratio is ~1.20 ± 0.06 and does not follow the trim or the coolant temperature |
| **Formula: speed-density air mass using `ECU_3D` as MAP** | Invalid, there is no MAP input | See above |
| **STFT sign: positive = fuel added** (assumed) | Probably the opposite: positive = fuel removed | After a rich O2 reading the trim rises (+5.5 %/V cyl 1, +4.1 %/V cyl 2, ±1.2); at idle, where O2 is leaner, the trims are −4.1 / −2.8. See section 7 |
| **`ECU_7A` / `ECU_7B` as a raw MAP-voltage pair** | Unrelated flicker channels | No dependence on throttle, RPM, speed or temperature over a ride with coast and pulls; key-on value differs by 175 counts between days (section 4E) |
| **Polling at 8–10 Hz with ~15–20 ms per command** | Measured ~51–60 ms per command | See section 6 |
| **Trailing `1` on commands to speed up replies** | Not used; not needed | See section 6 |

---

## 6. High-Speed Logging Strategy (measured)

### Measured adapter performance (Lonelec ELM327 v1.5, `ATAT2`)

| Condition | Time per request | Notes |
| :--- | :--- | :--- |
| Engine off, no `ATAT`, 7 PIDs/row | ~108 ms | 1.3 Hz row rate |
| Engine off, `ATAT2`, 4 PIDs/row | ~100 ms | ~2.5 Hz |
| Engine running (road) | ~51–60 ms | ~20 requests/s |
| Road ride 30.11 08:15 (`ATAT2`, default timeout, 4 PIDs/row) | median 52 ms, mean 86 ms | ~2.9 Hz. 17.5 % of requests take ~204 ms (the ELM default timeout), at every RPM, so this is adapter/link behavior, not the ECU |
| Road ride 30.11 17:32 (`ATAT2` + `ATST14`, 4 PIDs/row) | median 52 ms, mean 60 ms | **4.69 Hz.** 2.0 % of requests over 150 ms, 0 bad replies in 15,314 |
| Road ride 01.12 08:07 (`ATAT2` + `ATST14`, 5 PIDs/row incl. one diagnostic PID) | median 53 ms, mean 66 ms | 3.0 Hz (five requests per row). 5.9 % of requests over 150 ms, 0 bad replies in 16,554 |
| Full 89-identifier scan | ~9.5 s per sweep | Channels are sampled seconds apart |

Polling more channels does not shorten the per-request time. Throughput comes from sending **fewer requests per row**.

The 30.11 raw log also shows one 2 s communication glitch (t ≈ 49–51 s): 24 of 9,422 requests (0.25 %) returned `STOPPED`, empty or shifted replies. It is harmless for the analysis: the parser keys on the PID echoed in each reply, so shifted replies still decode correctly and truncated ones are dropped. The notebook `hypermotard_afr_maps.ipynb` reports the bad-reply share for every raw log.

### Current logger design (`DucatiFastLoggerApp_test.py`)

1. **Fast channels, every row:** `30` (RPM), `79` (speed), `3C` (TPS).
2. **Slow rotation, one per row:** `3B` (twistgrip), `44`, `59` (STFT1), `5A` (STFT2), `57` (O2 1), `58` (O2 2). Each is refreshed every 6 rows (~1.6 s) and held in between.
3. **Every 40 rows:** `34` (engine temperature) and `38` (two-state internal flag `967–969` / `104`, not a barometer; see section 5).
4. **Command format:** `0221<PID>` with `ATCAF0`; the parser keys on the PID echoed in each reply.
5. **Typical row rate:** ~4.7 Hz on the road with four requests per row and `ATST14` (about 2.9 Hz with the default timeout). Extra diagnostic PIDs cost about one request per row.
6. **Raw log:** every request and reply is also written to `<name>_raw.csv` (`Time_s`, `Cycle`, `Cmd`, `Reply`). Use it for fresh-sample analysis and to check frame lengths.
7. **Freshness:** the main CSV repeats held values. The `SlowPID` column names the channel that was polled on that row; only use a slow channel's value on rows where it matches (e.g. `STFT1_pct` when `SlowPID == "59"`). Do not use `State38_flag` (`ECU_38`) for barometric or altitude correction; it is a two-state internal flag (`967–969` vs. `104`).

8. **Diagnostic PIDs:** `DIAG_PIDS` (empty by default) and `DIAG_EVERY` poll extra channels into the raw log only. Each added PID per row costs about one request (~0.06 s). Leave it empty for normal AFR logging.

### Android (Pydroid 3 or APK) implementation notes
* **RFCOMM connection:** `device.createInsecureRfcommSocketToServiceRecord(UUID)` with a reflection fallback to `device.createRfcommSocket(1)` for older stacks.
* **Prevent sleep throttling:** `WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON` in `on_start()`, and exempt the app from battery optimization.
* **APK builds:** the app needs the Bluetooth runtime permission on Android 12+, and the CSV should go to the app's external files folder so it can be copied off the phone.

---

## 7. Post-Processing

### Closed-loop trim

$$\text{STFT (\%)} = \frac{\text{ECU\_59} - 40000}{400}$$

The same formula applies to `ECU_5A` for cylinder 2.

**Sign convention (three rides, inferred from dynamics, not proven):** after a rich O2 reading the trim *rises* (+4.7 and +4.0 %/V, ±0.6, pooled; own-cylinder correlation 0.41 / 0.37 vs 0.22 / 0.21 for the cross pairing), and at idle (leaner O2) the trims are negative. With the usual convention a rich reading should lower the fuel correction, so a **positive trim most likely means fuel is being removed and a negative trim means fuel is being added**. When comparing with other tools, flip the sign (`FLIP_TRIM_SIGN = True` in the notebook shows "fuel added" as positive).

### AFR-related maps (RPM on y, TPS on x)

A narrowband O2 sensor reports only rich or lean around stoichiometric (high mV = rich, verified). It does **not** give a numeric AFR, and at open loop (trim exactly 0 at higher load) it saturates on rich. The notebook `hypermotard_afr_maps.ipynb` builds all of the following from a raw log. Useful per-cell quantities:
1. Mean STFT1 and STFT2 (how much the ECU adds or removes).
2. Fraction of fresh samples with O2 above 450 mV (rich). A well-controlled closed loop sits near 40–60 %.
3. Mean `ECU_44` (candidate air-pressure value, unconfirmed; not a fuelling index and not a trimmed pulse).
4. Sample count per cell; mark cells open-loop when STFT is exactly 0.

Use only freshly polled samples (from the raw file or via `SlowPID`). For a real numeric AFR a wideband sensor in the exhaust is required.

**Engine temperature matters.** The first two rides were mostly warm-up (oil 7–12 → 73–79 °C, 6–8 min below 60 °C). In the first ride the closed-loop idle trim moved from −3.6 % (below 40 °C) to −1.8 % (40–60 °C) and −0.6 % (60–80 °C), and the open-loop share fell from 49 % to 12 %. Cells that looked large in the cold ride (+5.0 % at 3.5–4.5k rpm, TPS 14.5–16 %) disappear when only warm samples are used. Use only samples with the engine temperature (`ECU_34`) at or above 60 °C, ideally above 80 °C (`MIN_OIL_C` in the notebook).

### Accepted closed-loop fuelling map (v1, 01.12.2026)

**Data:** three rides pooled (30.11 08:15, 30.11 17:32, 01.12 08:07), 46.9 min, 41,290 requests of which 24 were bad (0.06 %), engine temperature at or above 60 °C: 4,907 warm cycles of 9,380. Fresh samples only (raw log).

**Method.** In closed loop the ECU steers the mixture to stoichiometric, so the trim is the correction the base map needs in that cell:

$$\text{AFR}_{\text{base}} \approx \text{AFR}_{\text{stoich}} \times \left(1 - \frac{\text{STFT}}{100}\right)$$

with `AFR_stoich` = 14.7 for gasoline (about 14.1 for E10) and positive STFT = fuel removed. It is valid only where the trim is not exactly 0, ignores any hidden long-term (learned) correction, and each cell is good to roughly ±0.1 AFR.

**Estimated base AFR** (cells with at least 6 samples; TPS % across, RPM down):

| RPM \ TPS % | 11–13 | 13–14.5 | 14.5–16 | 16–20 | 20–30 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Cylinder 1** | | | | | |
| below 1.5k | 15.0 | 15.4 | – | – | – |
| 1.5–2k | 15.2 | 15.3 | – | – | – |
| 2–2.5k | 14.8 | 15.0 | 14.9 | – | – |
| 2.5–3k | – | 14.9 | 14.8 | – | – |
| 3–3.5k | – | 15.0 | 14.9 | – | – |
| 3.5–4.5k | – | 14.6 | 14.6 | 14.4 | – |
| above 4.5k | – | – | 14.6 | 14.6 | 14.5 |
| **Cylinder 2** | | | | | |
| below 1.5k | 14.8 | 14.8 | – | – | – |
| 1.5–2k | 15.0 | 15.0 | – | – | – |
| 2–2.5k | 14.6 | 14.8 | – | – | – |
| 2.5–3k | – | 14.8 | 14.7 | – | – |
| 3–3.5k | – | 14.5 | 14.5 | – | – |
| 3.5–4.5k | – | 14.7 | 14.7 | 14.5 | – |
| above 4.5k | – | – | 14.5 | 14.4 | – |

**Mean closed-loop trim (ECU sign, %), cylinder 1:** −2.0 / −4.8 (below 1.5k, TPS 11–13 / 13–14.5 %), −3.1 / −3.9 (1.5–2k), −0.5 / −1.8 / −1.5 (2–2.5k), −1.2 / −0.7 (2.5–3k), −2.2 / −1.1 (3–3.5k), +0.5 / +0.9 / +1.9 (3.5–4.5k), +0.9 / +0.8 / +1.4 (above 4.5k, TPS 14.5–30 %).

**Findings**
* **Idle and light throttle up to 2k rpm (TPS 11–14.5 %):** trims −2.0 to −4.8 % (z up to −7), so the base map is about 3–5 % lean and the ECU adds fuel.
* **2–3.5k rpm:** −0.5 to −2.2 %, base AFR 14.5–15.0.
* **3.5k rpm and above:** +0.5 to +1.9 % (not significant in single cells), base AFR 14.4–14.6, about 1–2 % rich.
* **Cells with |z| > 2.5 and n ≥ 10:** STFT1 −2.0, −3.1, −3.9, −1.8, −1.2 and −2.2; STFT2 −2.1, −2.1, −1.0, +1.25 (3–3.5k, TPS 13–14.5 %) and +2.0 (above 4.5k, TPS 16–20 %).
* **Cylinder 2 runs about 0.2–0.4 AFR richer than cylinder 1** in most cells (at 3–3.5k rpm 14.5 against 15.0).
* **Ride to ride:** rides 2 and 3 agree within about 0.4 % in the cells with enough samples; ride 1 differs in two cells (+1.6 against −3.0 at 2–2.5k rpm, TPS 13–14.5 %), probably from incomplete warm-up.
* **O2 checks (all rides):** coast 10–12 % rich, acceleration 95–98 %, TPS above 20 % 91–93 %; open loop on 24 % of samples overall.

**Limits.** The closed-loop region ends around 20 % TPS. The open-loop share is 17 % at TPS 11–13 %, 29 % at 13–14.5 %, 4 % at 14.5–16 %, 27 % at 16–20 %, **73 % at 20–30 % and 100 % above 30 % (8 samples)**, and 27–43 % above 2,500 rpm. There the O2 reads rich (86 % at TPS 16–20 %, 90 % at 20–30 %, 100 % above 30 %) but a narrowband sensor cannot say how rich, so the map above about 20 % TPS needs a wideband sensor. Further rides with the current setup would not fill it. The sign convention is inferred, not proven.

**Reproducing it.** The notebook `hypermotard_afr_maps.ipynb` reads the logger's own files: set `LOG_PATHS` to one or several `hypermotard_fastlog_<timestamp>.csv` (or leave it empty to use the newest). If the matching `_raw.csv` is next to it, it is used (one timestamped row per real reply, plus link-quality checks); otherwise the main CSV is used and each slow channel counts only on the row where `SlowPID` names it, so repeated held values are not over-weighted. Both sources gave identical maps for the three rides above. Settings: `MIN_OIL_C`, `STOICH_AFR`, `TRIM_POSITIVE_REMOVES_FUEL`, `FLIP_TRIM_SIGN`, bin edges and `MIN_SAMPLES`. It writes `<name>_maps.png` and `<name>_base_afr.png`.

Hypothesis (unverified): Marelli fuelling on Ducati may use manifold pressure at low throttle and an alpha-N (TPS × RPM) strategy at higher throttle. Since no MAP value is readable, treat the low-TPS cells (idle and light cruise) with care, as their behavior may differ from the rest of the map.

### Probe Capture Findings (`hypermotard_probe_capture_20261225_104648.csv`, 4,514 rows)

* **`PRESSURE` sequence (16-bit candidates, running rows):** `ECU_44`–`49` showed strong negative correlations with RPM (`r = -0.895` for `44`, `-0.854` for `45`, `-0.910` for `46`, `-0.775` for `47`, `-0.812` for `48`, `-0.783` for `49`), dropping from key-on medians (`970–977` for `44/45/48/49`, `804–810` for `46/47`) down to `360–466` minimums during blips.
* **Ignition & trim-like candidates (`41`, `42`, `4C`, `71`):** All correlated positively with RPM (`r = +0.62` to `+0.81`) and TPS (`r = +0.70` to `+0.82`) during the `PRESSURE` sequence.
* **`FLAGS` sequence (8-bit identifiers):** `ECU_88`/`8B` confirmed kill-switch complement behavior; `ECU_89` and `ECU_81` tracked clutch/gear/neutral transitions; brake and side-stand switches did not isolate cleanly.

### 25.12.2026 Audit & Run 2 Warm-Segment Summary (`OilTemp_C >= 60 °C`)

* **Logger apps:** `DucatiFastLoggerApp_test (1).py` and `(2).py` are byte-identical (SHA-256 `5283f628df4509f5`, 0 non-`61` replies in `7,586` and `5,922` raw requests).
* **`02215A` raw audit:** Every `02215A` reply in Run 1 (`268/268`) and Run 2 (`209/209`) was `04615A9C40||>` (`0x9C40` = 40000 → `0.0 %`), indicating cylinder 2 closed-loop trim was inactive/held at neutral during both rides.
* **Run 1 O2 `>1000` audit:** The four fresh readings above 1000 (`PID57_raw` at `t = 4.866, 7.218, 9.330 s` → `0552`, `04F5`, `0499` hex = `1362, 1269, 1177`; `PID58_raw` at `t = 2.910 s` → `0527` hex = `1319`) are genuine single-frame `61` replies, not frame shifts.
* **`ECU_38` vs. Villeneuve (985.9 hPa):** `ECU_38` stayed in `967–969` or `104` across both rides (~17–19 hPa below 985.9 hPa when high), confirming it is a two-state internal flag, not a barometer.
* **Run 2 (`110503`) warm `STFT1` (`OilTemp_C >= 60 °C`, `RPM > 500`, 142 fresh non-zero samples):** mean `+0.73 %`, median `+0.57 %`, range `-7.17 %` to `+13.13 %`.

| RPM \ TPS % | <13 | 13–14.5 | 14.5–16 | 16–20 | 20–30 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **<1.5k** | +1.38 % (14.50) | -6.98 % (15.73) | – | – | – |
| **1.5–2k** | -1.54 % (14.93) | +1.86 % (14.43) | – | – | – |
| **2–2.5k** | +0.41 % (14.64) | +0.51 % (14.62) | – | -1.41 % (14.91) | – |
| **2.5–3k** | – | +0.27 % (14.66) | 0.00 % (14.70) | -1.34 % (14.90) | – |
| **3–3.5k** | – | -1.67 % (14.95) | -1.48 % (14.92) | – | – |
| **3.5–4.5k** | – | +0.17 % (14.67) | -0.54 % (14.78) | +3.29 % (14.22) | -0.16 % (14.72) |
| **>4.5k** | – | – | +1.50 % (14.48) | +2.85 % (14.28) | +0.95 % (14.56) |

*(Values shown as mean `STFT1_pct` and estimated base AFR at `stoich = 14.7`; sparse cells included for reference.)*

### Virtual road dyno wheel power

$$P_{\text{wheel}} = \left( m_{\text{total}} \cdot \frac{\Delta v}{\Delta t} + \tfrac{1}{2}\rho C_d A v^2 + m_{\text{total}}\, g\, C_{rr} \right) \cdot v$$

Baseline constants (not verified): $m_{\text{total}} \approx 278\ \text{kg}$ (bike + rider), $C_d A \approx 0.56\ \text{m}^2$, $C_{rr} \approx 0.015$, drivetrain loss ≈ 10 %. Speed from `ECU_79` is an integer km/h, so use smoothing for $\Delta v / \Delta t$.

---

## 8. Open Questions

**Answered**
* O2 / trim relationship: own-cylinder pairing confirmed in three rides (57 ↔ 59, 58 ↔ 5A); the trim rises after rich readings, so the sign convention appears inverted (section 7).
* The O2 sensors switch in closed loop and read rich in open loop at higher load.
* `ATST14` removes the ~204 ms requests without increasing bad replies (section 2).
* Cold-engine trims differ strongly from warm ones; maps use warm samples only (section 7).
* No analog MAP signal is readable: `ECU_7A` / `ECU_7B` were tested and rejected (section 4E).
* The closed-loop map v1 is accepted (section 7).

**Still open (none blocking)**
* Confirm the trim sign convention independently (for example against a wideband sensor or a known lean/rich change).
* The map above about 20 % TPS needs a wideband sensor (the ECU is open loop there).
* Are `ECU_44`–`ECU_49` air-pressure values in mbar? The decisive tests (key-on value against station pressure, an altitude change, a firm pull) are in section 4C.
* Isolate dedicated brake and side-stand 8-bit inputs (kill-switch `88`/`8B` and clutch/gear `89`/`81` activity are now observed in the 25.12.2026 probe capture) and confirm `ECU_55`/`56` scaling in `FLAGS`.
* What are `ECU_38`, `ECU_5B`/`ECU_5C`, `ECU_4F`/`ECU_50`, `ECU_7A`/`ECU_7B` and `ECU_40`–`ECU_43`?
* Optional: log intake air temperature (`ECU_32`) to see whether it explains the ride-to-ride differences.
* Whether more identifiers appear in a different diagnostic session (not tested; changing sessions on an ECU should not be done blindly).

---

## 9. Evidence Used

| Date | Data set |
| :--- | :--- |
| 27.11.2026 | Full scan of all responding identifiers (167 rows, ~9.5 s apart) |
| 29.11.2026 14:23 | Road drive, 22.5 min, 5,651 rows, rotating polling with `ATAT2` |
| 29.11.2026 17:36 | Ride, 9.6 min, 2,095 rows, with raw request/reply log (9,476 frames) |
| 29.11.2026 19:52 | Stationary probe: identifier census, OBD-II / UDS probes, staged capture |
| 30.11.2026 08:15 | Ride, 13.5 min, 2,326 rows, raw log of 9,422 requests (O2 and trim study, first AFR maps) |
| 30.11.2026 17:32 | Ride, 15.3 min, 3,781 cycles, raw log of 15,314 requests with `ATST14`, 0 bad replies (warm-engine maps, base AFR estimate) |
| 01.12.2026 08:07 | Ride, 18.2 min, 3,278 rows, raw log of 16,554 requests with `ATST14`, 0 bad replies, `ECU_7A` / `ECU_7B` diagnostic polling (RPM to 7,342, TPS to 74 %) |
| 02.12.2026 | External reference: IAWDiag label list transcribed from screenshots (screenshots not seen; tool not connected to this bike), compared with the 27.11 scan and the later rides |

| 25.12.2026 10:46 | Probe capture (`hypermotard_probe_capture_20261225_104648.csv`), 4,514 rows across `FLAGS` and `PRESSURE` sequences |
| 25.12.2026 10:54 | Run 1 (`105400`), 645.7 s, 1,873 rows, raw log (7,586 requests, 0 bad replies), `LOG_SPARK = True` |
| 25.12.2026 11:05 | Run 2 (`110503`), 506.7 s, 1,462 rows, raw log (5,922 requests, 0 bad replies), `OilTemp_C` 60–77 °C |

Weather reference for pressure/state checks: MeteoSwiss station Le Bouveret, 976 hPa (27.11) and 981.3 hPa (29.11), at 375 m (bike roughly 300 m higher); Villeneuve reference on 25.12.2026: 985.9 hPa.
