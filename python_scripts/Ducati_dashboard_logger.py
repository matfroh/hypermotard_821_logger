import csv
import math
import os
import re
import threading
import time
from datetime import datetime

from jnius import autoclass
from kivy.app import App
from kivy.clock import Clock
from kivy.graphics import Color, Ellipse, Line, PopMatrix, PushMatrix, Rectangle, Rotate
from kivy.properties import NumericProperty, StringProperty
from kivy.uix.floatlayout import FloatLayout
from kivy.uix.label import Label
from kivy.uix.widget import Widget

MAC_ADDRESS = "00:1D:A5:09:04:4D"
SPP_UUID = "00001101-0000-1000-8000-00805F9B34FB"

# Polled on every row (fresh each cycle)
FAST_PIDS = ("30", "79", "3C")  # RPM, Speed, TPS
# Rotated: one of these is queried per row, so each is refreshed every len() rows
#   3B : twistgrip %          44 : injector-related value (NOT confirmed as ms, ignores the trims)
#   59 : short-term trim 1    5A : short-term trim 2 (same scaling as 59)
#   57 : O2 sensor 1 (narrowband-like, bimodal ~0-200 / 600-900, probably mV)
#   58 : O2 sensor 2
SLOW_PIDS = ("3B", "44", "59", "5A", "57", "58")

# Polled together every 40 rows: 34 = oil temp, 38 = ambient/baro in mbar
# (reads ~968 at closed throttle, a ~104 placeholder when the grip is open -> filter > 500)
SLOW40_PIDS = ("34", "38")

# Optional candidate/diagnostic channels (only in the raw log). One is polled every
# DIAG_EVERY rows, rotating. Off by default; e.g. DIAG_PIDS = ("40", "5B") to probe again.
DIAG_PIDS = ()
DIAG_EVERY = 2

# Raw logging: every request/reply is also written verbatim to a second CSV
# (<main name>_raw.csv: time, cycle, command, raw reply). Use it to check scaling,
# byte order, reply length and NO DATA / negative responses without trusting the parser.
LOG_RAW = True


class TempIconWidget(Widget):
    """Vectorial engine/oil temperature icon (thin lines, no image file)."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.bind(pos=self._redraw, size=self._redraw)

    def _redraw(self, *_args):
        self.canvas.clear()
        if self.width <= 4 or self.height <= 4:
            return

        x0, y0 = self.pos
        w, h = self.width, self.height
        cx = x0 + w * 0.42

        stem_bottom = y0 + h * 0.45
        stem_top = y0 + h * 0.88
        bulb_r = min(w, h) * 0.11
        bulb_y = y0 + h * 0.37

        wave_y1 = y0 + h * 0.16
        wave_y2 = y0 + h * 0.06
        amp = h * 0.03

        with self.canvas:
            Color(0.9, 0.92, 0.95, 1.0)
            # Much thinner lines than before
            lw = max(1.0, min(w, h) * 0.035)
            thin_lw = max(1.0, lw * 0.75)

            # Vertical thermometer stem
            Line(points=[cx, stem_bottom, cx, stem_top], width=lw)

            # Scale ticks on stem
            for frac in (0.58, 0.70, 0.82):
                ty = y0 + h * frac
                Line(points=[cx, ty, cx + w * 0.09, ty], width=thin_lw)

            # Bulb outline
            Line(circle=(cx, bulb_y, bulb_r), width=lw)

            # Wavy lines below bulb
            for wy in (wave_y1, wave_y2):
                Line(
                    points=[
                        x0 + w * 0.12, wy,
                        x0 + w * 0.28, wy + amp,
                        x0 + w * 0.44, wy - amp,
                        x0 + w * 0.60, wy + amp,
                        x0 + w * 0.76, wy - amp,
                        x0 + w * 0.88, wy,
                    ],
                    width=thin_lw,
                )


class RpmGaugeWidget(Widget):
    """Vectorial tachometer (1 at 6:00 -> 12 at 3:00), red RPM marker, orange flash >= 9, italic gear."""

    rpm_x1000 = NumericProperty(0.0)
    gear = StringProperty("N")  # "N" (green) or "1".."6" (white)
    flash_orange = NumericProperty(0)  # 1 when flashing orange, 0 otherwise

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._tick_labels = []
        self._gear_label = Label(
            text="N",
            halign="center",
            valign="middle",
            bold=True,
            italic=False,
        )
        self.add_widget(self._gear_label)

        for n in range(1, 13):
            lbl = Label(
                text=str(n),
                bold=True,
                italic=True,
                halign="center",
                valign="middle",
            )
            self._tick_labels.append((n, lbl))
            self.add_widget(lbl)

        self.bind(
            pos=self._redraw,
            size=self._redraw,
            rpm_x1000=self._redraw,
            gear=self._redraw,
            flash_orange=self._redraw,
        )
        Clock.schedule_interval(self._update_flash, 0.14)

    def _update_flash(self, _dt):
        if self.rpm_x1000 >= 9.0:
            self.flash_orange = 1 if self.flash_orange == 0 else 0
        else:
            if self.flash_orange != 0:
                self.flash_orange = 0

    def _rpm_to_angle_deg(self, val):
        """
        Map RPM (x1000) in standard trig degrees (0=right/3:00, 90=top/12:00, -90=bottom/6:00):
        1 is at 6:00 (-90 deg), going clockwise through 9:00 (180 deg) and 12:00 (90 deg)
        to 12 at 3:00 (0 deg). Values < 1 extend slightly counter-clockwise below 6:00.
        """
        clamped = max(0.0, min(12.0, float(val)))
        # 1 -> -90 deg, 12 -> 0 deg clockwise:
        # Clockwise from -90 deg to 0 deg is 270 deg (9:00 = -180/180, 12:00 = 90)
        # Specifically: at 1 -> -90; at 4 -> -180; at 7 -> 90; at 10 -> 0; at 12 -> -90?
        # Wait: 6:00 is -90 deg. Clockwise to 3:00 (0 deg) is +270 deg in standard trig angles!
        # Let's verify:
        #   -90 + 0 = -90 (6:00)
        #   -90 + 90 = 0 (3:00) -> if 11 ticks from 1 to 12:
        #   step per unit (1 -> 12 is 11 intervals) = 270 / 11 = 24.545 deg clockwise:
        #   1  -> -90.0 deg (6:00)
        #   12 -> -90.0 + 11 * (270.0 / 11.0) = +180.0 deg (9:00).
        # Let's check exact clockwise from -90 deg (6:00) to 0 deg (3:00):
        # Going clockwise from 6:00 (-90) -> 9:00 (180) -> 12:00 (90) -> 3:00 (0) is 270 deg total.
        # Formula in trig degrees: angle = -90.0 + ((clamped - 1.0) / 11.0) * 270.0
        # Let's test values:
        #   val = 1.0  -> -90 deg (6:00, bottom)
        #   val = 4.75 -> -90 + (3.75/11)*270 = +2.045 deg... wait: -90 + 92.045 = +2.045 deg?
        # Careful: in math coordinates (x = cos(a), y = sin(a)):
        #   a = -90 deg -> (0, -1) = 6:00 (bottom)
        #   a = -180 deg (or +180 deg) -> (-1, 0) = 9:00 (left)
        #   a = +90 deg -> (0, 1) = 12:00 (top)
        #   a = 0 deg -> (1, 0) = 3:00 (right)
        # Moving CLOCKWISE from 6:00 (-90 deg) to 3:00 (0 deg) DECREASES the angle:
        #   -90 -> -180 (-90 deg) -> -270 (+90 deg) -> -360 (0 deg): total change = -270 deg!
        return -90.0 - ((clamped - 1.0) / 11.0) * 270.0

    def _arc_points(self, cx, cy, r, start_rpm, end_rpm, segments=24):
        pts = []
        for i in range(segments + 1):
            frac = i / float(segments)
            rpm_val = start_rpm + (end_rpm - start_rpm) * frac
            ang = math.radians(self._rpm_to_angle_deg(rpm_val))
            pts.extend([cx + math.cos(ang) * r, cy + math.sin(ang) * r])
        return pts

    def _redraw(self, *_args):
        self.canvas.before.clear()
        self.canvas.after.clear()

        if self.width <= 10 or self.height <= 10:
            return

        cx, cy = self.center
        radius = min(self.width, self.height) * 0.42
        inner_r = radius * 0.84
        num_r = radius * 0.67

        # Gear label ("N" in green, "1"-"6" in white), always italic
        g = str(self.gear).strip().upper() if self.gear else "N"
        if g in ("1", "2", "3", "4", "5", "6"):
            self._gear_label.text = g
            self._gear_label.color = (1, 1, 1, 1)
        else:
            self._gear_label.text = "N"
            self._gear_label.color = (0.15, 0.85, 0.25, 1)

        self._gear_label.italic = False
        self._gear_label.font_size = radius * 0.52
        self._gear_label.size = (radius * 0.9, radius * 0.9)
        self._gear_label.pos = (cx - radius * 0.45, cy - radius * 0.45)

        # Number labels 1..12 (25% bigger + italic)
        for n, lbl in self._tick_labels:
            ang = math.radians(self._rpm_to_angle_deg(n))
            lx = cx + math.cos(ang) * num_r
            ly = cy + math.sin(ang) * num_r
            lbl.italic = True
            lbl.font_size = max(15, radius * 0.14 * 1.25)
            lbl.size = (radius * 0.32, radius * 0.32)
            lbl.pos = (lx - lbl.width / 2.0, ly - lbl.height / 2.0)
            lbl.color = (1, 0.25, 0.2, 1) if n >= 10 else (0.95, 0.95, 0.95, 1)

        with self.canvas.before:
            # Main circle: flashes bright orange when rpm_x1000 >= 9
            if self.flash_orange:
                Color(1.0, 0.45, 0.0, 1.0)
                ring_width = max(4.0, radius * 0.045)
            else:
                Color(0.75, 0.78, 0.82, 0.85)
                ring_width = max(2.0, radius * 0.02)

            Line(circle=(cx, cy, radius), width=ring_width)

            # Redline arc aligned strictly to 10 .. 12
            Color(0.95, 0.15, 0.15, 1.0)
            Line(
                points=self._arc_points(cx, cy, radius * 0.94, 10.0, 12.0, segments=20),
                width=max(3.0, radius * 0.03),
            )

            # Fixed graduation ticks (1 to 12, every 0.5)
            steps = 22
            for i in range(steps + 1):
                val = 1.0 + i * 0.5
                ang = math.radians(self._rpm_to_angle_deg(val))
                is_major = (i % 2 == 0)
                t_start = radius * (0.85 if is_major else 0.90)
                t_end = radius * 0.98
                if val >= 10.0:
                    Color(1.0, 0.2, 0.2, 1.0)
                else:
                    Color(0.9, 0.9, 0.9, 0.9)
                Line(
                    points=[
                        cx + math.cos(ang) * t_start,
                        cy + math.sin(ang) * t_start,
                        cx + math.cos(ang) * t_end,
                        cy + math.sin(ang) * t_end,
                    ],
                    width=max(2.0, radius * 0.02) if is_major else max(1.2, radius * 0.012),
                )

            # Inner subtle ring
            Color(0.25, 0.28, 0.32, 0.7)
            Line(circle=(cx, cy, inner_r), width=1.5)

        # Red RPM marker rotated around gauge center
        marker_angle = self._rpm_to_angle_deg(self.rpm_x1000) - 90.0
        with self.canvas.after:
            PushMatrix()
            Rotate(angle=marker_angle, origin=(cx, cy))
            Color(1.0, 0.12, 0.12, 1.0)
            Line(
                points=[cx, cy + radius * 0.80, cx, cy + radius * 1.04],
                width=max(3.0, radius * 0.032),
            )
            marker_r = max(5.0, radius * 0.055)
            Ellipse(
                pos=(cx - marker_r, cy + radius * 0.98 - marker_r),
                size=(marker_r * 2, marker_r * 2),
            )
            PopMatrix()


class DashboardRoot(FloatLayout):
    """Full-black dashboard layout with left speed, bottom-right oil temp, right RPM gauge, and bottom-left log."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        # Pure black full-screen background (no grey oval)
        with self.canvas.before:
            Color(0.0, 0.0, 0.0, 1.0)
            self._bg = Rectangle(pos=self.pos, size=self.size)
        self.bind(pos=self._sync_bg, size=self._sync_bg)

        # Top-left placeholder
        self.placeholder_top = Label(
            text="[PLACEHOLDER TOP / MODE]",
            font_size="12sp",
            color=(0.55, 0.58, 0.62, 1),
            size_hint=(0.42, 0.12),
            pos_hint={"x": 0.06, "top": 0.94},
            halign="left",
            valign="middle",
        )
        self.placeholder_top.bind(size=self._sync_text_size)
        self.add_widget(self.placeholder_top)

        # Speed value (double size: 144sp) in km/h
        self.speed_label = Label(
            text="0",
            font_size="144sp",
            bold=True,
            color=(1, 1, 1, 1),
            size_hint=(0.30, 0.38),
            pos_hint={"x": 0.06, "center_y": 0.56},
            halign="right",
            valign="middle",
        )
        self.speed_label.bind(size=self._sync_text_size)
        self.add_widget(self.speed_label)

        self.unit_label = Label(
            text="km/h",
            font_size="20sp",
            bold=True,
            color=(0.75, 0.78, 0.82, 1),
            size_hint=(0.14, 0.15),
            pos_hint={"x": 0.37, "center_y": 0.50},
            halign="left",
            valign="middle",
        )
        self.unit_label.bind(size=self._sync_text_size)
        self.add_widget(self.unit_label)

        # Small bottom-left status / remaining logger readout
        self.status_label = Label(
            text="Starting Fast Logger (7E0)...\nEnsure key & kill-switch are ON.",
            font_size="10sp",
            color=(0.72, 0.76, 0.80, 1),
            size_hint=(0.44, 0.28),
            pos_hint={"x": 0.06, "y": 0.02},
            halign="left",
            valign="bottom",
        )
        self.status_label.bind(size=self._sync_text_size)
        self.add_widget(self.status_label)

        # Right vectorial RPM gauge (padded inward for S7 Edge curved right edge)
        self.rpm_gauge = RpmGaugeWidget(
            size_hint=(0.46, 0.82),
            pos_hint={"right": 0.94, "center_y": 0.50},
        )
        self.add_widget(self.rpm_gauge)

        # Bottom-right oil temperature symbol (smaller, thinner lines) + value (doubled size: 28sp)
        self.temp_icon = TempIconWidget(
            size_hint=(0.042, 0.095),
            pos_hint={"right": 0.80, "y": 0.03},
        )
        self.add_widget(self.temp_icon)

        self.temp_value_label = Label(
            text="-- °C",
            font_size="28sp",
            bold=True,
            color=(0.9, 0.92, 0.95, 1),
            size_hint=(0.15, 0.11),
            pos_hint={"right": 0.94, "y": 0.025},
            halign="left",
            valign="middle",
        )
        self.temp_value_label.bind(size=self._sync_text_size)
        self.add_widget(self.temp_value_label)

    def _sync_bg(self, *_args):
        self._bg.pos = self.pos
        self._bg.size = self.size

    def _sync_text_size(self, instance, value):
        instance.text_size = value


class DucatiFastLoggerApp(App):
    def build(self):
        self.root_ui = DashboardRoot()
        self.status_label = self.root_ui.status_label
        self.running = True
        threading.Thread(target=self.log_loop, daemon=True).start()
        return self.root_ui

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

    def update_dashboard_values(self, rpm_raw, spd_raw, gear="N", temp_val=""):
        def _apply(_dt):
            spd_str = "0" if spd_raw in ("", None) else str(spd_raw)
            self.root_ui.speed_label.text = spd_str

            rpm_val = 0.0
            if rpm_raw not in ("", None):
                try:
                    num = float(rpm_raw)
                    rpm_val = num / 1000.0 if num > 100.0 else num
                except (ValueError, TypeError):
                    rpm_val = 0.0

            self.root_ui.rpm_gauge.rpm_x1000 = rpm_val
            self.root_ui.rpm_gauge.gear = gear

            if temp_val not in ("", None):
                self.root_ui.temp_value_label.text = f"{temp_val} °C"

        Clock.schedule_once(_apply)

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
                ("ATST14", 0.1),  # reply timeout 20 x 4 ms = 80 ms (default 200 ms): slow requests 17.5 % -> 2.0 %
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
                "PID44_x0.01",
                "STFT1_pct",
                "STFT2_pct",
                "PID57_raw",
                "PID58_raw",
                "OilTemp_C",
                "Baro38_mbar",
                "SlowPID",  # the rotating PID polled on THIS row (its value is fresh now)
            ]

            start_t = time.monotonic()
            cycle = 0
            oil_temp = ""
            latest = {}  # last known value per PID (held between refreshes)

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

                    # Fast PIDs every row + one rotating slow PID
                    poll_pids = FAST_PIDS + (SLOW_PIDS[cycle % len(SLOW_PIDS)],)
                    if DIAG_PIDS and cycle % DIAG_EVERY == 0:
                        poll_pids += (DIAG_PIDS[(cycle // DIAG_EVERY) % len(DIAG_PIDS)],)

                    vals = {}
                    raw_blob = ""
                    raw_rows = []  # (time, command, verbatim reply) for the raw log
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

                    # Self-aligning regex parser maps every 61XXYYYY reply to its exact PID
                    self.extract_all_pids(raw_blob, vals)
                    latest.update(vals)

                    if "34" in latest:
                        oil_temp = latest["34"] - 40

                    t_now = round(time.monotonic() - start_t, 3)
                    # RPM, Speed, TPS are fresh every row; the others are held values
                    # (fresh only on the row where SlowPID matches, see the raw log too)
                    rpm = latest.get("30", "")
                    spd = latest.get("79", "")
                    tps = round(latest["3C"] / 10.0, 1) if "3C" in latest else ""
                    aps = round(latest["3B"] / 10.0, 1) if "3B" in latest else ""
                    inj1 = round(latest["44"] / 100.0, 2) if "44" in latest else ""
                    stft1 = (
                        round((latest["59"] - 40000) / 400.0, 2) if "59" in latest else ""
                    )
                    stft2 = (
                        round((latest["5A"] - 40000) / 400.0, 2) if "5A" in latest else ""
                    )
                    o2_1 = latest.get("57", "")
                    o2_2 = latest.get("58", "")
                    baro = latest.get("38", "")
                    slow_pid = SLOW_PIDS[cycle % len(SLOW_PIDS)]

                    w.writerow(
                        [t_now, rpm, spd, tps, aps, inj1, stft1, stft2, o2_1, o2_2,
                         oil_temp, baro, slow_pid]
                    )
                    f.flush()

                    if LOG_RAW:
                        for t_req, cmd, reply in raw_rows:
                            rw.writerow(
                                [t_req, cycle, cmd, reply.strip().replace("\n", "|")]
                            )
                        rf.flush()

                    self.update_dashboard_values(rpm, spd, gear="N", temp_val=oil_temp)

                    if cycle % 3 == 0:
                        hz = round(cycle / t_now, 1) if t_now > 0.5 else 0.0
                        self.update_ui(
                            f"FAST LOGGING ({hz} Hz | {t_now:.1f}s)\n"
                            f"Folder: {script_dir}\n\n"
                            f"RPM: {rpm}   |   Speed: {spd} km/h\n"
                            f"TPS: {tps}%   |   Grip: {aps}%\n"
                            f"Inj*: {inj1}   |   Oil: {oil_temp}°C\n"
                            f"Trim1: {stft1}%   |   Trim2: {stft2}%\n"
                            f"O2-1: {o2_1}   |   O2-2: {o2_2}\n"
                            f"Baro: {baro} mbar\n\n"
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
