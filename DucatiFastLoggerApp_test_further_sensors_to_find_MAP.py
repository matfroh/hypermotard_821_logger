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

# Polled on every row (fresh each cycle)
FAST_PIDS = ("30", "79", "3C")  # RPM, Speed, TPS
# Rotated: one of these is queried per row, so each is refreshed every len() rows
SLOW_PIDS = ("3B", "3D", "44", "59")  # Twistgrip, PID3D (not confirmed MAP), Inj1, STFT1

# Diagnostic / candidate channels (identify which PID is really MAP / ambient pressure).
# One of these is polled every DIAG_EVERY rows, rotating, so each is refreshed every
# len(DIAG_PIDS) * DIAG_EVERY rows. Set DIAG_PIDS = () to switch this off completely.
#   38 : ambient pressure (valid ~96 kPa at closed throttle; ~10.4 placeholder otherwise)
#   3F : twin of PID 3D
#   40 : one of four near-identical channels 40-43 that rise steeply with throttle
#   5B : pressure-like scale (reads ~86.0 key-on, rises to ~100 while running)
DIAG_PIDS = ("38", "3F", "40", "5B")
DIAG_EVERY = 2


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
        # Finds every '61 <2-hex-PID> <4-hex-VALUE>' anywhere in the stream
        # Eliminates off-by-one shift issues completely!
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
                ("ATAT2", 0.1),  # aggressive adaptive timing (tested: ~13% faster)
                ("021001", 0.2),
            ]:
                self.send_cmd(in_s, out_s, cmd, wait=d, timeout=1.0)

            # Flush any trailing init bytes cleanly
            time.sleep(0.1)
            while in_s.available() > 0:
                in_s.read()

            # Save CSV in the exact same folder as this Python script
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            script_dir = os.path.dirname(os.path.abspath(__file__))
            csv_path = os.path.join(script_dir, f"hypermotard_fastlog_{ts}.csv")

            headers = [
                "Time_s",
                "RPM",
                "Speed_kmh",
                "TPS_pct",
                "Twistgrip_pct",
                "PID3D_x0.1",
                "Inj1_ms",
                "STFT1_pct",
                "OilTemp_C",
                "PID38_x0.1",
                "PID3F_x0.1",
                "PID40_raw",
                "PID5B_x0.1",
            ]

            start_t = time.monotonic()
            cycle = 0
            oil_temp = ""
            latest = {}  # last known value per PID (held between refreshes)

            with open(csv_path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(headers)

                while self.running:
                    if cycle % 15 == 0:
                        self.send_cmd(in_s, out_s, "021001", wait=0.03)

                    # Fast PIDs every row + one rotating slow PID
                    poll_pids = FAST_PIDS + (SLOW_PIDS[cycle % len(SLOW_PIDS)],)
                    if DIAG_PIDS and cycle % DIAG_EVERY == 0:
                        poll_pids += (DIAG_PIDS[(cycle // DIAG_EVERY) % len(DIAG_PIDS)],)

                    vals = {}
                    raw_blob = ""
                    for pid in poll_pids:
                        raw_blob += "\n" + self.send_cmd(
                            in_s, out_s, f"0221{pid}", wait=0.005
                        )

                    if cycle % 40 == 0:
                        raw_blob += "\n" + self.send_cmd(
                            in_s, out_s, "022134", wait=0.005
                        )

                    # Self-aligning regex parser maps every 61XXYYYY reply to its exact PID
                    self.extract_all_pids(raw_blob, vals)
                    latest.update(vals)

                    if "34" in latest:
                        oil_temp = latest["34"] - 40

                    t_now = round(time.monotonic() - start_t, 3)
                    # RPM, Speed, TPS are fresh every row; the rest are held values
                    rpm = latest.get("30", "")
                    spd = latest.get("79", "")
                    tps = round(latest["3C"] / 10.0, 1) if "3C" in latest else ""
                    aps = round(latest["3B"] / 10.0, 1) if "3B" in latest else ""
                    # PID 3D: raw/10. NOT confirmed to be MAP (reads ~85 kPa key-on and
                    # falls with throttle), so it is logged under a neutral name.
                    map1 = round(latest["3D"] / 10.0, 1) if "3D" in latest else ""
                    inj1 = round(latest["44"] / 100.0, 2) if "44" in latest else ""
                    stft1 = (
                        round((latest["59"] - 40000) / 400.0, 2)
                        if "59" in latest else ""
                    )

                    # Candidate channels: held values, logged under neutral names.
                    # PID38 reads ~96 kPa (valid) only at closed throttle, ~10.4 otherwise.
                    p38 = round(latest["38"] / 10.0, 1) if "38" in latest else ""
                    p3f = round(latest["3F"] / 10.0, 1) if "3F" in latest else ""
                    p40 = latest.get("40", "")
                    p5b = round(latest["5B"] / 10.0, 1) if "5B" in latest else ""

                    w.writerow(
                        [t_now, rpm, spd, tps, aps, map1, inj1, stft1, oil_temp,
                         p38, p3f, p40, p5b]
                    )
                    f.flush()

                    if cycle % 3 == 0:
                        hz = round(cycle / t_now, 1) if t_now > 0.5 else 0.0
                        self.update_ui(
                            f"FAST LOGGING ({hz} Hz | {t_now:.1f}s)\n"
                            f"Folder: {script_dir}\n\n"
                            f"RPM: {rpm}   |   Speed: {spd} km/h\n"
                            f"TPS: {tps}%   |   Grip: {aps}%\n"
                            f"P3D: {map1}   |   Inj: {inj1} ms\n"
                            f"Closed-Loop Trim: {stft1}%   |   Oil: {oil_temp}°C\n"
                            f"P38: {p38}   |   P3F: {p3f}\n"
                            f"P40: {p40}   |   P5B: {p5b}\n\n"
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
