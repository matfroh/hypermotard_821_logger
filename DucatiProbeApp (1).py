"""
Ducati Hypermotard 821 (Marelli 7SM, 7E0/7E8) probe  -  READ-ONLY, bike stationary.

Phase 0  a few read-only extra requests (standard OBD-II mode 01, UDS read DID).
Phase 1  frame census: every service 0x21 local identifier 0x01..0xFE, raw reply kept.
         Each reply is classified: single16 / single_other / multi / nrc / none / other.
         Multi-frame replies are reassembled with a manual ISO-TP flow-control frame
         (the adapter runs with ATCAF0, so it does not do this itself).
Phase 2  capture: while you follow the on-screen stages (key on, idle, throttle blips in
         neutral, engine off) the script reads RPM, TPS, baro and every block-type PID
         found in phase 1, and stores the complete payloads for offline analysis
         (probe_analysis.py).

Files written next to this script:
  hypermotard_probe_census_<ts>.csv   one row per identifier tried
  hypermotard_probe_capture_<ts>.csv  Time_s,Row,Stage,PID,Class,DataHex
  hypermotard_probe_summary_<ts>.txt  short text summary
"""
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

# ---------------------------------------------------------------- what to probe
PID_FIRST, PID_LAST = 0x01, 0xFE        # service 0x21 local identifiers
REFERENCE_PIDS = ("30", "3C", "38")     # RPM, TPS, baro (single frame), polled every row
MAX_BLOCK_PIDS = 12                     # cap on block-type PIDs polled during capture

# Read-only extras. The PCI (length) byte is included because the adapter runs ATCAF0.
EXTRA_PROBES = (
    ("OBD_0100", "020100"),     # OBD-II: supported PIDs 01-20
    ("OBD_010C", "02010C"),     # OBD-II: RPM (sanity check that mode 01 works at all)
    ("OBD_010B", "02010B"),     # OBD-II: intake manifold pressure, 1 byte kPa
    ("OBD_0133", "020133"),     # OBD-II: barometric pressure, 1 byte kPa
    ("UDS_22F190", "0322F190"), # UDS: read data identifier F190
)

# Capture stages: (name, seconds, text shown on screen). Change the times if you like.
STAGES = (
    ("KEY_ON_ENGINE_OFF", 25, "Key ON, engine OFF.\nDon't touch anything."),
    ("START_ENGINE", 20, "START THE ENGINE NOW (neutral, side stand).\nGrace period."),
    ("IDLE", 40, "Idle in NEUTRAL.\nDo not touch the throttle."),
    ("BLIPS", 50, "In NEUTRAL: ~3000 rpm for 5 s, release,\nrepeat. Short and gentle."),
    ("IDLE_AGAIN", 25, "Release the throttle, let it idle."),
    ("ENGINE_OFF_END", 20, "Switch the engine OFF, key stays ON.\nWait."),
)
PREP_SECONDS = 10                       # countdown before the capture starts
KEEPALIVE_EVERY_S = 3.0


def parse_frames(text):
    """Return the CAN data frames (hex strings, spaces already removed) found in a reply."""
    frames = []
    for line in text.replace(">", "\n").split("\n"):
        line = line.strip().upper()
        if len(line) >= 2 and len(line) % 2 == 0 and re.fullmatch(r"[0-9A-F]+", line):
            frames.append(line)
    return frames


class DucatiProbeApp(App):
    def build(self):
        self.status_label = Label(
            text="Starting probe (7E0)...\nKey ON, engine OFF, bike stationary.",
            font_size="16sp",
            halign="center",
        )
        self.running = True
        self.stage_name = ""
        threading.Thread(target=self.probe_loop, daemon=True).start()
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

    def send_cmd(self, in_s, out_s, cmd, wait=0.01, timeout=0.5):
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

    # ------------------------------------------------------------ frame handling
    def read_service21(self, in_s, out_s, pid_hex):
        """Send 21 <pid>; return (class, nrc, data_hex, total_bytes, raw)."""
        text = self.send_cmd(in_s, out_s, f"0221{pid_hex}")
        frames = parse_frames(text)
        raw = "|".join(frames) if frames else text.strip().replace("\n", "|")
        if not frames:
            return "none", "", "", 0, raw

        first = frames[0]
        pci = int(first[0:2], 16)
        kind = pci >> 4

        if kind == 0:                                   # single frame
            n = pci & 0x0F
            payload = first[2:2 + 2 * n]
            if payload.startswith("7F21") and len(payload) >= 6:
                return "nrc", payload[4:6], "", n, raw
            if payload.startswith("61" + pid_hex):
                data = payload[4:]
                cls = "single16" if len(data) == 4 else "single_other"
                return cls, "", data, n, raw
            return "other", "", payload, n, raw

        if kind == 1 and len(first) >= 4:               # first frame of a multi-frame reply
            total = ((pci & 0x0F) << 8) | int(first[2:4], 16)
            payload = first[4:]
            if not payload.startswith("61" + pid_hex):
                return "other", "", payload, total, raw
            # Flow control: continue, block size 0 (send everything), no delay
            fc = self.send_cmd(in_s, out_s, "300000", wait=0.005, timeout=0.6)
            extra = parse_frames(fc)
            raw += "|FC>" + "|".join(extra)
            for fr in extra:
                if fr[0] == "2":                        # consecutive frame 2n
                    payload += fr[2:]
            payload = payload[: total * 2]
            cls = "multi" if len(payload) >= total * 2 else "multi_incomplete"
            return cls, "", payload[4:], total, raw

        return "other", "", first, 0, raw

    # ------------------------------------------------------------------ main loop
    def probe_loop(self):
        sock = in_s = out_s = None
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

            self.update_ui("Connected! Initializing (7E0, ATCAF0)...")
            for cmd, d in [
                ("ATZ", 0.6), ("ATE0", 0.1), ("ATL0", 0.1), ("ATS0", 0.1),
                ("ATH0", 0.1), ("ATSP6", 0.1), ("ATCAF0", 0.1), ("ATSH7E0", 0.1),
                ("ATCRA7E8", 0.1), ("ATAT2", 0.1), ("ATST14", 0.1), ("021001", 0.2),
            ]:
                self.send_cmd(in_s, out_s, cmd, wait=d, timeout=1.0)
            time.sleep(0.1)
            while in_s.available() > 0:
                in_s.read()

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            here = os.path.dirname(os.path.abspath(__file__))
            census_path = os.path.join(here, f"hypermotard_probe_census_{ts}.csv")
            capture_path = os.path.join(here, f"hypermotard_probe_capture_{ts}.csv")
            summary_path = os.path.join(here, f"hypermotard_probe_summary_{ts}.txt")

            last_keepalive = time.monotonic()

            def keepalive():
                nonlocal last_keepalive
                if time.monotonic() - last_keepalive > KEEPALIVE_EVERY_S:
                    self.send_cmd(in_s, out_s, "021001", wait=0.03)
                    last_keepalive = time.monotonic()

            counts = {}
            block_pids = []
            nrcs = {}

            with open(census_path, "w", newline="", encoding="utf-8") as cf:
                cw = csv.writer(cf)
                cw.writerow(["PID", "Class", "NRC", "TotalBytes", "DataHex", "Raw"])

                # ---- phase 0: read-only extras
                for name, cmd in EXTRA_PROBES:
                    if not self.running:
                        return
                    text = self.send_cmd(in_s, out_s, cmd, wait=0.05, timeout=1.0)
                    frames = parse_frames(text)
                    cw.writerow([name, "extra", "", "", "", "|".join(frames) or text.strip()])
                    cf.flush()
                    self.update_ui(f"Extra probe {name}:\n{'|'.join(frames) or text.strip()!r}")
                    time.sleep(0.6)

                # ---- phase 1: frame census
                for pid_num in range(PID_FIRST, PID_LAST + 1):
                    if not self.running:
                        return
                    keepalive()
                    pid_hex = f"{pid_num:02X}"
                    cls, nrc, data, total, raw = self.read_service21(in_s, out_s, pid_hex)
                    cw.writerow([pid_hex, cls, nrc, total, data, raw])
                    cf.flush()
                    counts[cls] = counts.get(cls, 0) + 1
                    if nrc:
                        nrcs[nrc] = nrcs.get(nrc, 0) + 1
                    if cls in ("multi", "multi_incomplete", "single_other"):
                        block_pids.append(pid_hex)
                    if pid_num % 6 == 0:
                        self.update_ui(
                            f"Census 0x{pid_num:02X} / 0x{PID_LAST:02X}\n"
                            + "  ".join(f"{k}:{v}" for k, v in sorted(counts.items()))
                            + f"\nblocks so far: {', '.join(block_pids) or '-'}"
                        )

            summary = (
                "CENSUS\n"
                + "\n".join(f"  {k}: {v}" for k, v in sorted(counts.items()))
                + f"\nNRC codes seen: {nrcs or '-'}\n"
                + f"Block-type PIDs (multi-frame or not 16-bit): {block_pids or 'none'}\n"
            )
            with open(summary_path, "w", encoding="utf-8") as sf:
                sf.write(summary)
            self.update_ui(summary + "\nCapture starts soon...")
            time.sleep(6)

            if not block_pids:
                self.update_ui(
                    summary
                    + "\nNo multi-frame or non-16-bit identifiers found, so there is"
                    + "\nnothing extra to capture. Files are saved. You can close the app."
                )
                return
            polled_blocks = block_pids[:MAX_BLOCK_PIDS]

            # ---- phase 2: staged capture
            for s in range(PREP_SECONDS, 0, -1):
                if not self.running:
                    return
                keepalive()
                self.update_ui(
                    f"Capture starts in {s} s\nBike stationary, neutral, side stand.\n"
                    f"Blocks to read: {', '.join(polled_blocks)}"
                )
                time.sleep(1)

            start_t = time.monotonic()
            row = 0
            with open(capture_path, "w", newline="", encoding="utf-8") as pf:
                pw = csv.writer(pf)
                pw.writerow(["Time_s", "Row", "Stage", "PID", "Class", "DataHex"])
                for name, seconds, text in STAGES:
                    self.stage_name = name
                    stage_end = time.monotonic() + seconds
                    while self.running and time.monotonic() < stage_end:
                        keepalive()
                        shown = {}
                        for pid_hex in list(REFERENCE_PIDS) + polled_blocks:
                            cls, nrc, data, total, raw = self.read_service21(
                                in_s, out_s, pid_hex
                            )
                            pw.writerow(
                                [round(time.monotonic() - start_t, 3), row, name,
                                 pid_hex, cls, data]
                            )
                            if pid_hex in REFERENCE_PIDS and len(data) >= 4:
                                shown[pid_hex] = int(data[:4], 16)
                        pf.flush()
                        row += 1
                        self.update_ui(
                            f"STAGE: {name}  ({max(0, stage_end - time.monotonic()):.0f} s)\n"
                            f"{text}\n\n"
                            f"RPM {shown.get('30', '?')}   TPS {shown.get('3C', '?')}   "
                            f"baro {shown.get('38', '?')}\nrows: {row}"
                        )
                    if not self.running:
                        return

            self.update_ui(
                summary + f"\nCapture done ({row} rows). Files saved.\nYou can close the app."
            )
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
    DucatiProbeApp().run()
