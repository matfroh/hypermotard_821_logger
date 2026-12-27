import csv
import os
import re
import threading
import time
from datetime import datetime
from kivy.app import App
from kivy.clock import Clock
from kivy.uix.label import Label
from jnius import autoclass

MAC_ADDRESS = "00:1D:A5:09:04:4D"
SPP_UUID = "00001101-0000-1000-8000-00805F9B34FB"

# Polled every row (fresh each cycle)
FAST_PIDS = ("30", "79", "3C")  # RPM, Speed, TPS1

# Rotated slow PIDs (one per row):
#   3B : twistgrip %
#   44 : candidate MAP / air-pressure (raw mbar-like; re-evaluated from "inj")
#   59 : STFT1 (cyl 1 closed-loop trim)
#   5A : STFT2 (cyl 2 closed-loop trim; note Dec 25 logs showed 0x9C40 = 0.0%)
#   57 : O2 sensor 1 (narrowband-like raw)
#   58 : O2 sensor 2 (narrowband-like raw)
#   4A : ignition advance (deg BTDC = raw / 10)
LOG_SPARK = True
SLOW_PIDS = ("3B", "44", "59", "5A", "57", "58") + (("4A",) if LOG_SPARK else ())

# Every 40 rows: 34 = engine/oil temp (C = raw - 40).
# PID 38 (two-state internal flag 967-969 / 104) is excluded from main logging;
# keep it in EXTRA_DIAG_PIDS if you ever want to spot-check it.
SLOW40_PIDS = ("34",)

# Targeted discovery PIDs (raw log only) to test candidate MAP pairs (45-49)
# and KOEO=0 / decel-overrun injector/load candidates (6A, 6B, 6E, 6F, 67, 68).
# Excluded from default rotation: 3D/3F (inverted TPS), 7A/7B (rejected MAP flicker).
DIAG_PIDS = ("45", "46", "48", "49", "6A", "6B", "6E", "6F")
DIAG_EVERY = 2  # rotate one diagnostic PID every N rows (keeps ~3+ Hz throughput)

# Optional tank-reset range tracking (calibrated from pump-to-pump fill-ups)
TANK_CAPACITY_L = 14.5
DEFAULT_L_PER_100KM = 6.2
LOG_RAW = True


class DucatiFastLoggerApp(App):
    def build(self):
        self.status_label = Label(
            text="Starting Fast Logger (7E0)...\nEnsure key & kill-switch are ON.",
            font_size="16sp",
            halign="center",
        )
        self.running = True
        threading.Thread(target=self.log_loop, daemon=True).start()
        return self.status_label

    def on_start(self):
        try:
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            WindowManager_LayoutParams = autoclass(
                "android.view.WindowManager$LayoutParams"
            )
            PythonActivity.mActivity.getWindow().addFlags(
                WindowManager_LayoutParams.FLAG_KEEP_SCREEN_ON
            )
        except Exception:
            pass

    def update_ui(self, msg):
        Clock.schedule_once(lambda dt: setattr(self.status_label, "text", msg))

    def send_cmd(self, in_s, out_s, cmd, wait=0.025, timeout=0.4):
        out_s.write((cmd + "\r").encode("ascii"))
        out_s.flush()
        time.sleep(wait)

        buf = bytearray()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            avail = in_s.available()
            if avail > 0:
                for _ in range(avail):
                    b = in_s.read()
                    if b == -1:
                        break
                    buf.append(b & 0xFF)
                if b">" in buf:
                    break
            else:
                time.sleep(0.003)

        return buf.decode("ascii", errors="ignore").replace(" ", "").replace("\r", "\n")

    def extract_all_pids(self, raw_blob, store):
        for pid_hex, val_hex in re.findall(r"61([0-9A-Fa-f]{2})([0-9A-Fa-f]{4})", raw_blob):
            try:
                store[pid_hex.upper()] = int(val_hex, 16)
            except ValueError:
                pass

    def log_loop(self):
        sock = None
        in_s = None
        out_s = None
        csv_path = None
        try:
            BluetoothAdapter = autoclass("android.bluetooth.BluetoothAdapter")
            UUID = autoclass("java.util.UUID")
            Integer = autoclass("java.lang.Integer")
            dev = BluetoothAdapter.getDefaultAdapter().getRemoteDevice(MAC_ADDRESS)

            try:
                sock = dev.createInsecureRfcommSocketToServiceRecord(
                    UUID.fromString(SPP_UUID)
                )
                sock.connect()
            except Exception:
                m = dev.getClass().getMethod("createRfcommSocket", [Integer.TYPE])
                sock = m.invoke(dev,)
                sock.connect()

            in_s = sock.getInputStream()
            out_s = sock.getOutputStream()

            self.update_ui("Connected! Initializing Marelli 7SM (7E0)...")
            for cmd, d in [
                ("ATZ", 0.6),
                ("ATE0", 0.1),
                ("ATL0", 0.1),
                ("ATS0", 0.1),
                ("ATH0", 0.1),
                ("ATSP6", 0.1),
                ("ATCAF0", 0.1),
                ("ATSH7E0", 0.1),
                ("ATCRA7E8", 0.1),
                ("ATAT2", 0.1),
                ("ATST14", 0.1),
                ("021001", 0.2),
            ]:
                self.send_cmd(in_s, out_s, cmd, wait=d, timeout=1.0)

            time.sleep(0.1)
            while in_s.available() > 0:
                in_s.read()

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            script_dir = os.path.dirname(os.path.abspath(__file__))
            csv_path = os.path.join(script_dir, f"hypermotard_fastlog_{ts}.csv")

            headers = [
                "Time_s",
                "RPM",
                "Speed_kmh",
                "TPS_pct",
                "Twistgrip_pct",
                "MAP44_raw",
                "STFT1_pct",
                "STFT2_pct",
                "PID57_raw",
                "PID58_raw",
                "PID4A_x0.1",
                "OilTemp_C",
                "Dist_km",
                "EstRange_km",
                "SlowPID",
            ]

            start_t = time.monotonic()
            prev_t = start_t
            cycle = 0
            oil_temp = ""
            dist_km = 0.0
            latest = {}

            raw_path = csv_path.replace(".csv", "_raw.csv")
            with open(csv_path, "w", newline="", encoding="utf-8") as f, open(
                raw_path, "w", newline="", encoding="utf-8"
            ) as rf:
                w = csv.writer(f)
                w.writerow(headers)
                rw = csv.writer(rf)
                rw.writerow(["Time_s", "Cycle", "Cmd", "Reply"])

                while self.running:
                    if cycle % 15 == 0:
                        self.send_cmd(in_s, out_s, "021001", wait=0.03)

                    poll_pids = FAST_PIDS + (SLOW_PIDS[cycle % len(SLOW_PIDS)],)
                    if DIAG_PIDS and cycle % DIAG_EVERY == 0:
                        poll_pids += (DIAG_PIDS[(cycle // DIAG_EVERY) % len(DIAG_PIDS)],)

                    vals = {}
                    raw_blob = ""
                    raw_rows = []
                    for pid in poll_pids:
                        reply = self.send_cmd(in_s, out_s, f"0221{pid}", wait=0.005)
                        raw_blob += "\n" + reply
                        raw_rows.append(
                            (round(time.monotonic() - start_t, 3), f"0221{pid}", reply)
                        )

                    if cycle % 40 == 0:
                        for pid in SLOW40_PIDS:
                            reply = self.send_cmd(in_s, out_s, f"0221{pid}", wait=0.005)
                            raw_blob += "\n" + reply
                            raw_rows.append(
                                (round(time.monotonic() - start_t, 3), f"0221{pid}", reply)
                            )

                    self.extract_all_pids(raw_blob, vals)
                    latest.update(vals)

                    if "34" in latest:
                        oil_temp = latest["34"] - 40

                    now_m = time.monotonic()
                    dt = min(max(now_m - prev_t, 0.0), 5.0)
                    prev_t = now_m
                    t_now = round(now_m - start_t, 3)

                    rpm = latest.get("30", "")
                    spd = latest.get("79", "")
                    if isinstance(spd, int):
                        dist_km += (spd / 3.6) * dt / 1000.0

                    fuel_used_est = (dist_km / 100.0) * DEFAULT_L_PER_100KM
                    est_range_km = round(max(0.0, (TANK_CAPACITY_L - fuel_used_est) / DEFAULT_L_PER_100KM * 100.0), 1)

                    tps = round(latest["3C"] / 10.0, 1) if "3C" in latest else ""
                    aps = round(latest["3B"] / 10.0, 1) if "3B" in latest else ""
                    map44 = latest.get("44", "")
                    stft1 = (
                        round((latest["59"] - 40000) / 400.0, 2) if "59" in latest else ""
                    )
                    stft2 = (
                        round((latest["5A"] - 40000) / 400.0, 2) if "5A" in latest else ""
                    )
                    o2_1 = latest.get("57", "")
                    o2_2 = latest.get("58", "")
                    adv = round(latest["4A"] / 10.0, 1) if "4A" in latest else ""
                    slow_pid = SLOW_PIDS[cycle % len(SLOW_PIDS)]

                    w.writerow(
                        [t_now, rpm, spd, tps, aps, map44, stft1, stft2, o2_1, o2_2,
                         adv, oil_temp, round(dist_km, 3), est_range_km, slow_pid]
                    )
                    f.flush()

                    if LOG_RAW:
                        for t_req, cmd, reply in raw_rows:
                            rw.writerow(
                                [t_req, cycle, cmd, reply.strip().replace("\n", "|")]
                            )
                        rf.flush()

                    if cycle % 3 == 0:
                        hz = round(cycle / t_now, 1) if t_now > 0.5 else 0.0
                        self.update_ui(
                            f"FAST LOGGING ({hz} Hz | {t_now:.1f}s)\n"
                            f"RPM: {rpm}   |   Speed: {spd} km/h\n"
                            f"TPS: {tps}%   |   Grip: {aps}%\n"
                            f"MAP44: {map44}   |   Oil: {oil_temp}°C\n"
                            f"Trim1: {stft1}%   |   Trim2: {stft2}%\n"
                            f"O2-1: {o2_1}   |   O2-2: {o2_2}\n"
                            f"Spark: {adv} deg   |   Range~: {est_range_km} km\n"
                            f"File: hypermotard_fastlog_{ts}.csv"
                        )
                    cycle += 1

        except Exception as e:
            self.update_ui(f"Error:\n{e}")
        finally:
            if in_s and out_s:
                try:
                    self.send_cmd(in_s, out_s, "0120", wait=0.05)
                    self.send_cmd(in_s, out_s, "ATPC", wait=0.05)
                except Exception:
                    pass
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass

    def on_stop(self):
        self.running = False


if __name__ == "__main__":
    DucatiFastLoggerApp().run()
