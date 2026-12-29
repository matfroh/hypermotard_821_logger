import csv
import io
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import datetime

import requests
import urllib3
from kivy.app import App
from kivy.clock import Clock
from kivy.core.image import Image as CoreImage
from kivy.core.text import Label as CoreLabel
from kivy.graphics import (
    Color,
    Ellipse,
    Line,
    PopMatrix,
    PushMatrix,
    Quad,
    Rectangle,
    Rotate,
    RoundedRectangle,
    ScissorPop,
    ScissorPush,
    Triangle,
)
from kivy.properties import BooleanProperty, NumericProperty, StringProperty
from kivy.storage.jsonstore import JsonStore
from kivy.uix.behaviors import ButtonBehavior
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.floatlayout import FloatLayout
from kivy.uix.label import Label
from kivy.uix.modalview import ModalView
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput
from kivy.uix.widget import Widget
from kivy.utils import escape_markup

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

try:
    from jnius import PythonJavaClass, autoclass, cast, java_method
except Exception:
    autoclass = None
    cast = None
    PythonJavaClass = None
    java_method = None

SPP_UUID = "00001101-0000-1000-8000-00805F9B34FB"
NO_ADAPTER_LABEL = "No adapter"

OSRM_MIN_INTERVAL_S = 5.0
LOOKAHEAD_METERS = 66.7
STREET_FADE_RADIUS_METERS = 66.7

# Polled on every cycle, whether logging is enabled or paused
FAST_PIDS = ("30", "79")  # RPM, Speed
LOGGING_FAST_PIDS = ("3C",)  # TPS
# Rotated while logging; one PID is queried per cycle
LOGGING_SLOW_PIDS = ("3B", "59", "5A")  # Twistgrip, STFT1, STFT2
IDLE_SLOW_PIDS = ("31", "89", "81")  # Air temp, clutch, neutral
SLOW_PIDS = LOGGING_SLOW_PIDS + IDLE_SLOW_PIDS
LOGGING_ONLY_PIDS = LOGGING_FAST_PIDS + LOGGING_SLOW_PIDS

# Polled together every 40 rows: 34 = oil temp
SLOW40_PIDS = ("34",)

DIAG_PIDS = ()
DIAG_EVERY = 2

# Binning & reference constants matching telemetry HTML dashboard
TPS_BINS = (11.0, 13.0, 14.5, 16.0, 20.0, 30.0, 65.0)
TPS_LABELS = ("11-13", "13-14.5", "14.5-16", "16-20", "20-30", "30+")
TPS_MID = (12.0, 13.75, 15.25, 18.0, 25.0, 47.5)

RPM_BINS = (0.0, 1500.0, 2000.0, 2500.0, 3000.0, 3500.0, 4500.0, 6000.0)
RPM_LABELS = ("<1.5k", "1.5-2k", "2-2.5k", "2.5-3k", "3-3.5k", "3.5-4.5k", "4.5k+")
RPM_MID = (1000.0, 1750.0, 2250.0, 2750.0, 3250.0, 4000.0, 5250.0)

GEAR_RATIOS = (
    ("1", 8.7),
    ("2", 12.1),
    ("3", 15.3),
    ("4", 18.1),
    ("5", 20.5),
    ("6", 22.3),
)


# ---------------------------------------------------------------------------
# CSV output that works on desktop, in Pydroid 3 and in the compiled APK
# ---------------------------------------------------------------------------
def _is_android():
    # Set both inside a buildozer APK and inside Pydroid 3
    return "ANDROID_ARGUMENT" in os.environ or "ANDROID_ROOT" in os.environ


class CsvSink:
    """File-like object (write/flush/close) usable with csv.writer.

    Picks the best destination for the current environment:
      1) Compiled APK, Android 10+: public Downloads folder via MediaStore
      2) Pydroid 3 / older Android:  /storage/emulated/0/Download
      3) Android fallback:           the app's private user_data_dir
      4) Desktop:                    the folder of this script (as before)
    After creation, `.location` tells where the file ended up.
    """

    def __init__(self, filename):
        self.filename = filename
        self.location = ""
        self.uri = None
        self._stream = None  # Java OutputStream (MediaStore)
        self._fh = None  # normal Python file handle
        self._JString = None
        self._open()

    # -- destinations -------------------------------------------------------
    def _open_mediastore(self):
        if autoclass is None:
            raise RuntimeError("pyjnius not available")
        Build = autoclass("android.os.Build")
        if Build.VERSION.SDK_INT < 29:
            raise RuntimeError("MediaStore Downloads needs Android 10+")

        # Does not exist inside Pydroid 3 -> raises -> next fallback is used
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        activity = PythonActivity.mActivity
        if activity is None:
            raise RuntimeError("No activity")

        ContentValues = autoclass("android.content.ContentValues")
        MediaStore = autoclass("android.provider.MediaStore")
        Environment = autoclass("android.os.Environment")
        JString = autoclass("java.lang.String")

        resolver = activity.getContentResolver()
        values = ContentValues()
        values.put("_display_name", self.filename)
        values.put("mime_type", "text/csv")
        values.put("relative_path", Environment.DIRECTORY_DOWNLOADS)

        uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
        if uri is None:
            raise RuntimeError("MediaStore insert failed")
        stream = resolver.openOutputStream(uri)
        if stream is None:
            raise RuntimeError("MediaStore openOutputStream failed")

        self._JString = JString
        self._stream = stream
        self.uri = uri
        self.location = "Downloads/" + self.filename

    def _open_plain(self, directory):
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, self.filename)
        self._fh = open(path, "w", newline="", encoding="utf-8")
        self.location = path

    def _open(self):
        if _is_android():
            try:
                self._open_mediastore()
                return
            except Exception as e:
                print("CsvSink: MediaStore failed:", e)

            for folder in ("/storage/emulated/0/Download", "/sdcard/Download"):
                try:
                    self._open_plain(folder)
                    return
                except Exception as e:
                    print("CsvSink: direct save to", folder, "failed:", e)

            try:
                app = App.get_running_app()
                if app:
                    self._open_plain(app.user_data_dir)
                    return
            except Exception as e:
                print("CsvSink: user_data_dir failed:", e)

        # Desktop (or last resort): next to this script, like before
        self._open_plain(os.path.dirname(os.path.abspath(__file__)))

    # -- file-like interface ------------------------------------------------
    def write(self, text):
        if self._stream is not None:
            self._stream.write(self._JString(text).getBytes("UTF-8"))
        else:
            self._fh.write(text)
        return len(text)

    def flush(self):
        try:
            if self._stream is not None:
                self._stream.flush()
            elif self._fh is not None:
                self._fh.flush()
        except Exception:
            pass

    def close(self):
        try:
            if self._stream is not None:
                self._stream.flush()
                self._stream.close()
            elif self._fh is not None:
                self._fh.close()
        except Exception:
            pass
        self._stream = None
        self._fh = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def get_paired_bluetooth_devices():
    """Return a list of (name, mac_or_none) tuples for already-paired devices."""
    if autoclass is None:
        return [
            ("OBDLink MX+", "00:1D:A5:09:04:4D"),
            ("Ducati ECU BT", "AA:BB:CC:DD:EE:FF"),
        ]

    devices = []
    try:
        BluetoothAdapter = autoclass("android.bluetooth.BluetoothAdapter")
        adapter = BluetoothAdapter.getDefaultAdapter()
        if adapter is None or not adapter.isEnabled():
            return []
        bonded = adapter.getBondedDevices().toArray()
        for dev in bonded:
            name = dev.getName()
            mac = dev.getAddress()
            if mac:
                display_name = str(name).strip() if name else "Unnamed Device"
                devices.append((display_name, str(mac).strip()))
    except Exception:
        pass
    return devices


def http_get_json(url, timeout=8):
    """GET JSON with browser-like User-Agent and Android SSL fallback."""
    headers = {"User-Agent": "DucatiDashboardNav/1.0 (Android; Kivy)"}
    try:
        resp = requests.get(url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        return resp.json()
    except requests.exceptions.SSLError:
        resp = requests.get(url, headers=headers, timeout=timeout, verify=False)
        resp.raise_for_status()
        return resp.json()


def now_ms_str():
    """Return current local timestamp with millisecond precision (YYYY-MM-DD HH:MM:SS.mmm)."""
    dt = datetime.now()
    return f"{dt.strftime('%Y-%m-%d %H:%M:%S')}.{dt.microsecond // 1000:03d}"


def calculate_gear(rpm_raw, spd_raw, clutch_val, neutral_val):
    """Return 'N' when neutral (PID 81 = 0), '-' when clutch status is 1,
    or '1'..'6' from speed/(rpm/1000).

    Note: on this ECU PID 81 reads 1 when a gear is engaged and 0 in neutral.
    """
    try:
        if neutral_val not in ("", None) and int(float(neutral_val)) == 0:
            return "N"
    except (ValueError, TypeError):
        pass

    try:
        if clutch_val not in ("", None) and int(float(clutch_val)) == 1:
            return "-"
    except (ValueError, TypeError):
        pass

    try:
        rpm = float(rpm_raw)
        spd = float(spd_raw)
    except (ValueError, TypeError):
        return "N"

    if rpm <= 100.0 or spd <= 0.5:
        return "N"

    ratio = spd / (rpm / 1000.0)
    best_gear, best_ref = GEAR_RATIOS[0]
    best_diff = abs(ratio - best_ref)
    for gear_name, ref_ratio in GEAR_RATIOS[1:]:
        diff = abs(ratio - ref_ratio)
        if diff < best_diff:
            best_diff = diff
            best_gear = gear_name
    return best_gear


def get_distance_meters(p1, p2):
    r_earth = 6371000.0
    d_lat = math.radians(p2[1] - p1[1])
    d_lon = math.radians(p2[0] - p1[0])
    lat1 = math.radians(p1[1])
    lat2 = math.radians(p2[1])
    a = (
        math.sin(d_lat / 2.0) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(d_lon / 2.0) ** 2
    )
    return r_earth * 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def parse_osm_maxspeed_kmh(value):
    """Return a numeric OSM maxspeed converted to km/h, or None if it is non-numeric."""
    if value is None:
        return None
    match = re.fullmatch(
        r"\s*(\d+(?:[.,]\d+)?)\s*(km/?h|kmh|kph|mph|mi/h|knots?|kt)?\s*",
        str(value),
        re.IGNORECASE,
    )
    if not match:
        return None
    speed = float(match.group(1).replace(",", "."))
    unit = (match.group(2) or "km/h").lower()
    if unit in ("mph", "mi/h"):
        speed *= 1.609344
    elif unit in ("knot", "knots", "kt"):
        speed *= 1.852
    if not math.isfinite(speed) or speed <= 0:
        return None
    return int(round(speed))


def nearest_osm_speed_limit(center_lonlat, ways, max_distance_m=40.0):
    """Find the nearest nearby road way with a numeric maxspeed tag."""
    lon, lat = center_lonlat
    meters_per_lon = 111320.0 * math.cos(math.radians(lat))
    best = None
    best_distance = max_distance_m

    for way in ways or []:
        if way.get("type") != "way":
            continue
        tags = way.get("tags") or {}
        raw_limit = tags.get("maxspeed")
        speed_kmh = parse_osm_maxspeed_kmh(raw_limit)
        geometry = way.get("geometry") or []
        if speed_kmh is None or not geometry:
            continue

        points = []
        for node in geometry:
            try:
                points.append(
                    (
                        (float(node["lon"]) - lon) * meters_per_lon,
                        (float(node["lat"]) - lat) * 111320.0,
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        if not points:
            continue

        if len(points) == 1:
            distance = math.hypot(*points[0])
        else:
            distance = float("inf")
            for start, end in zip(points, points[1:]):
                dx = end[0] - start[0]
                dy = end[1] - start[1]
                segment_length_sq = dx * dx + dy * dy
                if segment_length_sq == 0:
                    fraction = 0.0
                else:
                    fraction = max(
                        0.0,
                        min(1.0, -(start[0] * dx + start[1] * dy) / segment_length_sq),
                    )
                distance = min(
                    distance,
                    math.hypot(start[0] + fraction * dx, start[1] + fraction * dy),
                )

        if distance < best_distance:
            best_distance = distance
            best = {
                "kmh": speed_kmh,
                "raw": str(raw_limit),
                "road": str(
                    tags.get("name")
                    or tags.get("ref")
                    or tags.get("highway")
                    or "Road"
                ),
                "distance_m": distance,
            }
    return best


def get_bearing(p1, p2):
    """Clockwise bearing in radians from North (0 = North, pi/2 = East)."""
    lat1 = math.radians(p1[1])
    lat2 = math.radians(p2[1])
    d_lon = math.radians(p2[0] - p1[0])
    y = math.sin(d_lon) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(d_lon)
    return math.atan2(y, x)


def format_distance(meters):
    if meters < 50:
        return f"{max(5, int(round(meters / 5.0) * 5))} m"
    if meters < 1000:
        return f"{int(round(meters / 10.0) * 10)} m"
    return f"{meters / 1000.0:.1f} km"


def get_next_meters_slice(coords, car_pos, max_meters):
    if not coords or len(coords) < 2:
        return []
    closest_idx = 0
    min_dist = float("inf")
    for i, pt in enumerate(coords):
        d = get_distance_meters(car_pos, pt)
        if d < min_dist:
            min_dist = d
            closest_idx = i

    sliced = [coords[closest_idx]]
    accumulated = 0.0
    for i in range(closest_idx, len(coords) - 1):
        p1 = coords[i]
        p2 = coords[i + 1]
        seg_dist = get_distance_meters(p1, p2)
        if seg_dist <= 1e-6:
            continue
        if accumulated + seg_dist >= max_meters:
            ratio = (max_meters - accumulated) / seg_dist
            sliced.append(
                [
                    p1[0] + (p2[0] - p1[0]) * ratio,
                    p1[1] + (p2[1] - p1[1]) * ratio,
                ]
            )
            break
        sliced.append(p2)
        accumulated += seg_dist
    return sliced


class CloseRouteButton(ButtonBehavior, Widget):
    """Simple crisp vector cross (x) button to clear the active itinerary."""

    def __init__(self, on_click=None, **kwargs):
        super().__init__(**kwargs)
        self._on_click = on_click
        self.bind(pos=self._redraw, size=self._redraw, opacity=self._redraw)
        self._redraw()

    def on_release(self):
        if not self.disabled and callable(self._on_click):
            self._on_click()

    def _redraw(self, *_args):
        self.canvas.clear()
        if self.width <= 4 or self.height <= 4:
            return
        x, y = self.pos
        w, h = self.size
        cx, cy = self.center
        arm = min(w, h) * 0.20

        with self.canvas:
            Color(0.11, 0.16, 0.26, 0.96)
            RoundedRectangle(pos=(x, y), size=(w, h), radius=[8])
            Color(0.32, 0.42, 0.56, 0.85)
            Line(rounded_rectangle=(x, y, w, h, 8), width=1.1)
            Color(0.95, 0.97, 1.0, 0.95)
            Line(
                points=[cx - arm, cy - arm, cx + arm, cy + arm],
                width=max(2.0, min(w, h) * 0.05),
                cap="round",
            )
            Line(
                points=[cx - arm, cy + arm, cx + arm, cy - arm],
                width=max(2.0, min(w, h) * 0.05),
                cap="round",
            )


class MenuIconButton(ButtonBehavior, Widget):
    """Large settings-wheel menu button with subtle Bluetooth status dot."""

    has_device = BooleanProperty(False)

    def __init__(self, on_click=None, **kwargs):
        super().__init__(**kwargs)
        self._on_click = on_click
        self.size_hint = (None, None)
        self.size = (112, 112)
        self.bind(pos=self._redraw, size=self._redraw, has_device=self._redraw)
        self._redraw()

    def on_release(self):
        if callable(self._on_click):
            self._on_click()

    def _redraw(self, *_args):
        self.canvas.clear()
        if self.width <= 4 or self.height <= 4:
            return

        x, y = self.pos
        w, h = self.size
        cx, cy = self.center
        s = min(w, h)

        with self.canvas:
            Color(0.08, 0.12, 0.19, 0.96)
            RoundedRectangle(pos=(x, y), size=(w, h), radius=[20])
            Color(0.28, 0.42, 0.58, 0.95)
            Line(rounded_rectangle=(x, y, w, h, 20), width=1.8)

            # Vector settings gear/wheel (8 teeth + ring + inner hub hole)
            n_teeth = 8
            r_outer = s * 0.30
            r_base = s * 0.22
            r_inner = s * 0.11
            gear_pts = []
            step = (2.0 * math.pi) / n_teeth
            for i in range(n_teeth):
                a0 = i * step
                # Flat-topped trapezoidal tooth
                for frac, rad in (
                    (0.00, r_base),
                    (0.18, r_base),
                    (0.28, r_outer),
                    (0.54, r_outer),
                    (0.64, r_base),
                ):
                    ang = a0 + frac * step
                    gear_pts.extend([cx + math.cos(ang) * rad, cy + math.sin(ang) * rad])

            Color(0.92, 0.95, 1.0, 1.0)
            Line(points=gear_pts, width=max(2.6, s * 0.036), close=True, joint="round")
            Line(circle=(cx, cy, r_inner), width=max(2.4, s * 0.032))

            # Subtle Bluetooth status indicator dot (top-right corner)
            if self.has_device:
                Color(0.22, 0.78, 0.98, 1.0)
            else:
                Color(0.45, 0.50, 0.58, 0.85)
            dot_r = s * 0.08
            Ellipse(pos=(x + w - dot_r * 2.5, y + h - dot_r * 2.5), size=(dot_r * 2, dot_r * 2))


# ---------------------------------------------------------------------------
# Log file discovery, reading, and sharing (Android MediaStore + Desktop)
# ---------------------------------------------------------------------------
def _format_bytes(size_bytes):
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024.0:.1f} KB"
    return f"{size_bytes / (1024.0 * 1024.0):.2f} MB"


def _log_search_dirs():
    dirs = []
    if _is_android():
        dirs.extend(["/storage/emulated/0/Download", "/sdcard/Download"])
        try:
            app = App.get_running_app()
            if app and app.user_data_dir:
                dirs.append(app.user_data_dir)
        except Exception:
            pass
    dirs.append(os.path.dirname(os.path.abspath(__file__)))
    seen = set()
    unique = []
    for d in dirs:
        if d and d not in seen:
            seen.add(d)
            unique.append(d)
    return unique


def list_log_files():
    """Discover telemetry CSV files from MediaStore (Android 10+) and local folders."""
    entries = {}

    if _is_android() and autoclass is not None:
        try:
            Build = autoclass("android.os.Build")
            if Build.VERSION.SDK_INT >= 29:
                PythonActivity = autoclass("org.kivy.android.PythonActivity")
                ContentUris = autoclass("android.content.ContentUris")
                MediaStore = autoclass("android.provider.MediaStore")
                activity = PythonActivity.mActivity
                if activity is not None:
                    resolver = activity.getContentResolver()
                    collection = MediaStore.Downloads.EXTERNAL_CONTENT_URI
                    projection = ["_id", "_display_name", "_size", "date_modified"]
                    selection = "_display_name LIKE ?"
                    selection_args = ["hypermotard_fastlog_%.csv"]
                    cursor = resolver.query(
                        collection, projection, selection, selection_args, "date_modified DESC"
                    )
                    if cursor is not None:
                        try:
                            idx_id = cursor.getColumnIndex("_id")
                            idx_name = cursor.getColumnIndex("_display_name")
                            idx_size = cursor.getColumnIndex("_size")
                            idx_date = cursor.getColumnIndex("date_modified")
                            while cursor.moveToNext():
                                row_id = cursor.getLong(idx_id)
                                name = str(cursor.getString(idx_name) or "")
                                if not name.lower().endswith(".csv") or name.lower().endswith("_raw.csv"):
                                    continue
                                size = int(cursor.getLong(idx_size)) if idx_size >= 0 else 0
                                mtime = float(cursor.getLong(idx_date)) if idx_date >= 0 else 0.0
                                uri = ContentUris.withAppendedId(collection, row_id)
                                entries[name] = {
                                    "name": name,
                                    "size": size,
                                    "mtime": mtime,
                                    "path": None,
                                    "uri": uri,
                                    "source": "Downloads",
                                }
                        finally:
                            cursor.close()
        except Exception as e:
            print("list_log_files: MediaStore query failed:", e)

    for folder in _log_search_dirs():
        if not os.path.isdir(folder):
            continue
        try:
            for fname in os.listdir(folder):
                low = fname.lower()
                if not low.endswith(".csv") or low.endswith("_raw.csv"):
                    continue
                if _is_android() and not low.startswith("hypermotard_fastlog_"):
                    continue
                full_path = os.path.join(folder, fname)
                if not os.path.isfile(full_path):
                    continue
                if fname in entries:
                    if not entries[fname].get("path"):
                        entries[fname]["path"] = full_path
                    continue
                st = os.stat(full_path)
                entries[fname] = {
                    "name": fname,
                    "size": int(st.st_size),
                    "mtime": float(st.st_mtime),
                    "path": full_path,
                    "uri": None,
                    "source": os.path.basename(folder) or folder,
                }
        except Exception as e:
            print("list_log_files: folder scan failed:", folder, e)

    return sorted(entries.values(), key=lambda x: (x["mtime"], x["name"]), reverse=True)


def read_log_text(entry):
    """Read UTF-8 CSV content from either a local path or an Android MediaStore URI."""
    path = entry.get("path")
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()

    uri = entry.get("uri")
    if uri is not None and autoclass is not None:
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        activity = PythonActivity.mActivity
        if activity is None:
            raise RuntimeError("No Android activity available")
        inp = activity.getContentResolver().openInputStream(uri)
        if inp is None:
            raise RuntimeError("Unable to open file stream")
        InputStreamReader = autoclass("java.io.InputStreamReader")
        BufferedReader = autoclass("java.io.BufferedReader")
        reader = BufferedReader(InputStreamReader(inp, "UTF-8"))
        lines = []
        try:
            while True:
                line = reader.readLine()
                if line is None:
                    break
                lines.append(str(line))
        finally:
            try:
                reader.close()
            except Exception:
                pass
        return "\n".join(lines)

    raise FileNotFoundError(f"Log file not accessible: {entry.get('name')}")


def _find_mediastore_uri(name):
    """Return an existing MediaStore Downloads content:// URI for `name`, or None."""
    if not _is_android() or autoclass is None:
        return None
    Build = autoclass("android.os.Build")
    if Build.VERSION.SDK_INT < 29:
        return None
    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    ContentUris = autoclass("android.content.ContentUris")
    MediaStore = autoclass("android.provider.MediaStore")
    activity = PythonActivity.mActivity
    if activity is None:
        return None
    resolver = activity.getContentResolver()
    collection = MediaStore.Downloads.EXTERNAL_CONTENT_URI
    cursor = resolver.query(
        collection, ["_id"], "_display_name = ?", [name], "date_modified DESC"
    )
    if cursor is None:
        return None
    try:
        if cursor.moveToFirst():
            row_id = cursor.getLong(cursor.getColumnIndex("_id"))
            return ContentUris.withAppendedId(collection, row_id)
    finally:
        cursor.close()
    return None


def _copy_file_to_mediastore_uri(entry):
    """On Android 10+, find or mirror a plain file into MediaStore Downloads for a content:// URI."""
    if entry.get("uri") is not None:
        return entry["uri"], None
    name = entry.get("name", "")
    try:
        existing = _find_mediastore_uri(name)
        if existing is not None:
            entry["uri"] = existing
            return existing, None
    except Exception as e:
        print("MediaStore lookup failed:", e)

    path = entry.get("path")
    if not path or not os.path.isfile(path) or autoclass is None:
        return None, "Local file not found"
    Build = autoclass("android.os.Build")
    if Build.VERSION.SDK_INT < 29:
        return None, "MediaStore Downloads requires Android 10+ (API 29)"
    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    activity = PythonActivity.mActivity
    if activity is None:
        return None, "No active Android activity"

    try:
        ContentValues = autoclass("android.content.ContentValues")
        MediaStore = autoclass("android.provider.MediaStore")
        Environment = autoclass("android.os.Environment")
        JString = autoclass("java.lang.String")

        resolver = activity.getContentResolver()
        values = ContentValues()
        values.put("_display_name", name)
        values.put("mime_type", "text/csv")
        values.put("relative_path", Environment.DIRECTORY_DOWNLOADS)
        uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
        if uri is None:
            return None, "MediaStore insert returned null"
        out = resolver.openOutputStream(uri)
        if out is None:
            return None, "MediaStore openOutputStream returned null"
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            out.write(JString(text).getBytes("UTF-8"))
            out.flush()
        finally:
            out.close()
        entry["uri"] = uri
        return uri, None
    except Exception as e:
        return None, str(e)


def share_log_entry(entry):
    """Share a CSV via Android ACTION_SEND (Email, OneDrive, Drive, etc.) or reveal on desktop."""
    name = entry.get("name", "telemetry.csv")
    if _is_android() and autoclass is not None:
        try:
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            Intent = autoclass("android.content.Intent")
            ClipData = autoclass("android.content.ClipData")
            JString = autoclass("java.lang.String")

            activity = PythonActivity.mActivity
            if activity is None:
                return False, "No active Android window"

            uri = entry.get("uri")
            ms_err = None
            if uri is None:
                uri, ms_err = _copy_file_to_mediastore_uri(entry)
            if uri is None:
                reason = f" ({ms_err})" if ms_err else ""
                return (
                    False,
                    f"Needs content:// URI on Android 7+{reason}. "
                    "Build APK or save in Downloads.",
                )

            intent = Intent(Intent.ACTION_SEND)
            intent.setType("text/csv")
            intent.putExtra(Intent.EXTRA_SUBJECT, JString(f"Hypermotard 821 Log: {name}"))
            intent.putExtra(
                Intent.EXTRA_TEXT,
                JString(f"Ducati Hypermotard 821 telemetry CSV log: {name}"),
            )
            # Explicit Parcelable cast avoids pyjnius matching putExtra(String, String)
            if cast is not None:
                intent.putExtra(Intent.EXTRA_STREAM, cast("android.os.Parcelable", uri))
            else:
                intent.putExtra(Intent.EXTRA_STREAM, uri)
            try:
                intent.setClipData(ClipData.newRawUri(JString(name), uri))
            except Exception:
                pass
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)

            chooser = Intent.createChooser(intent, JString("Share log via Email / OneDrive"))
            chooser.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            activity.startActivity(chooser)
            return True, f"Opened share sheet for {name}"
        except Exception as e:
            return False, f"Share failed: {e}"

    path = entry.get("path")
    if path and os.path.isfile(path):
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-R", path])
            elif sys.platform.startswith("win"):
                subprocess.Popen(["explorer", "/select,", path])
            else:
                subprocess.Popen(["xdg-open", os.path.dirname(path)])
            return True, f"Revealed: {path}"
        except Exception as e:
            return False, f"Path: {path} ({e})"
    return False, "File path not available"


# ---------------------------------------------------------------------------
# Telemetry CSV analysis & colormaps (matching HTML visualization dashboard)
# ---------------------------------------------------------------------------
def _to_float(val):
    if val is None:
        return math.nan
    s = str(val).strip()
    if not s or s.lower() == "nan":
        return math.nan
    try:
        num = float(s)
        return num if math.isfinite(num) else math.nan
    except ValueError:
        return math.nan


def _parse_timestamp_ms(val):
    if val is None:
        return math.nan
    s = str(val).strip()
    if not s:
        return math.nan
    try:
        num = float(s)
        if math.isfinite(num):
            return num
    except ValueError:
        pass
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?", s)
    if m:
        try:
            ms_frac = int((m.group(7) or "0").ljust(3, "0")[:3])
            dt = datetime(
                int(m.group(1)),
                int(m.group(2)),
                int(m.group(3)),
                int(m.group(4)),
                int(m.group(5)),
                int(m.group(6)),
                ms_frac * 1000,
            )
            return dt.timestamp() * 1000.0
        except Exception:
            pass
    return math.nan


def bin_index(val, edges):
    """Match pandas.cut(right=True) used in the HTML dashboard: (edges[i], edges[i+1]]."""
    if not math.isfinite(val):
        return -1
    for i in range(len(edges) - 1):
        if edges[i] < val <= edges[i + 1]:
            return i
    return -1


def jet_color(t):
    x = max(0.0, min(1.0, float(t)))
    r = max(0.0, min(1.0, 1.5 - abs(4.0 * x - 3.0)))
    g = max(0.0, min(1.0, 1.5 - abs(4.0 * x - 2.0)))
    b = max(0.0, min(1.0, 1.5 - abs(4.0 * x - 1.0)))
    return (r, g, b, 1.0)


def rdbu_rev_color(t):
    """Plotly RdBu with reversescale=True (blue=low/rich, white=stoich, red=high/lean)."""
    x = max(0.0, min(1.0, float(t)))
    stops = (
        (0.00, (5 / 255.0, 48 / 255.0, 97 / 255.0)),
        (0.25, (67 / 255.0, 147 / 255.0, 195 / 255.0)),
        (0.50, (247 / 255.0, 247 / 255.0, 247 / 255.0)),
        (0.75, (214 / 255.0, 96 / 255.0, 77 / 255.0)),
        (1.00, (103 / 255.0, 0 / 255.0, 31 / 255.0)),
    )
    for i in range(len(stops) - 1):
        t0, c0 = stops[i]
        t1, c1 = stops[i + 1]
        if t0 <= x <= t1:
            f = (x - t0) / max(1e-9, t1 - t0)
            return (
                c0[0] + (c1[0] - c0[0]) * f,
                c0[1] + (c1[1] - c0[1]) * f,
                c0[2] + (c1[2] - c0[2]) * f,
                1.0,
            )
    return (*stops[-1][1], 1.0)


def blues_rev_color(t):
    """Blues reversed colorscale for driving coverage heatmap."""
    x = max(0.0, min(1.0, float(t)))
    # Higher samples = darker/richer blue against dark card
    c0 = (22 / 255.0, 30 / 255.0, 46 / 255.0)
    c1 = (49 / 255.0, 130 / 255.0, 206 / 255.0)
    c2 = (165 / 255.0, 214 / 255.0, 255 / 255.0)
    if x < 0.5:
        f = x * 2.0
        return (
            c0[0] + (c1[0] - c0[0]) * f,
            c0[1] + (c1[1] - c0[1]) * f,
            c0[2] + (c1[2] - c0[2]) * f,
            1.0,
        )
    f = (x - 0.5) * 2.0
    return (
        c1[0] + (c2[0] - c1[0]) * f,
        c1[1] + (c2[1] - c1[1]) * f,
        c1[2] + (c2[2] - c1[2]) * f,
        1.0,
    )


def parse_telemetry_csv(csv_text):
    """Parse logger CSV matching the HTML dashboard's SlowPID & forward-fill rules."""
    reader = csv.reader(io.StringIO(csv_text))
    raw_rows = [r for r in reader if r and (len(r) > 1 or r[0].strip() != "")]
    if len(raw_rows) < 2:
        raise ValueError("CSV file has no data rows.")

    headers = [h.replace("\ufeff", "").strip() for h in raw_rows[0]]
    col_idx = {h: i for i, h in enumerate(headers)}

    rows = []
    first_ts_ms = math.nan
    for line in raw_rows[1:]:
        def get(name):
            idx = col_idx.get(name)
            if idx is None or idx >= len(line):
                return None
            return line[idx].strip()

        rpm = _to_float(get("RPM"))
        speed = _to_float(get("Speed_kmh"))
        if not math.isfinite(rpm) or not math.isfinite(speed):
            continue

        ts_raw = get("Timestamp_ms")
        ts_ms = _parse_timestamp_ms(ts_raw)
        time_s_col = _to_float(get("Time_s"))
        if not math.isfinite(first_ts_ms) and math.isfinite(ts_ms):
            first_ts_ms = ts_ms

        if math.isfinite(ts_ms) and math.isfinite(first_ts_ms):
            time_s = (ts_ms - first_ts_ms) / 1000.0
        elif math.isfinite(time_s_col):
            time_s = time_s_col
        else:
            time_s = float(len(rows)) * 0.25

        slow_raw = get("SlowPID")
        slow_pid = slow_raw.upper() if slow_raw else None

        stft1 = _to_float(get("STFT1_pct"))
        stft2 = _to_float(get("STFT2_pct"))
        grip = _to_float(get("Twistgrip_pct"))
        if slow_pid is not None:
            if slow_pid != "59":
                stft1 = math.nan
            if slow_pid != "5A":
                stft2 = math.nan
            if slow_pid != "3B":
                grip = math.nan

        rows.append(
            {
                "Timestamp_ms": ts_raw or f"{time_s:.3f}s",
                "Time_s": time_s,
                "RPM": rpm,
                "Speed_kmh": speed,
                "TPS_pct": _to_float(get("TPS_pct")),
                "Gear": get("Gear") or "",
                "GPS_Lat": _to_float(get("GPS_Lat")),
                "GPS_Lon": _to_float(get("GPS_Lon")),
                "Twistgrip_pct": grip,
                "OilTemp_C": _to_float(get("OilTemp_C")),
                "SlowPID": slow_pid,
                "STFT1_pct": stft1,
                "STFT2_pct": stft2,
            }
        )

    if not rows:
        raise ValueError("No valid telemetry rows found (need RPM and Speed_kmh).")

    # Forward-fill OilTemp_C (matching HTML)
    last_oil = math.nan
    for row in rows:
        if math.isfinite(row["OilTemp_C"]):
            last_oil = row["OilTemp_C"]
        row["OilTemp_ff"] = last_oil

    return {"headers": headers, "rows": rows}


def compute_afr_analysis(rows, stoich=14.7, min_oil=55.0, min_samples=6, fill_stoich=True):
    """Compute Cylinder 1 & 2 Base AFR surfaces, 2D heatmaps, and driving coverage."""
    has_stft = any(
        math.isfinite(r["STFT1_pct"]) or math.isfinite(r["STFT2_pct"]) for r in rows
    )
    has_oil = any(math.isfinite(r["OilTemp_ff"]) for r in rows)

    run_rows = []
    for r in rows:
        if r["RPM"] <= 0.0 or not math.isfinite(r["TPS_pct"]):
            continue
        if has_oil and min_oil > 0.0:
            oil_val = r["OilTemp_ff"] if math.isfinite(r["OilTemp_ff"]) else 0.0
            if oil_val < min_oil:
                continue
        run_rows.append(r)

    n_rpm = len(RPM_LABELS)
    n_tps = len(TPS_LABELS)
    cov_z = [[0 for _ in range(n_tps)] for _ in range(n_rpm)]
    for r in run_rows:
        ri = bin_index(r["RPM"], RPM_BINS)
        ti = bin_index(r["TPS_pct"], TPS_BINS)
        if ri >= 0 and ti >= 0:
            cov_z[ri][ti] += 1

    def build_cyl(field):
        sums = [[0.0 for _ in range(n_tps)] for _ in range(n_rpm)]
        counts = [[0 for _ in range(n_tps)] for _ in range(n_rpm)]
        closed_count = 0
        for r in run_rows:
            val = r[field]
            if not math.isfinite(val) or val == 0.0:
                continue
            ri = bin_index(r["RPM"], RPM_BINS)
            ti = bin_index(r["TPS_pct"], TPS_BINS)
            if ri >= 0 and ti >= 0:
                sums[ri][ti] += val
                counts[ri][ti] += 1
                closed_count += 1

        afr2d = [[None for _ in range(n_tps)] for _ in range(n_rpm)]
        surf_z = [[None for _ in range(n_rpm)] for _ in range(n_tps)]
        pts = []
        for ri in range(n_rpm):
            for ti in range(n_tps):
                n = counts[ri][ti]
                if n >= min_samples:
                    mean_trim = sums[ri][ti] / float(n)
                    afr = stoich * (1.0 - mean_trim / 100.0)
                    afr2d[ri][ti] = afr
                    surf_z[ti][ri] = afr
                    pts.append((ri, ti, afr, mean_trim, n))
                elif fill_stoich:
                    surf_z[ti][ri] = stoich
        return {
            "afr2d": afr2d,
            "surf_z": surf_z,
            "pts": pts,
            "closed_count": closed_count,
        }

    return {
        "has_stft": has_stft,
        "has_oil": has_oil,
        "run_count": len(run_rows),
        "cov_z": cov_z,
        "cyl1": build_cyl("STFT1_pct"),
        "cyl2": build_cyl("STFT2_pct"),
    }


def _make_text_texture(text, font_size=13, color=(1, 1, 1, 1), bold=False):
    lbl = CoreLabel(text=str(text), font_size=font_size, color=color, bold=bold)
    lbl.refresh()
    return lbl.texture


# ---------------------------------------------------------------------------
# GPS Track Viewer (matching HTML Leaflet Jet route, markers & gear badges)
# ---------------------------------------------------------------------------
class GpsTrackCanvas(Widget):
    """Interactive pan/zoom GPS track map with optional background OSM/Esri tiles and Jet coloring."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.pts = []
        self._draw_pts = []
        self.metric = "RPM"
        self.show_gears = True
        self.basemap = "off"  # Off by default for instant, lightweight preview
        self.zoom = 13
        self.center_lat = 46.45185
        self.center_lon = 6.90660
        self._min_v = 0.0
        self._max_v = 1.0
        self._tile_cache = {}
        self._tile_loading = set()
        self._active_fetches = 0
        self._fetch_lock = threading.Lock()
        self._gear_tex_cache = {}
        self._touch_last = None

        self.bind(pos=self._redraw, size=self._redraw)

    @staticmethod
    def _lon_to_world_px(lon, z):
        return (lon + 180.0) / 360.0 * (256.0 * (2 ** z))

    @staticmethod
    def _lat_to_world_px(lat, z):
        lat_c = max(-85.0511, min(85.0511, lat))
        rad = math.radians(lat_c)
        return (1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0 * (
            256.0 * (2 ** z)
        )

    @staticmethod
    def _world_px_to_lon(px, z):
        return px / (256.0 * (2 ** z)) * 360.0 - 180.0

    @staticmethod
    def _world_px_to_lat(py, z):
        n = math.pi - 2.0 * math.pi * py / (256.0 * (2 ** z))
        return math.degrees(math.atan(math.sinh(n)))

    def set_data(self, rows, metric="RPM", show_gears=True, fit=True):
        self.pts = [
            r
            for r in rows
            if math.isfinite(r["GPS_Lat"])
            and math.isfinite(r["GPS_Lon"])
            and r["GPS_Lat"] != 0.0
            and r["GPS_Lon"] != 0.0
            and abs(r["GPS_Lat"]) <= 90.0
            and abs(r["GPS_Lon"]) <= 180.0
        ]
        # Downsample polyline for fast smooth rendering while keeping Start/End exact
        max_draw = 420
        if len(self.pts) > max_draw:
            stride = max(1, len(self.pts) // max_draw)
            self._draw_pts = self.pts[::stride]
            if self._draw_pts[-1] is not self.pts[-1]:
                self._draw_pts.append(self.pts[-1])
        else:
            self._draw_pts = list(self.pts)
        self.metric = metric
        self.show_gears = show_gears
        self._recompute_range()
        if fit:
            self.fit_route()
        else:
            self._redraw()

    def set_metric(self, metric):
        self.metric = metric
        self._recompute_range()
        self._redraw()

    def set_show_gears(self, show):
        self.show_gears = bool(show)
        self._redraw()

    def set_basemap(self, style):
        self.basemap = style
        self._redraw()

    def _recompute_range(self):
        if not self.pts:
            self._min_v, self._max_v = 0.0, 1.0
            return
        vals = [p[self.metric] if math.isfinite(p[self.metric]) else 0.0 for p in self.pts]
        self._min_v = min(vals)
        self._max_v = max(vals)
        if self._max_v == self._min_v:
            self._max_v = self._min_v + 1.0

    def get_metric_range(self):
        return self._min_v, self._max_v

    def fit_route(self):
        if not self.pts:
            self._redraw()
            return
        lats = [p["GPS_Lat"] for p in self.pts]
        lons = [p["GPS_Lon"] for p in self.pts]
        min_lat, max_lat = min(lats), max(lats)
        min_lon, max_lon = min(lons), max(lons)
        self.center_lat = (min_lat + max_lat) * 0.5
        self.center_lon = (min_lon + max_lon) * 0.5

        w = max(240.0, self.width - 80.0)
        h = max(200.0, self.height - 80.0)
        best_z = 13
        for z in range(17, 2, -1):
            dx = abs(self._lon_to_world_px(max_lon, z) - self._lon_to_world_px(min_lon, z))
            dy = abs(self._lat_to_world_px(min_lat, z) - self._lat_to_world_px(max_lat, z))
            if dx <= w and dy <= h:
                best_z = z
                break
        self.zoom = best_z
        self._redraw()

    def change_zoom(self, delta):
        new_z = max(3, min(18, self.zoom + int(delta)))
        if new_z != self.zoom:
            self.zoom = new_z
            self._redraw()

    def on_touch_down(self, touch):
        if self.collide_point(*touch.pos):
            if touch.is_mouse_scrolling:
                if touch.button == "scrolldown":
                    self.change_zoom(1)
                elif touch.button == "scrollup":
                    self.change_zoom(-1)
                return True
            touch.grab(self)
            self._touch_last = touch.pos
            return True
        return super().on_touch_down(touch)

    def on_touch_move(self, touch):
        if touch.grab_current is self and self._touch_last is not None:
            dx = touch.x - self._touch_last[0]
            dy = touch.y - self._touch_last[1]
            self._touch_last = touch.pos
            cpx = self._lon_to_world_px(self.center_lon, self.zoom) - dx
            cpy = self._lat_to_world_px(self.center_lat, self.zoom) + dy
            max_px = 256.0 * (2 ** self.zoom) - 1.0
            cpx = max(0.0, min(max_px, cpx))
            cpy = max(0.0, min(max_px, cpy))
            self.center_lon = self._world_px_to_lon(cpx, self.zoom)
            self.center_lat = self._world_px_to_lat(cpy, self.zoom)
            self._redraw()
            return True
        return super().on_touch_move(touch)

    def on_touch_up(self, touch):
        if touch.grab_current is self:
            touch.ungrab(self)
            self._touch_last = None
            return True
        return super().on_touch_up(touch)

    def _tile_url(self, style, z, tx, ty):
        if style == "osm":
            return f"https://tile.openstreetmap.org/{z}/{tx}/{ty}.png"
        return (
            f"https://server.arcgisonline.com/ArcGIS/rest/services/"
            f"World_Street_Map/MapServer/tile/{z}/{ty}/{tx}"
        )

    def _request_tile(self, style, z, tx, ty):
        key = (style, z, tx, ty)
        if key in self._tile_cache or key in self._tile_loading:
            return
        with self._fetch_lock:
            if self._active_fetches >= 2:
                return
            self._active_fetches += 1
        self._tile_loading.add(key)

        def worker():
            data = None
            try:
                url = self._tile_url(style, z, tx, ty)
                headers = {
                    "User-Agent": "DucatiDashboardNav/1.0 (Android; Kivy)",
                    "Referer": "https://ducati-local-telemetry.app/",
                }
                resp = requests.get(url, headers=headers, timeout=8)
                if resp.status_code == 200 and resp.content:
                    data = resp.content
            except Exception:
                data = None
            finally:
                with self._fetch_lock:
                    self._active_fetches = max(0, self._active_fetches - 1)

            def apply_tex(_dt):
                self._tile_loading.discard(key)
                if data is None:
                    self._tile_cache[key] = False
                    return
                try:
                    if len(self._tile_cache) > 140:
                        self._tile_cache.clear()
                    img = CoreImage(io.BytesIO(data), ext="png")
                    self._tile_cache[key] = img.texture
                    if z == self.zoom and style == self.basemap:
                        self._redraw()
                except Exception:
                    self._tile_cache[key] = False

            Clock.schedule_once(apply_tex)

        threading.Thread(target=worker, daemon=True).start()

    def _get_gear_tex(self, gear_str):
        key = str(gear_str)
        tex = self._gear_tex_cache.get(key)
        if tex is None:
            tex = _make_text_texture(f"G:{key}", font_size=15, color=(0.07, 0.07, 0.07, 1), bold=True)
            self._gear_tex_cache[key] = tex
        return tex

    def _to_screen(self, lat, lon, cx, cy, cpx, cpy):
        px = self._lon_to_world_px(lon, self.zoom)
        py = self._lat_to_world_px(lat, self.zoom)
        return cx + (px - cpx), cy - (py - cpy)

    def _redraw(self, *_args):
        self.canvas.clear()
        if self.width <= 10 or self.height <= 10:
            return

        x0, y0 = self.pos
        w, h = self.size
        cx, cy = self.center
        cpx = self._lon_to_world_px(self.center_lon, self.zoom)
        cpy = self._lat_to_world_px(self.center_lat, self.zoom)
        n_tiles = 2 ** self.zoom

        with self.canvas:
            ScissorPush(x=int(x0), y=int(y0), width=int(w), height=int(h))

            # Base background
            Color(0.06, 0.075, 0.10, 1.0)
            Rectangle(pos=(x0, y0), size=(w, h))

            # Draw optional slippy map tiles (only when basemap != "off")
            if self.basemap != "off":
                min_tx = int(math.floor((cpx - w * 0.5) / 256.0))
                max_tx = int(math.floor((cpx + w * 0.5) / 256.0))
                min_ty = int(math.floor((cpy - h * 0.5) / 256.0))
                max_ty = int(math.floor((cpy + h * 0.5) / 256.0))

                for tx in range(min_tx, max_tx + 1):
                    if tx < 0 or tx >= n_tiles:
                        continue
                    for ty in range(min_ty, max_ty + 1):
                        if ty < 0 or ty >= n_tiles:
                            continue
                        sx = cx + (tx * 256.0 - cpx)
                        sy = cy - ((ty + 1) * 256.0 - cpy)
                        key = (self.basemap, self.zoom, tx, ty)
                        tex = self._tile_cache.get(key)
                        if tex:
                            Color(0.92, 0.94, 0.98, 0.95)
                            Rectangle(texture=tex, pos=(sx, sy), size=(256.0, 256.0))
                        else:
                            Color(0.11, 0.13, 0.17, 1.0)
                            Line(rectangle=(sx, sy, 256.0, 256.0), width=0.7)
                            if tex is None:
                                self._request_tile(self.basemap, self.zoom, tx, ty)
            else:
                # Lightweight dark grid when map tiles are OFF (instant render, zero network)
                grid_step = 80.0
                off_x = -(cpx % grid_step)
                off_y = cpy % grid_step
                Color(0.12, 0.15, 0.20, 0.75)
                gx = x0 + off_x
                while gx < x0 + w:
                    Line(points=[gx, y0, gx, y0 + h], width=0.8)
                    gx += grid_step
                gy = y0 + off_y
                while gy < y0 + h:
                    Line(points=[x0, gy, x0 + w, gy], width=0.8)
                    gy += grid_step

            draw_pts = self._draw_pts
            if len(draw_pts) >= 2:
                span = max(1e-9, self._max_v - self._min_v)
                x_max = x0 + w + 20.0
                y_max = y0 + h + 20.0
                x_min = x0 - 20.0
                y_min = y0 - 20.0
                for i in range(len(draw_pts) - 1):
                    p1 = draw_pts[i]
                    p2 = draw_pts[i + 1]
                    sx1, sy1 = self._to_screen(p1["GPS_Lat"], p1["GPS_Lon"], cx, cy, cpx, cpy)
                    sx2, sy2 = self._to_screen(p2["GPS_Lat"], p2["GPS_Lon"], cx, cy, cpx, cpy)
                    if (
                        max(sx1, sx2) < x_min
                        or min(sx1, sx2) > x_max
                        or max(sy1, sy2) < y_min
                        or min(sy1, sy2) > y_max
                    ):
                        continue
                    v = p1[self.metric] if math.isfinite(p1[self.metric]) else self._min_v
                    norm = (v - self._min_v) / span
                    r, g, b, _ = jet_color(norm)
                    Color(r, g, b, 0.94)
                    Line(points=[sx1, sy1, sx2, sy2], width=5.0, cap="round")

                # Start marker (green, white border)
                s0x, s0y = self._to_screen(
                    self.pts[0]["GPS_Lat"], self.pts[0]["GPS_Lon"], cx, cy, cpx, cpy
                )
                Color(1, 1, 1, 1)
                Ellipse(pos=(s0x - 10, s0y - 10), size=(20, 20))
                Color(0.18, 0.63, 0.26, 1)
                Ellipse(pos=(s0x - 8, s0y - 8), size=(16, 16))

                # End marker (black, white border)
                s1x, s1y = self._to_screen(
                    self.pts[-1]["GPS_Lat"], self.pts[-1]["GPS_Lon"], cx, cy, cpx, cpy
                )
                Color(1, 1, 1, 1)
                Ellipse(pos=(s1x - 10, s1y - 10), size=(20, 20))
                Color(0.07, 0.07, 0.07, 1)
                Ellipse(pos=(s1x - 8, s1y - 8), size=(16, 16))

                # Gear change badges every 15 points (matching HTML dashboard)
                if self.show_gears:
                    last_gear = None
                    for i in range(0, len(self.pts), 15):
                        g = self.pts[i]["Gear"]
                        if g and g != last_gear:
                            gx, gy = self._to_screen(
                                self.pts[i]["GPS_Lat"], self.pts[i]["GPS_Lon"], cx, cy, cpx, cpy
                            )
                            tex = self._get_gear_tex(g)
                            bw, bh = tex.width + 8, tex.height + 4
                            bx, by = gx + 6, gy + 4
                            Color(1.0, 0.878, 0.40, 0.94)
                            RoundedRectangle(pos=(bx, by), size=(bw, bh), radius=[4])
                            Color(0.2, 0.2, 0.2, 1.0)
                            Line(rounded_rectangle=(bx, by, bw, bh, 4), width=0.9)
                            Color(1, 1, 1, 1)
                            Rectangle(texture=tex, pos=(bx + 4, by + 2), size=tex.size)
                            last_gear = g

            ScissorPop()


class JetColorbarWidget(Widget):
    """Jet gradient legend overlaid on GPS track viewer."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.bind(pos=self._redraw, size=self._redraw)

    def _redraw(self, *_args):
        self.canvas.clear()
        if self.width <= 4 or self.height <= 4:
            return
        steps = 24
        seg_w = self.width / float(steps)
        with self.canvas:
            for i in range(steps):
                t = i / float(steps - 1)
                Color(*jet_color(t))
                Rectangle(pos=(self.x + i * seg_w, self.y), size=(seg_w + 0.5, self.height))


class GpsTrackModal(ModalView):
    """Full-screen GPS Route viewer using the HTML dashboard logic."""

    def __init__(self, log_entries=None, initial_entry=None, **kwargs):
        super().__init__(auto_dismiss=False, size_hint=(0.96, 0.94), **kwargs)
        self.log_entries = log_entries if log_entries is not None else list_log_files()
        self.current_idx = 0
        if initial_entry and self.log_entries:
            for i, e in enumerate(self.log_entries):
                if e["name"] == initial_entry["name"]:
                    self.current_idx = i
                    break

        self._rows = []
        self._metric = "RPM"
        self._show_gears = True
        self._basemap = "off"

        root = BoxLayout(orientation="vertical", padding=14, spacing=10)
        with root.canvas.before:
            Color(0.06, 0.07, 0.09, 0.99)
            self._bg = RoundedRectangle(pos=root.pos, size=root.size, radius=[16])
            Color(0.20, 0.25, 0.34, 1)
            self._bg_border = Line(
                rounded_rectangle=(root.x, root.y, root.width, root.height, 16), width=1.4
            )
        root.bind(pos=self._sync_bg, size=self._sync_bg)

        # Header bar (mobile touch targets)
        hdr = BoxLayout(orientation="horizontal", size_hint_y=None, height=74, spacing=10)
        self.title_lbl = Label(
            text="GPS Track Viewer",
            font_size="20sp",
            bold=True,
            color=(0.94, 0.96, 1.0, 1),
            halign="left",
            valign="middle",
            shorten=True,
            shorten_from="right",
        )
        self.title_lbl.bind(size=lambda inst, val: setattr(inst, "text_size", val))
        hdr.add_widget(self.title_lbl)

        self.prev_file_btn = Button(
            text="<", font_size="24sp", bold=True, size_hint=(None, 1), width=68,
            background_color=(0.14, 0.18, 0.26, 1),
        )
        self.prev_file_btn.bind(on_release=lambda *_a: self._step_file(-1))
        self.next_file_btn = Button(
            text=">", font_size="24sp", bold=True, size_hint=(None, 1), width=68,
            background_color=(0.14, 0.18, 0.26, 1),
        )
        self.next_file_btn.bind(on_release=lambda *_a: self._step_file(1))
        close_btn = Button(
            text="Close",
            font_size="20sp",
            size_hint=(None, 1),
            width=124,
            bold=True,
            background_color=(0.62, 0.15, 0.15, 1),
        )
        close_btn.bind(on_release=lambda *_a: self.dismiss())
        hdr.add_widget(self.prev_file_btn)
        hdr.add_widget(self.next_file_btn)
        hdr.add_widget(close_btn)
        root.add_widget(hdr)

        # Controls bar Row 1: metric + gears + optional map toggle
        ctrl1 = BoxLayout(orientation="horizontal", size_hint_y=None, height=62, spacing=8)
        self.metric_btns = {}
        for key, label in (("RPM", "RPM"), ("Speed_kmh", "Speed"), ("TPS_pct", "TPS %")):
            b = Button(
                text=label,
                font_size="17sp",
                bold=True,
                size_hint_x=1,
            )
            b.bind(on_release=lambda _btn, k=key: self._set_metric(k))
            self.metric_btns[key] = b
            ctrl1.add_widget(b)

        self.gears_btn = Button(
            text="Gears: ON",
            font_size="16sp",
            bold=True,
            size_hint_x=1.2,
            background_color=(0.20, 0.44, 0.24, 1),
        )
        self.gears_btn.bind(on_release=self._toggle_gears)
        ctrl1.add_widget(self.gears_btn)

        self.map_btn = Button(
            text="Map: OFF",
            font_size="16sp",
            bold=True,
            size_hint_x=1.2,
            background_color=(0.20, 0.22, 0.28, 1),
        )
        self.map_btn.bind(on_release=self._toggle_basemap)
        ctrl1.add_widget(self.map_btn)
        root.add_widget(ctrl1)

        # Controls bar Row 2: Fit + big Zoom buttons
        ctrl2 = BoxLayout(orientation="horizontal", size_hint_y=None, height=60, spacing=10)
        fit_btn = Button(
            text="Fit Route",
            font_size="17sp",
            bold=True,
            size_hint_x=None,
            width=140,
            background_color=(0.16, 0.28, 0.42, 1),
        )
        fit_btn.bind(on_release=lambda *_a: self.map_canvas.fit_route())
        ctrl2.add_widget(fit_btn)

        self.notice_lbl = Label(
            text="",
            font_size="14sp",
            color=(0.94, 0.78, 0.45, 1),
            halign="left",
            valign="middle",
            shorten=True,
            shorten_from="right",
        )
        self.notice_lbl.bind(size=lambda inst, val: setattr(inst, "text_size", val))
        ctrl2.add_widget(self.notice_lbl)

        z_out = Button(
            text="−", font_size="28sp", bold=True, size_hint_x=None, width=82,
            background_color=(0.16, 0.22, 0.32, 1),
        )
        z_out.bind(on_release=lambda *_a: self.map_canvas.change_zoom(-1))
        z_in = Button(
            text="+", font_size="28sp", bold=True, size_hint_x=None, width=82,
            background_color=(0.16, 0.22, 0.32, 1),
        )
        z_in.bind(on_release=lambda *_a: self.map_canvas.change_zoom(1))
        ctrl2.add_widget(z_out)
        ctrl2.add_widget(z_in)
        root.add_widget(ctrl2)

        # Map viewport + overlay colorbar
        map_wrap = FloatLayout(size_hint=(1, 1))
        self.map_canvas = GpsTrackCanvas(size_hint=(1, 1), pos_hint={"x": 0, "y": 0})
        map_wrap.add_widget(self.map_canvas)

        cb_box = BoxLayout(
            orientation="vertical",
            padding=[14, 8],
            spacing=5,
            size_hint=(None, None),
            size=(260, 76),
            pos_hint={"right": 0.985, "y": 0.025},
        )
        with cb_box.canvas.before:
            Color(0.06, 0.07, 0.09, 0.90)
            self._cb_bg = RoundedRectangle(pos=cb_box.pos, size=cb_box.size, radius=[10])
            Color(0.24, 0.29, 0.38, 0.95)
            self._cb_border = Line(
                rounded_rectangle=(cb_box.x, cb_box.y, cb_box.width, cb_box.height, 10), width=1.1
            )
        cb_box.bind(pos=self._sync_cb_bg, size=self._sync_cb_bg)

        self.cb_title = Label(
            text="Engine RPM", font_size="14sp", bold=True, size_hint_y=None, height=20, halign="left"
        )
        self.cb_title.bind(size=lambda inst, val: setattr(inst, "text_size", val))
        self.cb_grad = JetColorbarWidget(size_hint=(1, None), height=12)
        tick_row = BoxLayout(orientation="horizontal", size_hint_y=None, height=18)
        self.cb_min = Label(text="0", font_size="13sp", color=(0.76, 0.80, 0.88, 1), halign="left")
        self.cb_mid = Label(text="0", font_size="13sp", color=(0.76, 0.80, 0.88, 1), halign="center")
        self.cb_max = Label(text="0", font_size="13sp", color=(0.76, 0.80, 0.88, 1), halign="right")
        for lbl in (self.cb_min, self.cb_mid, self.cb_max):
            lbl.bind(size=lambda inst, val: setattr(inst, "text_size", val))
            tick_row.add_widget(lbl)
        cb_box.add_widget(self.cb_title)
        cb_box.add_widget(self.cb_grad)
        cb_box.add_widget(tick_row)
        map_wrap.add_widget(cb_box)
        root.add_widget(map_wrap)

        self.add_widget(root)
        self._sync_metric_buttons()
        self._load_current_file()

    def _sync_bg(self, instance, *_args):
        self._bg.pos = instance.pos
        self._bg.size = instance.size
        self._bg_border.rounded_rectangle = (instance.x, instance.y, instance.width, instance.height, 16)

    def _sync_cb_bg(self, instance, *_args):
        self._cb_bg.pos = instance.pos
        self._cb_bg.size = instance.size
        self._cb_border.rounded_rectangle = (instance.x, instance.y, instance.width, instance.height, 10)

    def _show_notice(self, text):
        self.notice_lbl.text = text or ""

    def _sync_metric_buttons(self):
        for k, b in self.metric_btns.items():
            b.background_color = (0.85, 0.17, 0.17, 1) if k == self._metric else (0.14, 0.18, 0.25, 1)

    def _update_colorbar(self):
        labels = {"RPM": "Engine RPM", "Speed_kmh": "Speed (km/h)", "TPS_pct": "TPS (%)"}
        lo, hi = self.map_canvas.get_metric_range()
        self.cb_title.text = labels.get(self._metric, self._metric)
        self.cb_min.text = f"{int(round(lo))}"
        self.cb_mid.text = f"{int(round((lo + hi) * 0.5))}"
        self.cb_max.text = f"{int(round(hi))}"

    def _set_metric(self, key):
        self._metric = key
        self._sync_metric_buttons()
        self.map_canvas.set_metric(key)
        self._update_colorbar()

    def _toggle_gears(self, *_args):
        self._show_gears = not self._show_gears
        self.gears_btn.text = "Gears: ON" if self._show_gears else "Gears: OFF"
        self.gears_btn.background_color = (
            (0.20, 0.44, 0.24, 1) if self._show_gears else (0.20, 0.22, 0.28, 1)
        )
        self.map_canvas.set_show_gears(self._show_gears)

    def _toggle_basemap(self, *_args):
        order = ("off", "esri_street", "osm")
        idx = (order.index(self._basemap) + 1) % len(order) if self._basemap in order else 0
        self._basemap = order[idx]
        labels = {"off": "Map: OFF", "esri_street": "Map: Esri", "osm": "Map: OSM"}
        self.map_btn.text = labels[self._basemap]
        self.map_btn.background_color = (
            (0.20, 0.22, 0.28, 1) if self._basemap == "off" else (0.16, 0.36, 0.56, 1)
        )
        self.map_canvas.set_basemap(self._basemap)

    def _step_file(self, delta):
        if not self.log_entries:
            return
        self.current_idx = (self.current_idx + delta) % len(self.log_entries)
        self._load_current_file()

    def _load_current_file(self):
        multi = len(self.log_entries) > 1
        self.prev_file_btn.disabled = not multi
        self.next_file_btn.disabled = not multi
        if not self.log_entries:
            self.title_lbl.text = "GPS Track Viewer — No CSV logs found"
            self._show_notice("Record a ride with Logging ON to generate a CSV log.")
            self.map_canvas.set_data([], metric=self._metric, show_gears=self._show_gears)
            return

        entry = self.log_entries[self.current_idx]
        self.title_lbl.text = f"GPS Track ({self.current_idx + 1}/{len(self.log_entries)}): {entry['name']}"
        try:
            text = read_log_text(entry)
            ds = parse_telemetry_csv(text)
            self._rows = ds["rows"]
            self.map_canvas.set_data(
                self._rows, metric=self._metric, show_gears=self._show_gears, fit=True
            )
            Clock.schedule_once(lambda _dt: self.map_canvas.fit_route(), 0.08)
            self._update_colorbar()
            if len(self.map_canvas.pts) < 2:
                self._show_notice("No valid non-zero GPS coordinates found in this CSV.")
            else:
                self._show_notice(
                    f"{len(self.map_canvas.pts)} GPS points loaded — drag to pan, +/- to zoom."
                )
        except Exception as e:
            self._rows = []
            self.map_canvas.set_data([], metric=self._metric, show_gears=self._show_gears)
            self._show_notice(f"Failed to load log: {e}")


# ---------------------------------------------------------------------------
# 3D AFR Surface & 2D Heatmap Viewer (matching HTML dashboard math & bins)
# ---------------------------------------------------------------------------
class Afr3DWidget(Widget):
    """Interactive drag-to-orbit 3D surface plot (RPM x TPS x Base AFR) rendered in pure Kivy."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.surf_z = None
        self.pts = []
        self.stoich = 14.7
        self.yaw = -38.0
        self.pitch = 28.0
        self.zoom = 1.0
        self._touch_last = None
        self._tex_cache = {}
        self.bind(pos=self._redraw, size=self._redraw)

    def set_surface(self, surf_z, pts, stoich=14.7):
        self.surf_z = surf_z
        self.pts = pts or []
        self.stoich = float(stoich)
        self._redraw()

    def reset_view(self):
        self.yaw = -38.0
        self.pitch = 28.0
        self.zoom = 1.0
        self._redraw()

    def change_zoom(self, factor):
        self.zoom = max(0.55, min(2.2, self.zoom * factor))
        self._redraw()

    def on_touch_down(self, touch):
        if self.collide_point(*touch.pos):
            if touch.is_mouse_scrolling:
                self.change_zoom(1.12 if touch.button == "scrolldown" else 0.89)
                return True
            touch.grab(self)
            self._touch_last = touch.pos
            return True
        return super().on_touch_down(touch)

    def on_touch_move(self, touch):
        if touch.grab_current is self and self._touch_last is not None:
            dx = touch.x - self._touch_last[0]
            dy = touch.y - self._touch_last[1]
            self._touch_last = touch.pos
            self.yaw += dx * 0.45
            self.pitch = max(5.0, min(82.0, self.pitch - dy * 0.35))
            self._redraw()
            return True
        return super().on_touch_move(touch)

    def on_touch_up(self, touch):
        if touch.grab_current is self:
            touch.ungrab(self)
            self._touch_last = None
            return True
        return super().on_touch_up(touch)

    def _get_tex(self, text, font_size=11, color=(0.82, 0.86, 0.92, 1)):
        key = (text, font_size, color)
        tex = self._tex_cache.get(key)
        if tex is None:
            tex = _make_text_texture(text, font_size=font_size, color=color, bold=False)
            self._tex_cache[key] = tex
        return tex

    def _project(self, nx, ny, nz, cx, cy, scale):
        yr = math.radians(self.yaw)
        pr = math.radians(self.pitch)
        # Rotate around Z (yaw)
        x1 = nx * math.cos(yr) - ny * math.sin(yr)
        y1 = nx * math.sin(yr) + ny * math.cos(yr)
        z1 = nz
        # Rotate around X (pitch)
        y2 = y1 * math.cos(pr) - z1 * math.sin(pr)
        z2 = y1 * math.sin(pr) + z1 * math.cos(pr)
        dist = 4.6
        persp = dist / max(1.2, dist + y2)
        return cx + x1 * scale * persp, cy + z2 * scale * persp, y2

    def _redraw(self, *_args):
        self.canvas.clear()
        if self.width <= 10 or self.height <= 10:
            return
        x0, y0 = self.pos
        w, h = self.size
        cx, cy = self.center
        scale = min(w, h) * 0.36 * self.zoom
        z_lo = self.stoich - 1.2
        z_hi = self.stoich + 1.2
        z_span = max(1e-6, z_hi - z_lo)

        n_rpm = len(RPM_LABELS)
        n_tps = len(TPS_LABELS)

        def norm_x(ri):
            return (ri / float(n_rpm - 1)) * 2.0 - 1.0

        def norm_y(ti):
            return (ti / float(n_tps - 1)) * 2.0 - 1.0

        def norm_z(val):
            clamped = max(z_lo, min(z_hi, val))
            return ((clamped - z_lo) / z_span) * 1.35 - 0.675

        with self.canvas:
            ScissorPush(x=int(x0), y=int(y0), width=int(w), height=int(h))
            Color(0.07, 0.082, 0.106, 1.0)
            Rectangle(pos=(x0, y0), size=(w, h))

            # Draw floor grid at z = z_lo
            Color(0.20, 0.24, 0.32, 0.85)
            for ri in range(n_rpm):
                p1 = self._project(norm_x(ri), -1.0, -0.675, cx, cy, scale)
                p2 = self._project(norm_x(ri), 1.0, -0.675, cx, cy, scale)
                Line(points=[p1[0], p1[1], p2[0], p2[1]], width=0.8)
            for ti in range(n_tps):
                p1 = self._project(-1.0, norm_y(ti), -0.675, cx, cy, scale)
                p2 = self._project(1.0, norm_y(ti), -0.675, cx, cy, scale)
                Line(points=[p1[0], p1[1], p2[0], p2[1]], width=0.8)

            # Vertical corner axes
            Color(0.32, 0.38, 0.48, 0.9)
            for ax_x, ax_y in ((-1.0, -1.0), (1.0, -1.0), (-1.0, 1.0)):
                pb = self._project(ax_x, ax_y, -0.675, cx, cy, scale)
                pt = self._project(ax_x, ax_y, 0.675, cx, cy, scale)
                Line(points=[pb[0], pb[1], pt[0], pt[1]], width=0.9)

            # Stoich reference plane outline (z = stoich)
            Color(0.95, 0.95, 0.95, 0.22)
            sp = [
                self._project(-1, -1, 0, cx, cy, scale),
                self._project(1, -1, 0, cx, cy, scale),
                self._project(1, 1, 0, cx, cy, scale),
                self._project(-1, 1, 0, cx, cy, scale),
            ]
            Line(
                points=[sp[0][0], sp[0][1], sp[1][0], sp[1][1], sp[2][0], sp[2][1], sp[3][0], sp[3][1]],
                close=True,
                width=0.9,
            )

            # Build surface quads sorted back-to-front (painter's algorithm)
            quads = []
            if self.surf_z:
                for ti in range(n_tps - 1):
                    for ri in range(n_rpm - 1):
                        v00 = self.surf_z[ti][ri]
                        v10 = self.surf_z[ti][ri + 1]
                        v11 = self.surf_z[ti + 1][ri + 1]
                        v01 = self.surf_z[ti + 1][ri]
                        if v00 is None or v10 is None or v11 is None or v01 is None:
                            continue
                        p00 = self._project(norm_x(ri), norm_y(ti), norm_z(v00), cx, cy, scale)
                        p10 = self._project(norm_x(ri + 1), norm_y(ti), norm_z(v10), cx, cy, scale)
                        p11 = self._project(norm_x(ri + 1), norm_y(ti + 1), norm_z(v11), cx, cy, scale)
                        p01 = self._project(norm_x(ri), norm_y(ti + 1), norm_z(v01), cx, cy, scale)
                        depth = (p00[2] + p10[2] + p11[2] + p01[2]) * 0.25
                        avg_v = (v00 + v10 + v11 + v01) * 0.25
                        t_col = (avg_v - (self.stoich - 1.0)) / 2.0
                        quads.append((depth, p00, p10, p11, p01, t_col))

            quads.sort(key=lambda q: q[0], reverse=True)
            for _depth, p00, p10, p11, p01, t_col in quads:
                r, g, b, _ = rdbu_rev_color(t_col)
                Color(r, g, b, 0.86)
                Quad(points=[p00[0], p00[1], p10[0], p10[1], p11[0], p11[1], p01[0], p01[1]])
                Color(0.08, 0.10, 0.14, 0.45)
                Line(
                    points=[p00[0], p00[1], p10[0], p10[1], p11[0], p11[1], p01[0], p01[1]],
                    close=True,
                    width=0.9,
                )

            # Valid closed-loop cell yellow dots (matching HTML scatter3d markers)
            for ri, ti, afr, _trim, _cnt in self.pts:
                px, py, _d = self._project(norm_x(ri), norm_y(ti), norm_z(afr), cx, cy, scale)
                Color(0.07, 0.07, 0.07, 1.0)
                Ellipse(pos=(px - 6.5, py - 6.5), size=(13, 13))
                Color(1.0, 0.827, 0.24, 1.0)
                Ellipse(pos=(px - 5.0, py - 5.0), size=(10, 10))

            # Axis labels
            label_specs = [
                (0.0, -1.24, -0.675, "RPM (<1.5k → 4.5k+)", (0.85, 0.90, 0.98, 1)),
                (1.26, 0.0, -0.675, "TPS % (11 → 30+)", (0.85, 0.90, 0.98, 1)),
                (-1.08, -1.08, 0.78, f"Base AFR ({z_lo:.1f}–{z_hi:.1f})", (0.98, 0.86, 0.42, 1)),
                (-1.0, -1.16, -0.675, RPM_LABELS[0], (0.65, 0.72, 0.82, 1)),
                (1.0, -1.16, -0.675, RPM_LABELS[-1], (0.65, 0.72, 0.82, 1)),
                (1.16, -1.0, -0.675, TPS_LABELS[0], (0.65, 0.72, 0.82, 1)),
                (1.16, 1.0, -0.675, TPS_LABELS[-1], (0.65, 0.72, 0.82, 1)),
            ]
            Color(1, 1, 1, 1)
            for lx, ly, lz, txt, col in label_specs:
                sx, sy, _d = self._project(lx, ly, lz, cx, cy, scale)
                tex = self._get_tex(txt, font_size=14, color=col)
                Rectangle(texture=tex, pos=(sx - tex.width * 0.5, sy - tex.height * 0.5), size=tex.size)

            # Small RdBu legend inside top-right of 3D viewport
            lg_w = 180
            lg_x = x0 + w - lg_w - 18
            lg_y = y0 + h - 40
            steps = 20
            sw = lg_w / float(steps)
            for i in range(steps):
                Color(*rdbu_rev_color(i / float(steps - 1)))
                Rectangle(pos=(lg_x + i * sw, lg_y), size=(sw + 0.5, 13))
            Color(1, 1, 1, 1)
            t_rich = self._get_tex(f"{self.stoich - 1.0:.1f} Rich", 13, (0.60, 0.82, 1.0, 1))
            t_lean = self._get_tex(f"{self.stoich + 1.0:.1f} Lean", 13, (1.0, 0.62, 0.62, 1))
            Rectangle(texture=t_rich, pos=(lg_x, lg_y - 18), size=t_rich.size)
            Rectangle(texture=t_lean, pos=(lg_x + lg_w - t_lean.width, lg_y - 18), size=t_lean.size)

            ScissorPop()


class AfrHeatmapWidget(Widget):
    """2D Heatmap for Base AFR (RdBu reversed) or Driving Coverage (Blues)."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.matrix = None
        self.mode = "afr"  # "afr" or "coverage"
        self.stoich = 14.7
        self._tex_cache = {}
        self.bind(pos=self._redraw, size=self._redraw)

    def set_data(self, matrix, mode="afr", stoich=14.7):
        self.matrix = matrix
        self.mode = mode
        self.stoich = float(stoich)
        self._redraw()

    def _get_tex(self, text, font_size=12, color=(1, 1, 1, 1), bold=False):
        key = (text, font_size, color, bold)
        tex = self._tex_cache.get(key)
        if tex is None:
            tex = _make_text_texture(text, font_size=font_size, color=color, bold=bold)
            self._tex_cache[key] = tex
        return tex

    def _redraw(self, *_args):
        self.canvas.clear()
        if self.width <= 20 or self.height <= 20:
            return
        x0, y0 = self.pos
        w, h = self.size
        pad_l = 78.0
        pad_r = 20.0
        pad_t = 22.0
        pad_b = 42.0
        gw = max(40.0, w - pad_l - pad_r)
        gh = max(40.0, h - pad_t - pad_b)

        n_rpm = len(RPM_LABELS)
        n_tps = len(TPS_LABELS)
        cw = gw / float(n_tps)
        ch = gh / float(n_rpm)

        max_cov = 1
        if self.mode == "coverage" and self.matrix:
            for row in self.matrix:
                for val in row:
                    if val and val > max_cov:
                        max_cov = val

        with self.canvas:
            Color(0.07, 0.082, 0.106, 1.0)
            Rectangle(pos=(x0, y0), size=(w, h))

            for ri in range(n_rpm):
                for ti in range(n_tps):
                    cx_pos = x0 + pad_l + ti * cw
                    cy_pos = y0 + pad_b + ri * ch
                    val = self.matrix[ri][ti] if self.matrix else None
                    if self.mode == "coverage":
                        cnt = int(val or 0)
                        t = cnt / float(max(1, max_cov))
                        Color(*blues_rev_color(t))
                        Rectangle(pos=(cx_pos + 1, cy_pos + 1), size=(cw - 2, ch - 2))
                        txt_col = (0.06, 0.08, 0.12, 1) if t > 0.65 else (0.92, 0.96, 1.0, 1)
                        tex = self._get_tex(str(cnt), font_size=12, color=txt_col, bold=True)
                        Color(1, 1, 1, 1)
                        Rectangle(
                            texture=tex,
                            pos=(cx_pos + (cw - tex.width) * 0.5, cy_pos + (ch - tex.height) * 0.5),
                            size=tex.size,
                        )
                    else:
                        if val is None:
                            Color(0.11, 0.13, 0.17, 1.0)
                            Rectangle(pos=(cx_pos + 1, cy_pos + 1), size=(cw - 2, ch - 2))
                        else:
                            t = (val - (self.stoich - 1.0)) / 2.0
                            r, g, b, _ = rdbu_rev_color(t)
                            Color(r, g, b, 1.0)
                            Rectangle(pos=(cx_pos + 1, cy_pos + 1), size=(cw - 2, ch - 2))
                            lum = 0.299 * r + 0.587 * g + 0.114 * b
                            txt_col = (0.06, 0.07, 0.09, 1) if lum > 0.55 else (1, 1, 1, 1)
                            tex = self._get_tex(f"{val:.1f}", font_size=12, color=txt_col, bold=True)
                            Color(1, 1, 1, 1)
                            Rectangle(
                                texture=tex,
                                pos=(
                                    cx_pos + (cw - tex.width) * 0.5,
                                    cy_pos + (ch - tex.height) * 0.5,
                                ),
                                size=tex.size,
                            )

            # Axis tick labels
            Color(1, 1, 1, 1)
            for ti, lbl in enumerate(TPS_LABELS):
                tex = self._get_tex(lbl, font_size=11, color=(0.76, 0.80, 0.88, 1))
                Rectangle(
                    texture=tex,
                    pos=(x0 + pad_l + (ti + 0.5) * cw - tex.width * 0.5, y0 + pad_b - tex.height - 6),
                    size=tex.size,
                )
            for ri, lbl in enumerate(RPM_LABELS):
                tex = self._get_tex(lbl, font_size=11, color=(0.76, 0.80, 0.88, 1))
                Rectangle(
                    texture=tex,
                    pos=(x0 + pad_l - tex.width - 8, y0 + pad_b + (ri + 0.5) * ch - tex.height * 0.5),
                    size=tex.size,
                )
            tx_title = self._get_tex("TPS %", font_size=11, color=(0.90, 0.94, 1.0, 1), bold=True)
            Rectangle(
                texture=tx_title,
                pos=(x0 + pad_l + (gw - tx_title.width) * 0.5, y0 + 6),
                size=tx_title.size,
            )


class AfrViewerModal(ModalView):
    """Full-screen 3D AFR / 2D Heatmap / Driving Coverage viewer matching the HTML dashboard."""

    def __init__(self, log_entries=None, initial_entry=None, **kwargs):
        super().__init__(auto_dismiss=False, size_hint=(0.96, 0.94), **kwargs)
        self.log_entries = log_entries if log_entries is not None else list_log_files()
        self.current_idx = 0
        if initial_entry and self.log_entries:
            for i, e in enumerate(self.log_entries):
                if e["name"] == initial_entry["name"]:
                    self.current_idx = i
                    break

        self._rows = []
        self._analysis = None
        self._cyl = 1
        self._view = "3d"  # "3d", "2d", "cov"
        self._fill_stoich = True

        root = BoxLayout(orientation="vertical", padding=14, spacing=10)
        with root.canvas.before:
            Color(0.06, 0.07, 0.09, 0.99)
            self._bg = RoundedRectangle(pos=root.pos, size=root.size, radius=[16])
            Color(0.20, 0.25, 0.34, 1)
            self._bg_border = Line(
                rounded_rectangle=(root.x, root.y, root.width, root.height, 16), width=1.4
            )
        root.bind(pos=self._sync_bg, size=self._sync_bg)

        # Header (mobile touch targets)
        hdr = BoxLayout(orientation="horizontal", size_hint_y=None, height=74, spacing=10)
        self.title_lbl = Label(
            text="3D AFR Viewer",
            font_size="20sp",
            bold=True,
            color=(0.94, 0.96, 1.0, 1),
            halign="left",
            valign="middle",
            shorten=True,
            shorten_from="right",
        )
        self.title_lbl.bind(size=lambda inst, val: setattr(inst, "text_size", val))
        hdr.add_widget(self.title_lbl)

        self.prev_file_btn = Button(
            text="<", font_size="24sp", bold=True, size_hint=(None, 1), width=68,
            background_color=(0.14, 0.18, 0.26, 1),
        )
        self.prev_file_btn.bind(on_release=lambda *_a: self._step_file(-1))
        self.next_file_btn = Button(
            text=">", font_size="24sp", bold=True, size_hint=(None, 1), width=68,
            background_color=(0.14, 0.18, 0.26, 1),
        )
        self.next_file_btn.bind(on_release=lambda *_a: self._step_file(1))
        close_btn = Button(
            text="Close",
            font_size="20sp",
            size_hint=(None, 1),
            width=124,
            bold=True,
            background_color=(0.62, 0.15, 0.15, 1),
        )
        close_btn.bind(on_release=lambda *_a: self.dismiss())
        hdr.add_widget(self.prev_file_btn)
        hdr.add_widget(self.next_file_btn)
        hdr.add_widget(close_btn)
        root.add_widget(hdr)

        # Controls Row 1: Cylinder + View Mode + Reset + big Zoom buttons
        ctrl1 = BoxLayout(orientation="horizontal", size_hint_y=None, height=62, spacing=8)
        self.cyl1_btn = Button(text="Cyl 1", font_size="17sp", bold=True, size_hint_x=1)
        self.cyl1_btn.bind(on_release=lambda *_a: self._set_cyl(1))
        self.cyl2_btn = Button(text="Cyl 2", font_size="17sp", bold=True, size_hint_x=1)
        self.cyl2_btn.bind(on_release=lambda *_a: self._set_cyl(2))
        ctrl1.add_widget(self.cyl1_btn)
        ctrl1.add_widget(self.cyl2_btn)

        self.v3d_btn = Button(text="3D", font_size="17sp", bold=True, size_hint_x=0.85)
        self.v3d_btn.bind(on_release=lambda *_a: self._set_view("3d"))
        self.v2d_btn = Button(text="2D", font_size="17sp", bold=True, size_hint_x=0.85)
        self.v2d_btn.bind(on_release=lambda *_a: self._set_view("2d"))
        self.vcov_btn = Button(text="Cov", font_size="17sp", bold=True, size_hint_x=0.85)
        self.vcov_btn.bind(on_release=lambda *_a: self._set_view("cov"))
        ctrl1.add_widget(self.v3d_btn)
        ctrl1.add_widget(self.v2d_btn)
        ctrl1.add_widget(self.vcov_btn)

        reset_btn = Button(
            text="Reset", font_size="16sp", bold=True, size_hint_x=1,
            background_color=(0.14, 0.18, 0.26, 1),
        )
        reset_btn.bind(on_release=lambda *_a: self.plot_3d.reset_view())
        z_out = Button(
            text="−", font_size="28sp", bold=True, size_hint_x=None, width=82,
            background_color=(0.16, 0.22, 0.32, 1),
        )
        z_out.bind(on_release=lambda *_a: self.plot_3d.change_zoom(0.87))
        z_in = Button(
            text="+", font_size="28sp", bold=True, size_hint_x=None, width=82,
            background_color=(0.16, 0.22, 0.32, 1),
        )
        z_in.bind(on_release=lambda *_a: self.plot_3d.change_zoom(1.15))
        ctrl1.add_widget(reset_btn)
        ctrl1.add_widget(z_out)
        ctrl1.add_widget(z_in)
        root.add_widget(ctrl1)

        # Controls Row 2: AFR Parameters
        ctrl2 = BoxLayout(orientation="horizontal", size_hint_y=None, height=56, spacing=8)

        def make_num_input(label_txt, default_val, width=82):
            ctrl2.add_widget(
                Label(
                    text=label_txt,
                    font_size="15sp",
                    color=(0.76, 0.82, 0.90, 1),
                    size_hint_x=None,
                    width=64,
                    halign="right",
                    valign="middle",
                )
            )
            ti = TextInput(
                text=str(default_val),
                multiline=False,
                font_size="16sp",
                size_hint_x=None,
                width=width,
                background_color=(0.09, 0.11, 0.15, 1),
                foreground_color=(1, 1, 1, 1),
                padding=[10, 14, 10, 8],
            )
            ti.bind(on_text_validate=lambda *_a: self._recompute())
            ctrl2.add_widget(ti)
            return ti

        self.stoich_in = make_num_input("Stoich", "14.7", 82)
        self.oil_in = make_num_input("Oil°C", "55", 72)
        self.min_n_in = make_num_input("Min n", "6", 66)

        apply_btn = Button(
            text="Apply", font_size="16sp", bold=True, size_hint_x=None, width=104,
            background_color=(0.16, 0.30, 0.46, 1),
        )
        apply_btn.bind(on_release=lambda *_a: self._recompute())
        ctrl2.add_widget(apply_btn)

        self.fill_btn = Button(
            text="Fill: ON", font_size="16sp", bold=True, size_hint_x=None, width=116,
            background_color=(0.20, 0.44, 0.24, 1),
        )
        self.fill_btn.bind(on_release=self._toggle_fill)
        ctrl2.add_widget(self.fill_btn)
        ctrl2.add_widget(Widget())
        root.add_widget(ctrl2)

        self.notice_lbl = Label(
            text="",
            font_size="14sp",
            color=(0.94, 0.78, 0.45, 1),
            size_hint_y=None,
            height=0,
            opacity=0,
            halign="left",
            valign="middle",
        )
        self.notice_lbl.bind(size=lambda inst, val: setattr(inst, "text_size", val))
        root.add_widget(self.notice_lbl)

        self.plot_holder = FloatLayout(size_hint=(1, 1))
        self.plot_3d = Afr3DWidget(size_hint=(1, 1), pos_hint={"x": 0, "y": 0})
        self.plot_hm = AfrHeatmapWidget(size_hint=(1, 1), pos_hint={"x": 0, "y": 0})
        self.plot_holder.add_widget(self.plot_3d)
        root.add_widget(self.plot_holder)

        self.add_widget(root)
        self._sync_toggle_styles()
        self._load_current_file()

    def _sync_bg(self, instance, *_args):
        self._bg.pos = instance.pos
        self._bg.size = instance.size
        self._bg_border.rounded_rectangle = (instance.x, instance.y, instance.width, instance.height, 16)

    def _show_notice(self, text):
        if text:
            self.notice_lbl.text = text
            self.notice_lbl.height = 32
            self.notice_lbl.opacity = 1
        else:
            self.notice_lbl.text = ""
            self.notice_lbl.height = 0
            self.notice_lbl.opacity = 0

    def _sync_toggle_styles(self):
        self.cyl1_btn.background_color = (0.85, 0.17, 0.17, 1) if self._cyl == 1 else (0.14, 0.18, 0.25, 1)
        self.cyl2_btn.background_color = (0.85, 0.17, 0.17, 1) if self._cyl == 2 else (0.14, 0.18, 0.25, 1)
        self.v3d_btn.background_color = (0.12, 0.44, 0.85, 1) if self._view == "3d" else (0.14, 0.18, 0.25, 1)
        self.v2d_btn.background_color = (0.12, 0.44, 0.85, 1) if self._view == "2d" else (0.14, 0.18, 0.25, 1)
        self.vcov_btn.background_color = (0.12, 0.44, 0.85, 1) if self._view == "cov" else (0.14, 0.18, 0.25, 1)
        self.fill_btn.text = "Fill: ON" if self._fill_stoich else "Fill: OFF"
        self.fill_btn.background_color = (0.20, 0.44, 0.24, 1) if self._fill_stoich else (0.20, 0.22, 0.28, 1)

    def _set_cyl(self, cyl):
        self._cyl = cyl
        self._sync_toggle_styles()
        self._refresh_plot()

    def _set_view(self, view):
        self._view = view
        self._sync_toggle_styles()
        self.plot_holder.clear_widgets()
        self.plot_holder.add_widget(self.plot_3d if view == "3d" else self.plot_hm)
        self._refresh_plot()

    def _toggle_fill(self, *_args):
        self._fill_stoich = not self._fill_stoich
        self._sync_toggle_styles()
        self._recompute()

    def _read_params(self):
        try:
            stoich = max(12.0, min(16.0, float(self.stoich_in.text.strip())))
        except Exception:
            stoich = 14.7
        try:
            min_oil = max(0.0, min(120.0, float(self.oil_in.text.strip())))
        except Exception:
            min_oil = 55.0
        try:
            min_samples = max(1, min(50, int(float(self.min_n_in.text.strip()))))
        except Exception:
            min_samples = 6
        return stoich, min_oil, min_samples

    def _step_file(self, delta):
        if not self.log_entries:
            return
        self.current_idx = (self.current_idx + delta) % len(self.log_entries)
        self._load_current_file()

    def _load_current_file(self):
        multi = len(self.log_entries) > 1
        self.prev_file_btn.disabled = not multi
        self.next_file_btn.disabled = not multi
        if not self.log_entries:
            self.title_lbl.text = "3D AFR Viewer — No CSV logs found"
            self._rows = []
            self._analysis = None
            self._show_notice("Record a ride with Logging ON to generate a CSV log.")
            self.plot_3d.set_surface(None, [], 14.7)
            self.plot_hm.set_data(None, "afr", 14.7)
            return

        entry = self.log_entries[self.current_idx]
        self.title_lbl.text = f"3D AFR ({self.current_idx + 1}/{len(self.log_entries)}): {entry['name']}"
        try:
            text = read_log_text(entry)
            ds = parse_telemetry_csv(text)
            self._rows = ds["rows"]
            self._recompute()
        except Exception as e:
            self._rows = []
            self._analysis = None
            self._show_notice(f"Failed to load log: {e}")

    def _recompute(self):
        if not self._rows:
            return
        stoich, min_oil, min_samples = self._read_params()
        self._analysis = compute_afr_analysis(
            self._rows,
            stoich=stoich,
            min_oil=min_oil,
            min_samples=min_samples,
            fill_stoich=self._fill_stoich,
        )
        self._stoich = stoich
        self._min_oil = min_oil
        self._min_samples = min_samples
        self._refresh_plot()

    def _refresh_plot(self):
        if not self._analysis:
            return
        a = self._analysis
        cyl = a["cyl1"] if self._cyl == 1 else a["cyl2"]
        if not a["has_stft"]:
            self._show_notice(
                "STFT1_pct / STFT2_pct missing in this CSV — switch to Cov view for driving coverage."
            )
        elif not cyl["pts"]:
            self._show_notice(
                f"Cyl {self._cyl}: 0 cells met Oil ≥ {self._min_oil:.0f}°C & n ≥ {self._min_samples} "
                f"(closed-loop rows C1={a['cyl1']['closed_count']}, C2={a['cyl2']['closed_count']})."
            )
        else:
            self._show_notice(
                f"Cyl {self._cyl}: {len(cyl['pts'])} valid closed-loop cells "
                f"({a['run_count']} filtered rows) — drag to orbit 3D."
            )

        if self._view == "3d":
            self.plot_3d.set_surface(cyl["surf_z"], cyl["pts"], stoich=self._stoich)
        elif self._view == "2d":
            self.plot_hm.set_data(cyl["afr2d"], mode="afr", stoich=self._stoich)
        else:
            self.plot_hm.set_data(a["cov_z"], mode="coverage", stoich=self._stoich)


# ---------------------------------------------------------------------------
# Log Files Modal (list + Share / GPS / 3D AFR per log)
# ---------------------------------------------------------------------------
class LogFilesModal(ModalView):
    """Lists all saved CSV logs as spacious 2-row cards with GPS, AFR, and Share buttons."""

    def __init__(self, **kwargs):
        super().__init__(auto_dismiss=True, size_hint=(0.92, 0.88), **kwargs)
        self.entries = []

        root = BoxLayout(orientation="vertical", padding=18, spacing=12)
        with root.canvas.before:
            Color(0.06, 0.08, 0.12, 0.99)
            self._bg = RoundedRectangle(pos=root.pos, size=root.size, radius=[16])
            Color(0.22, 0.34, 0.48, 0.95)
            self._bg_border = Line(
                rounded_rectangle=(root.x, root.y, root.width, root.height, 16), width=1.4
            )
        root.bind(pos=self._sync_bg, size=self._sync_bg)

        hdr = BoxLayout(orientation="horizontal", size_hint_y=None, height=70, spacing=10)
        title = Label(
            text="Log Files & Share",
            font_size="22sp",
            bold=True,
            color=(1, 1, 1, 1),
            halign="left",
            valign="middle",
        )
        title.bind(size=lambda inst, val: setattr(inst, "text_size", val))
        refresh_btn = Button(
            text="Refresh", font_size="18sp", bold=True, size_hint=(None, 1), width=130,
            background_color=(0.16, 0.28, 0.42, 1),
        )
        refresh_btn.bind(on_release=lambda *_a: self.populate())
        close_btn = Button(
            text="Close",
            font_size="18sp",
            size_hint=(None, 1),
            width=118,
            bold=True,
            background_color=(0.62, 0.15, 0.15, 1),
        )
        close_btn.bind(on_release=lambda *_a: self.dismiss())
        hdr.add_widget(title)
        hdr.add_widget(refresh_btn)
        hdr.add_widget(close_btn)
        root.add_widget(hdr)

        self.status_lbl = Label(
            text="",
            font_size="15sp",
            color=(0.70, 0.84, 0.98, 1),
            size_hint_y=None,
            height=34,
            halign="left",
            valign="middle",
        )
        self.status_lbl.bind(size=lambda inst, val: setattr(inst, "text_size", val))
        root.add_widget(self.status_lbl)

        scroll = ScrollView(size_hint=(1, 1))
        self.list_box = BoxLayout(orientation="vertical", size_hint_y=None, spacing=12)
        self.list_box.bind(minimum_height=self.list_box.setter("height"))
        scroll.add_widget(self.list_box)
        root.add_widget(scroll)

        self.add_widget(root)
        self.populate()

    def _sync_bg(self, instance, *_args):
        self._bg.pos = instance.pos
        self._bg.size = instance.size
        self._bg_border.rounded_rectangle = (instance.x, instance.y, instance.width, instance.height, 16)

    def populate(self):
        self.list_box.clear_widgets()
        self.entries = list_log_files()
        if not self.entries:
            self.status_lbl.text = "No CSV logs found yet."
            self.list_box.add_widget(
                Label(
                    text="No hypermotard_fastlog_*.csv files found.\nEnable Logging while connected to record a ride.",
                    font_size="18sp",
                    color=(0.68, 0.72, 0.80, 1),
                    halign="center",
                    valign="middle",
                    size_hint_y=None,
                    height=150,
                )
            )
            return

        self.status_lbl.text = f"{len(self.entries)} log file(s) found — tap Share for Email / OneDrive."
        for entry in self.entries:
            card = BoxLayout(
                orientation="vertical",
                size_hint_y=None,
                height=142,
                padding=[16, 12],
                spacing=10,
            )
            with card.canvas.before:
                Color(0.11, 0.14, 0.21, 0.96)
                bg = RoundedRectangle(pos=card.pos, size=card.size, radius=[12])
                Color(0.22, 0.29, 0.40, 0.85)
                bd = Line(rounded_rectangle=(card.x, card.y, card.width, card.height, 12), width=1.0)
            card.bind(
                pos=lambda inst, _v, r=bg, b=bd: (
                    setattr(r, "pos", inst.pos),
                    setattr(b, "rounded_rectangle", (inst.x, inst.y, inst.width, inst.height, 12)),
                ),
                size=lambda inst, _v, r=bg, b=bd: (
                    setattr(r, "size", inst.size),
                    setattr(b, "rounded_rectangle", (inst.x, inst.y, inst.width, inst.height, 12)),
                ),
            )

            dt_txt = ""
            if entry["mtime"] > 0:
                try:
                    dt_txt = datetime.fromtimestamp(entry["mtime"]).strftime("%Y-%m-%d %H:%M")
                except Exception:
                    dt_txt = ""
            meta = " • ".join(
                bit for bit in (_format_bytes(entry["size"]), dt_txt, entry["source"]) if bit
            )
            lbl = Label(
                text=f"[b]{escape_markup(entry['name'])}[/b]\n[size=13sp][color=9aa4b2]{escape_markup(meta)}[/color][/size]",
                markup=True,
                font_size="17sp",
                line_height=1.18,
                halign="left",
                valign="middle",
                size_hint_y=None,
                height=56,
            )
            lbl.bind(size=lambda inst, val: setattr(inst, "text_size", val))
            card.add_widget(lbl)

            btn_row = BoxLayout(
                orientation="horizontal",
                size_hint_y=None,
                height=54,
                spacing=12,
            )
            gps_btn = Button(
                text="GPS",
                font_size="17sp",
                bold=True,
                size_hint_x=1,
                background_color=(0.14, 0.38, 0.28, 1),
            )
            gps_btn.bind(on_release=lambda _b, e=entry: self._open_gps(e))
            afr_btn = Button(
                text="AFR",
                font_size="17sp",
                bold=True,
                size_hint_x=1,
                background_color=(0.48, 0.22, 0.16, 1),
            )
            afr_btn.bind(on_release=lambda _b, e=entry: self._open_afr(e))
            share_btn = Button(
                text="Share",
                font_size="17sp",
                bold=True,
                size_hint_x=1,
                background_color=(0.16, 0.44, 0.76, 1),
            )
            share_btn.bind(on_release=lambda _b, e=entry: self._on_share(e))

            btn_row.add_widget(gps_btn)
            btn_row.add_widget(afr_btn)
            btn_row.add_widget(share_btn)
            card.add_widget(btn_row)
            self.list_box.add_widget(card)

    def _on_share(self, entry):
        _ok, msg = share_log_entry(entry)
        self.status_lbl.text = msg

    def _open_gps(self, entry):
        self.dismiss()
        GpsTrackModal(log_entries=self.entries, initial_entry=entry).open()

    def _open_afr(self, entry):
        self.dismiss()
        AfrViewerModal(log_entries=self.entries, initial_entry=entry).open()


# ---------------------------------------------------------------------------
# Menu Overlay (anchored bottom-left)
# ---------------------------------------------------------------------------
class MenuOverlayModal(ModalView):
    """Spacious mobile-friendly overlay menu opened from the bottom-left settings button."""

    def __init__(
        self,
        bt_label=NO_ADAPTER_LABEL,
        on_open_logs=None,
        on_open_bt=None,
        on_open_gps=None,
        on_open_afr=None,
        **kwargs,
    ):
        super().__init__(
            auto_dismiss=True,
            size_hint=(0.66, 0.84),
            pos_hint={"x": 0.025, "center_y": 0.50},
            background_color=(0, 0, 0, 0.52),
            **kwargs,
        )

        root = BoxLayout(orientation="vertical", padding=[22, 18], spacing=14)
        with root.canvas.before:
            Color(0.06, 0.09, 0.14, 0.99)
            self._bg = RoundedRectangle(pos=root.pos, size=root.size, radius=[20])
            Color(0.24, 0.42, 0.62, 0.95)
            self._bg_border = Line(
                rounded_rectangle=(root.x, root.y, root.width, root.height, 20), width=1.6
            )
        root.bind(pos=self._sync_bg, size=self._sync_bg)

        hdr_row = BoxLayout(orientation="horizontal", size_hint_y=None, height=56, spacing=12)
        hdr = Label(
            text="Settings & Tools",
            font_size="24sp",
            bold=True,
            color=(0.92, 0.96, 1.0, 1),
            halign="left",
            valign="middle",
        )
        hdr.bind(size=lambda inst, val: setattr(inst, "text_size", val))
        close_btn = Button(
            text="Close",
            font_size="18sp",
            bold=True,
            size_hint=(None, 1),
            width=116,
            background_color=(0.24, 0.28, 0.36, 1),
        )
        close_btn.bind(on_release=lambda *_a: self.dismiss())
        hdr_row.add_widget(hdr)
        hdr_row.add_widget(close_btn)
        root.add_widget(hdr_row)

        scroll = ScrollView(size_hint=(1, 1))
        opts_box = BoxLayout(orientation="vertical", size_hint_y=None, spacing=14)
        opts_box.bind(minimum_height=opts_box.setter("height"))
        scroll.add_widget(opts_box)
        root.add_widget(scroll)

        def add_option(title, subtitle, bg_col, callback):
            btn = Button(
                text=(
                    f"[b]{escape_markup(title)}[/b]\n"
                    f"[size=15sp][color=cbd5e1]{escape_markup(subtitle)}[/color][/size]"
                ),
                markup=True,
                font_size="21sp",
                line_height=1.22,
                halign="left",
                valign="middle",
                padding=[22, 16],
                size_hint_y=None,
                height=116,
                background_color=bg_col,
                color=(1, 1, 1, 1),
            )
            btn.bind(
                size=lambda inst, val: setattr(
                    inst, "text_size", (max(20, val[0] - 44), max(20, val[1] - 24))
                )
            )

            def _tap(_b):
                self.dismiss()
                if callable(callback):
                    Clock.schedule_once(lambda _dt: callback(), 0.05)

            btn.bind(on_release=_tap)
            opts_box.add_widget(btn)

        add_option(
            "Log Files & Share",
            "Browse CSV logs • Share via Email or OneDrive",
            (0.12, 0.25, 0.40, 1),
            on_open_logs,
        )
        add_option(
            "Bluetooth Adapter",
            f"Active: {bt_label}",
            (0.12, 0.21, 0.34, 1),
            on_open_bt,
        )
        add_option(
            "GPS Track Viewer",
            "Route plot • RPM / Speed / TPS + gears",
            (0.11, 0.28, 0.23, 1),
            on_open_gps,
        )
        add_option(
            "3D AFR Viewer",
            "3D surface • 2D heatmap • Coverage",
            (0.34, 0.14, 0.17, 1),
            on_open_afr,
        )

        self.add_widget(root)

    def _sync_bg(self, instance, *_args):
        self._bg.pos = instance.pos
        self._bg.size = instance.size
        self._bg_border.rounded_rectangle = (instance.x, instance.y, instance.width, instance.height, 20)


class BluetoothIconButton(ButtonBehavior, Widget):
    """Small clickable Bluetooth rune button for changing the active device."""

    has_device = BooleanProperty(False)

    def __init__(self, on_click=None, **kwargs):
        super().__init__(**kwargs)
        self._on_click = on_click
        self.size_hint = (None, None)
        self.size = (52, 52)
        self.bind(pos=self._redraw, size=self._redraw, has_device=self._redraw)
        self._redraw()

    def on_release(self):
        if callable(self._on_click):
            self._on_click()

    def _redraw(self, *_args):
        self.canvas.clear()
        if self.width <= 4 or self.height <= 4:
            return

        x, y = self.pos
        w, h = self.size
        cx, cy = self.center
        r = min(w, h) * 0.44

        with self.canvas:
            Color(0.08, 0.12, 0.19, 0.95)
            RoundedRectangle(pos=(x, y), size=(w, h), radius=[12])
            if self.has_device:
                Color(0.22, 0.68, 0.98, 0.95)
            else:
                Color(0.35, 0.40, 0.48, 0.85)
            Line(rounded_rectangle=(x, y, w, h, 12), width=1.3)

            # Standard Bluetooth rune geometry
            if self.has_device:
                Color(0.32, 0.82, 1.0, 1.0)
            else:
                Color(0.55, 0.60, 0.68, 0.9)

            top_y = cy + r * 0.72
            bot_y = cy - r * 0.72
            mid_y = cy
            left_x = cx - r * 0.36
            right_x = cx + r * 0.36
            lw = max(2.0, r * 0.14)

            Line(
                points=[
                    left_x,
                    cy - r * 0.34,
                    right_x,
                    cy + r * 0.28,
                    cx,
                    top_y,
                    cx,
                    bot_y,
                    right_x,
                    cy - r * 0.28,
                    left_x,
                    cy + r * 0.34,
                ],
                width=lw,
                joint="round",
                cap="round",
            )


class BluetoothPickerModal(ModalView):
    """Modal listing only device names plus 'No adapter'."""

    def __init__(self, on_device_chosen, **kwargs):
        super().__init__(auto_dismiss=False, size_hint=(0.65, 0.72), **kwargs)
        self.on_device_chosen = on_device_chosen

        root = BoxLayout(orientation="vertical", padding=16, spacing=12)
        with root.canvas.before:
            Color(0.07, 0.09, 0.14, 0.98)
            self._bg = Rectangle(pos=root.pos, size=root.size)
        root.bind(pos=self._sync_bg, size=self._sync_bg)

        title = Label(
            text="Select Bluetooth Device",
            font_size="22sp",
            bold=True,
            size_hint_y=None,
            height=44,
            color=(1, 1, 1, 1),
        )
        root.add_widget(title)

        scroll = ScrollView(size_hint=(1, 1))
        self.list_box = BoxLayout(
            orientation="vertical",
            size_hint_y=None,
            spacing=8,
        )
        self.list_box.bind(minimum_height=self.list_box.setter("height"))
        scroll.add_widget(self.list_box)
        root.add_widget(scroll)

        refresh_btn = Button(
            text="Refresh Paired Devices",
            size_hint_y=None,
            height=54,
            font_size="18sp",
            background_color=(0.18, 0.32, 0.48, 1),
        )
        refresh_btn.bind(on_release=lambda *_a: self.populate())
        root.add_widget(refresh_btn)

        self.add_widget(root)
        self.populate()

    def _sync_bg(self, instance, *_args):
        self._bg.pos = instance.pos
        self._bg.size = instance.size

    def _add_choice_button(self, label_text, mac_addr, is_no_adapter=False):
        btn = Button(
            text=label_text,
            font_size="20sp",
            bold=True,
            size_hint_y=None,
            height=68,
            background_color=(0.24, 0.20, 0.14, 1)
            if is_no_adapter
            else (0.12, 0.22, 0.34, 1),
            color=(1, 1, 1, 1),
        )
        btn.bind(
            on_release=lambda _b, name=label_text, mac=mac_addr: self._select(name, mac)
        )
        self.list_box.add_widget(btn)

    def populate(self):
        self.list_box.clear_widgets()
        self._add_choice_button(NO_ADAPTER_LABEL, None, is_no_adapter=True)

        paired = get_paired_bluetooth_devices()
        if not paired:
            self.list_box.add_widget(
                Label(
                    text="No paired devices found.\nPair your device in Android Bluetooth settings, or choose No adapter.",
                    font_size="16sp",
                    halign="center",
                    valign="middle",
                    size_hint_y=None,
                    height=110,
                )
            )
            return

        for device_name, mac_addr in paired:
            self._add_choice_button(device_name, mac_addr, is_no_adapter=False)

    def _select(self, name, mac):
        self.dismiss()
        if callable(self.on_device_chosen):
            self.on_device_chosen(name, mac)


class LoggingSwitch(ButtonBehavior, Widget):
    active = BooleanProperty(False)

    def __init__(self, on_toggle=None, **kwargs):
        super().__init__(**kwargs)
        self._on_toggle = on_toggle
        self.size_hint = (None, None)
        self.size = (330, 150)

        self.text_box = BoxLayout(
            orientation="vertical",
            size_hint=(None, None),
            size=(190, 96),
            padding=[0, 2, 0, 2],
        )

        self.sub_label = Label(
            text="LOGGING",
            size_hint_y=0.38,
            font_size="11sp",
            bold=True,
            color=(0.45, 0.45, 0.48, 1),
            halign="left",
            valign="bottom",
        )
        self.sub_label.bind(size=self.sub_label.setter("text_size"))

        self.state_label = Label(
            text="OFF",
            size_hint_y=0.62,
            font_size="20sp",
            bold=True,
            color=(0.55, 0.55, 0.58, 1),
            halign="left",
            valign="top",
        )
        self.state_label.bind(size=self.state_label.setter("text_size"))

        self.text_box.add_widget(self.sub_label)
        self.text_box.add_widget(self.state_label)
        self.add_widget(self.text_box)

        self.bind(
            pos=self.update_canvas,
            size=self.update_canvas,
            active=self._on_active_changed,
        )
        self.update_canvas()

    def _on_active_changed(self, *args):
        self.update_canvas(*args)
        if callable(self._on_toggle):
            self._on_toggle(bool(self.active))

    def on_release(self):
        self.active = not self.active

    def update_canvas(self, *args):
        self.canvas.before.clear()
        x, y = self.pos
        w, h = self.size

        self.text_box.pos = (x + 46, y + (h - self.text_box.height) / 2)

        if self.active:
            self.state_label.text = "ON"
            self.state_label.color = (0.88, 0.88, 0.90, 1)
            self.sub_label.color = (0.55, 0.55, 0.58, 1)
            glow_color = (0.0, 0.9, 0.16, 0.25)
            led_rim = (0.0, 0.5, 0.08, 1)
            led_main = (0.0, 0.85, 0.15, 1)
            led_core = (0.35, 1.0, 0.45, 1)
        else:
            self.state_label.text = "OFF"
            self.state_label.color = (0.55, 0.55, 0.58, 1)
            self.sub_label.color = (0.38, 0.38, 0.40, 1)
            glow_color = (0.95, 0.2, 0.08, 0.22)
            led_rim = (0.5, 0.08, 0.02, 1)
            led_main = (0.92, 0.2, 0.08, 1)
            led_core = (1.0, 0.48, 0.35, 1)

        with self.canvas.before:
            Color(0.14, 0.14, 0.15, 1)
            RoundedRectangle(pos=(x + 8, y + 8), size=(w - 16, h - 16), radius=[(h - 16) / 2.0])

            Color(0.24, 0.24, 0.26, 1)
            Line(rounded_rectangle=(x + 8, y + 8, w - 16, h - 16, (h - 16) / 2.0), width=1.1)

            Color(0.04, 0.04, 0.05, 1)
            RoundedRectangle(pos=(x + 18, y + 18), size=(w - 36, h - 36), radius=[(h - 36) / 2.0])

            Color(0.12, 0.12, 0.13, 1)
            RoundedRectangle(pos=(x + 24, y + 24), size=(w - 48, h - 48), radius=[(h - 48) / 2.0])

            Color(0.22, 0.22, 0.24, 1)
            Line(rounded_rectangle=(x + 24, y + 24, w - 48, h - 48, (h - 48) / 2.0), width=1.0)

            led_r = 22
            led_cx = x + w - 72
            led_cy = y + h / 2

            Color(*glow_color)
            Ellipse(
                pos=(led_cx - led_r - 6, led_cy - led_r - 6),
                size=((led_r + 6) * 2, (led_r + 6) * 2),
            )
            Color(*led_rim)
            Ellipse(pos=(led_cx - led_r, led_cy - led_r), size=(led_r * 2, led_r * 2))
            Color(*led_main)
            Ellipse(
                pos=(led_cx - led_r + 1.5, led_cy - led_r + 1.5),
                size=((led_r - 1.5) * 2, (led_r - 1.5) * 2),
            )
            Color(*led_core)
            Ellipse(pos=(led_cx - 13, led_cy - 12), size=(26, 24))
            Color(1, 1, 1, 0.45)
            Ellipse(pos=(led_cx - 11, led_cy + 5), size=(22, 10))


if PythonJavaClass is not None:

    class _LocListener(PythonJavaClass):
        """Receives live fixes from Android's LocationManager."""

        __javainterfaces__ = ["android/location/LocationListener"]
        __javacontext__ = "app"

        def __init__(self, callback):
            super().__init__()
            self._callback = callback

        @java_method("(Landroid/location/Location;)V")
        def onLocationChanged(self, location):
            self._callback(location)

        @java_method("(Ljava/lang/String;)V")
        def onProviderEnabled(self, provider):
            pass

        @java_method("(Ljava/lang/String;)V")
        def onProviderDisabled(self, provider):
            pass

        @java_method("(Ljava/lang/String;ILandroid/os/Bundle;)V")
        def onStatusChanged(self, provider, status, extras):
            pass

else:
    _LocListener = None


class AndroidGpsTracker:
    """Live GPS via LocationManager updates (plus a recent last-known fallback).

    status values: no_jnius, no_service, no_permission, gps_off, no_fix, ok, err:...
    """

    FINE = "android.permission.ACCESS_FINE_LOCATION"
    COARSE = "android.permission.ACCESS_COARSE_LOCATION"

    def __init__(self):
        self._lock = threading.Lock()
        self._lm = None
        self._ctx = None
        self._listener = None
        self._updates_started = False
        self._gps_off = False
        self._last_poll = 0.0
        self._last_fix_mono = None
        self.latest = {
            "lat": "",
            "lon": "",
            "alt": "",
            "speed_mps": "",
            "age_s": "",
            "status": "init",
        }
        self._init_service()

    def _set_status(self, status):
        with self._lock:
            self.latest["status"] = status

    def _init_service(self):
        if autoclass is None:
            self._set_status("no_jnius")
            return
        ctx = None
        try:
            ctx = autoclass("org.kivy.android.PythonActivity").mActivity
        except Exception:
            ctx = None
        if ctx is None:
            try:
                ctx = autoclass("android.app.ActivityThread").currentApplication()
            except Exception as e:
                self._set_status(f"err:{type(e).__name__}")
                return
        try:
            Context = autoclass("android.content.Context")
            self._ctx = ctx
            self._lm = ctx.getSystemService(Context.LOCATION_SERVICE)
            self._set_status("ready" if self._lm is not None else "no_service")
        except Exception as e:
            self._set_status(f"err:{type(e).__name__}")

    def _has_permission(self):
        try:
            return (
                self._ctx.checkSelfPermission(self.FINE) == 0
                or self._ctx.checkSelfPermission(self.COARSE) == 0
            )
        except Exception:
            return True

    def _apply_location(self, loc, now_m):
        with self._lock:
            self._last_fix_mono = now_m
            self.latest["lat"] = round(float(loc.getLatitude()), 6)
            self.latest["lon"] = round(float(loc.getLongitude()), 6)
            self.latest["alt"] = (
                round(float(loc.getAltitude()), 1) if loc.hasAltitude() else ""
            )
            self.latest["speed_mps"] = (
                round(float(loc.getSpeed()), 2) if loc.hasSpeed() else ""
            )
            self.latest["age_s"] = 0.0
            self.latest["status"] = "ok"

    def _on_location(self, loc):
        try:
            self._apply_location(loc, time.monotonic())
        except Exception:
            pass

    def _start_updates(self):
        if self._updates_started or self._lm is None or _LocListener is None:
            return
        try:
            Looper = autoclass("android.os.Looper")
            if self._listener is None:
                self._listener = _LocListener(self._on_location)
            started = False
            any_enabled = False
            for provider in ("gps", "network"):
                try:
                    if self._lm.isProviderEnabled(provider):
                        any_enabled = True
                        self._lm.requestLocationUpdates(
                            provider, 1000, 0.0, self._listener, Looper.getMainLooper()
                        )
                        started = True
                except Exception as e:
                    self._set_status(f"err:{type(e).__name__}")
            self._updates_started = started
            self._gps_off = not any_enabled
        except Exception as e:
            self._set_status(f"err:{type(e).__name__}")

    def poll_if_due(self, interval_s=1.0):
        now_m = time.monotonic()
        if now_m - self._last_poll < interval_s:
            return
        self._last_poll = now_m

        if self._lm is None:
            self._init_service()
            if self._lm is None:
                return
        if not self._has_permission():
            self._set_status("no_permission")
            return

        self._start_updates()

        fresh = self._last_fix_mono is not None and (now_m - self._last_fix_mono) < 5.0
        if fresh:
            return

        loc = None
        for provider in ("gps", "network", "passive"):
            try:
                cand = self._lm.getLastKnownLocation(provider)
            except Exception:
                continue
            if cand is None:
                continue
            try:
                age_ms = time.time() * 1000.0 - float(cand.getTime())
            except Exception:
                age_ms = 0.0
            if age_ms < 300000.0:
                loc = cand
                if provider == "gps":
                    break
        try:
            if loc is not None:
                self._apply_location(loc, now_m)
                return
        except Exception as e:
            self._set_status(f"err:{type(e).__name__}")
            return

        with self._lock:
            if self._last_fix_mono is not None:
                self.latest["age_s"] = round(now_m - self._last_fix_mono, 1)
            self.latest["status"] = "gps_off" if self._gps_off else "no_fix"

    def snapshot(self):
        with self._lock:
            snap = dict(self.latest)
            if self._last_fix_mono is not None and snap["lat"] != "":
                snap["age_s"] = round(time.monotonic() - self._last_fix_mono, 1)
            return snap


class TurnIconWidget(Widget):
    """Vector turn symbol (radar, arrive, roundabout, left, right, uturn, straight)."""

    def __init__(self, m_type="radar", modifier="", exit_num="", **kwargs):
        super().__init__(**kwargs)
        self.m_type = m_type or "radar"
        self.modifier = (modifier or "").lower()
        self.exit_num = str(exit_num or "")
        self.bind(pos=self._redraw, size=self._redraw)

    def set_maneuver(self, m_type="radar", modifier="", exit_num=""):
        self.m_type = m_type or "radar"
        self.modifier = (modifier or "").lower()
        self.exit_num = str(exit_num or "")
        self._redraw()

    def _redraw(self, *_args):
        self.canvas.clear()
        if self.width <= 6 or self.height <= 6:
            return
        cx, cy = self.center
        r = min(self.width, self.height) * 0.40
        lw = max(2.2, r * 0.14)

        with self.canvas:
            Color(0.04, 0.14, 0.24, 0.85)
            RoundedRectangle(
                pos=(self.x + 2, self.y + 2),
                size=(self.width - 4, self.height - 4),
                radius=[10],
            )
            Color(0.22, 0.74, 0.97, 0.95)
            Line(
                rounded_rectangle=(self.x + 2, self.y + 2, self.width - 4, self.height - 4, 10),
                width=1.5,
            )

            if self.m_type == "arrive":
                Color(0.13, 0.77, 0.37, 1.0)
                Line(points=[cx - r * 0.55, cy - r * 0.85, cx - r * 0.55, cy + r * 0.85], width=lw)
                RoundedRectangle(
                    pos=(cx - r * 0.55, cy + r * 0.05),
                    size=(r * 1.15, r * 0.75),
                    radius=[4],
                )
                return

            Color(0.22, 0.78, 0.98, 1.0)
            if not self.m_type or self.m_type == "radar":
                Line(circle=(cx, cy, r * 0.85), width=lw)
                Line(
                    points=[
                        cx,
                        cy + r * 0.55,
                        cx + r * 0.45,
                        cy - r * 0.45,
                        cx,
                        cy - r * 0.15,
                        cx - r * 0.45,
                        cy - r * 0.45,
                        cx,
                        cy + r * 0.55,
                    ],
                    width=lw,
                    close=True,
                )
                return

            if "roundabout" in self.m_type or self.m_type == "rotary":
                ring_r = r * 0.58
                Line(circle=(cx, cy + r * 0.1, ring_r), width=lw)
                Line(points=[cx, cy - r * 0.9, cx, cy + r * 0.1 - ring_r], width=lw)
                return

            if self.modifier == "uturn":
                Line(
                    points=[
                        cx - r * 0.45,
                        cy - r * 0.75,
                        cx - r * 0.45,
                        cy + r * 0.25,
                        cx + r * 0.45,
                        cy + r * 0.25,
                        cx + r * 0.45,
                        cy - r * 0.45,
                    ],
                    width=lw,
                    joint="round",
                )
                Line(
                    points=[
                        cx + r * 0.15,
                        cy - r * 0.18,
                        cx + r * 0.45,
                        cy - r * 0.52,
                        cx + r * 0.75,
                        cy - r * 0.18,
                    ],
                    width=lw,
                    joint="round",
                )
                return

            if "left" in self.modifier:
                tip_x = cx - r * 0.65
                tip_y = cy + (r * 0.25 if "slight" in self.modifier else r * 0.05)
                Line(
                    points=[cx + r * 0.35, cy - r * 0.75, cx + r * 0.35, tip_y, tip_x, tip_y],
                    width=lw,
                    joint="round",
                )
                Line(
                    points=[
                        tip_x + r * 0.32,
                        tip_y + r * 0.32,
                        tip_x,
                        tip_y,
                        tip_x + r * 0.32,
                        tip_y - r * 0.32,
                    ],
                    width=lw,
                    joint="round",
                )
                return

            if "right" in self.modifier:
                tip_x = cx + r * 0.65
                tip_y = cy + (r * 0.25 if "slight" in self.modifier else r * 0.05)
                Line(
                    points=[cx - r * 0.35, cy - r * 0.75, cx - r * 0.35, tip_y, tip_x, tip_y],
                    width=lw,
                    joint="round",
                )
                Line(
                    points=[
                        tip_x - r * 0.32,
                        tip_y + r * 0.32,
                        tip_x,
                        tip_y,
                        tip_x - r * 0.32,
                        tip_y - r * 0.32,
                    ],
                    width=lw,
                    joint="round",
                )
                return

            Line(points=[cx, cy - r * 0.78, cx, cy + r * 0.75], width=lw)
            Line(
                points=[
                    cx - r * 0.38,
                    cy + r * 0.35,
                    cx,
                    cy + r * 0.78,
                    cx + r * 0.38,
                    cy + r * 0.35,
                ],
                width=lw,
                joint="round",
            )


class NavigationBoxWidget(FloatLayout):
    """Frameless track-up map with nearby streets and bottom turn guidance."""

    CAR_ARROW_SCALE = 3.3
    CAR_ARROW_OUTLINE_WIDTH = 10.5

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.current_pos = None
        self.prev_pos = None
        self._route_error = ""
        self._dest_name = ""
        self.gps_status = "init"
        self.current_heading = 0.0
        self.has_destination = False
        self.full_route_coords = []
        self.route_steps = []
        self.nearby_streets = []
        self.street_status = "loading streets..."
        self._summary_text = "Free Cruise"

        self.hud_box = BoxLayout(
            orientation="horizontal",
            spacing=12,
            padding=[8, 8, 12, 8],
            size_hint=(None, None),
            width=128,
            height=225,
            pos_hint={"x": 0.02, "y": 0.125},
        )
        with self.hud_box.canvas.before:
            Color(0.06, 0.09, 0.16, 0.94)
            self._hud_bg = RoundedRectangle(
                pos=self.hud_box.pos,
                size=self.hud_box.size,
                radius=[12],
            )
            Color(0.22, 0.34, 0.48, 0.85)
            self._hud_border = Line(
                rounded_rectangle=(
                    self.hud_box.x,
                    self.hud_box.y,
                    self.hud_box.width,
                    self.hud_box.height,
                    12,
                ),
                width=1.1,
            )
        self.hud_box.bind(pos=self._sync_hud_bg, size=self._sync_hud_bg)

        self.turn_icon = TurnIconWidget(size_hint=(None, None), size=(116, 116))

        self.guidance_col = BoxLayout(
            orientation="vertical",
            spacing=2,
            size_hint=(1, 1),
        )
        self.guidance_main_lbl = Label(
            text="Free Drive",
            size_hint_y=0.42,
            font_size="26sp",
            bold=True,
            color=(0.22, 0.78, 0.98, 1.0),
            halign="left",
            valign="middle",
            shorten=True,
            shorten_from="right",
        )
        self.guidance_main_lbl.bind(size=self._sync_text_size)

        self.guidance_sub_lbl = Label(
            text="No destination",
            size_hint_y=0.30,
            font_size="14sp",
            bold=True,
            color=(0.88, 0.92, 0.97, 0.95),
            halign="left",
            valign="middle",
            shorten=True,
            shorten_from="right",
        )
        self.guidance_sub_lbl.bind(size=self._sync_text_size)

        self.guidance_col.add_widget(self.guidance_main_lbl)
        self.guidance_col.add_widget(self.guidance_sub_lbl)

        self.right_meta_col = BoxLayout(
            orientation="horizontal",
            spacing=6,
            size_hint_y=0.28,
        )
        self.meta_top_lbl = Label(
            text="GPS",
            size_hint_x=0.55,
            font_size="12sp",
            color=(0.58, 0.66, 0.78, 1),
            halign="left",
            valign="middle",
            shorten=True,
            shorten_from="right",
        )
        self.meta_top_lbl.bind(size=self._sync_text_size)

        self.summary_lbl = Label(
            text="Searching",
            size_hint_x=0.45,
            font_size="13sp",
            bold=True,
            color=(0.90, 0.94, 0.99, 1),
            halign="right",
            valign="middle",
            shorten=True,
            shorten_from="right",
        )
        self.summary_lbl.bind(size=self._sync_text_size)

        self.right_meta_col.add_widget(self.meta_top_lbl)
        self.right_meta_col.add_widget(self.summary_lbl)
        self.guidance_col.add_widget(self.right_meta_col)

        icon_holder = FloatLayout(size_hint=(None, 1), width=128)
        self.turn_icon.pos_hint = {"center_x": 0.5, "center_y": 0.5}
        icon_holder.add_widget(self.turn_icon)

        self.hud_box.add_widget(icon_holder)
        self.hud_box.add_widget(self.guidance_col)
        self.add_widget(self.hud_box)

        self.bind(pos=self._redraw_map, size=self._redraw_map)
        self.update_visual_hud()
        Clock.schedule_once(self._redraw_map, 0)

    def _sync_text_size(self, instance, value):
        instance.text_size = value

    def _sync_hud_bg(self, *_args):
        self._hud_bg.pos = self.hud_box.pos
        self._hud_bg.size = self.hud_box.size
        self._hud_border.rounded_rectangle = (
            self.hud_box.x,
            self.hud_box.y,
            self.hud_box.width,
            self.hud_box.height,
            12,
        )

    def _gps_text(self):
        return {
            "init": "Waiting for GPS...",
            "ready": "Waiting for GPS fix...",
            "no_fix": "Searching for satellites...",
            "no_permission": "Location permission not granted",
            "gps_off": "Turn on Location in Android settings",
            "no_service": "No Android location service",
            "no_jnius": "Not running on Android",
        }.get(self.gps_status, f"GPS: {self.gps_status}")

    def set_gps_status(self, status):
        if status != self.gps_status:
            self.gps_status = status
            self.update_visual_hud()

    def reset_route_ui(self):
        self.has_destination = False
        self.full_route_coords = []
        self.route_steps = []
        self._route_error = ""
        self.update_visual_hud()
        self._redraw_map()

    def set_routing_state(self, short_name):
        self.has_destination = True
        self._route_error = ""
        self._dest_name = str(short_name)
        self.summary_lbl.text = "..."
        self.update_visual_hud()

    def set_streets_data(self, ways, status_text):
        self.nearby_streets = ways or []
        self.street_status = status_text
        self.update_visual_hud()
        self._redraw_map()

    def set_route_data(self, coords=None, steps=None, summary=None, car_pos=None):
        if coords is not None:
            self.full_route_coords = coords
            self.has_destination = len(coords) > 0
            self._route_error = ""
        if steps is not None:
            self.route_steps = steps
        if summary is not None:
            self._summary_text = summary
            self.summary_lbl.text = summary
        if car_pos is not None:
            self.update_position(car_pos)
            return
        self.update_visual_hud()
        self._redraw_map()

    def set_osrm_error(self, msg):
        self._route_error = str(msg)
        self.update_visual_hud()

    def update_position(self, new_pos):
        if not new_pos or len(new_pos) < 2:
            return
        pos_pt = [float(new_pos[0]), float(new_pos[1])]
        if not self.has_destination:
            if self.prev_pos and get_distance_meters(self.prev_pos, pos_pt) > 3.0:
                self.current_heading = get_bearing(self.prev_pos, pos_pt)
        self.prev_pos = self.current_pos
        self.current_pos = pos_pt
        self.update_visual_hud()
        self._redraw_map()

    def update_visual_hud(self):
        if not self.has_destination:
            self.turn_icon.set_maneuver("radar")
            self.guidance_main_lbl.text = "Free Drive"
            if self.current_pos is None:
                self.guidance_sub_lbl.text = self._gps_text()
                self.summary_lbl.text = "Searching"
            else:
                self.guidance_sub_lbl.text = f"No destination \u2022 {self.street_status}"
                self.summary_lbl.text = "Fix"
            self.meta_top_lbl.text = "GPS"
            return

        if not self.route_steps:
            self.turn_icon.set_maneuver("radar")
            self.meta_top_lbl.text = f"To: {self._dest_name}"
            if self._route_error:
                self.guidance_main_lbl.text = "Route Error"
                self.guidance_sub_lbl.text = self._route_error
            else:
                self.guidance_main_lbl.text = "Routing..."
                self.guidance_sub_lbl.text = (
                    self._gps_text() if self.current_pos is None else "Calculating route..."
                )
            return

        if self.current_pos is None:
            return

        active_step = self.route_steps[-1]
        dist_to_turn = 0.0
        for i in range(1, len(self.route_steps)):
            step_loc = (self.route_steps[i].get("maneuver") or {}).get("location")
            if step_loc and len(step_loc) >= 2:
                d = get_distance_meters(self.current_pos, step_loc)
                if d > 12.0 or i == len(self.route_steps) - 1:
                    active_step = self.route_steps[i]
                    dist_to_turn = d
                    break

        m = active_step.get("maneuver") or {}
        m_type = m.get("type", "")
        m_mod = m.get("modifier", "")
        m_exit = m.get("exit", "")
        self.turn_icon.set_maneuver(m_type, m_mod, m_exit)

        dist_str = format_distance(dist_to_turn)
        ref_str = ""
        if active_step.get("ref"):
            ref_str = f" [{str(active_step['ref']).split(';')[0].strip()}]"

        display_name = (
            active_step.get("rotary_name")
            or active_step.get("name")
            or ("Destination ahead" if m_type == "arrive" else "Follow road")
        )
        self.guidance_main_lbl.text = f"{dist_str}{ref_str}"
        sub_bits = [display_name]
        if active_step.get("destinations"):
            sub_bits.append(f"↗ {str(active_step['destinations']).split(',')[0].strip()}")
        self.guidance_sub_lbl.text = " • ".join(sub_bits)

    def _draw_car_arrow(self, cx, cy):
        """Large filled navigation chevron, always pointing up (track-up map)."""
        k = self.CAR_ARROW_SCALE
        tip = (cx, cy + 16 * k)
        right = (cx + 12 * k, cy - 12 * k)
        notch = (cx, cy - 6 * k)
        left = (cx - 12 * k, cy - 12 * k)
        outline = [*tip, *right, *notch, *left]
        Color(0.0, 0.0, 0.0, 0.45)
        Line(
            points=outline,
            width=self.CAR_ARROW_OUTLINE_WIDTH,
            close=True,
            joint="round",
        )
        Color(0.13, 0.77, 0.37, 1.0)
        Triangle(points=[*tip, *right, *notch])
        Triangle(points=[*tip, *notch, *left])
        Color(1.0, 1.0, 1.0, 0.95)
        Line(points=outline, width=3.6, close=True, joint="round")

    def _redraw_map(self, *_args):
        self.canvas.after.clear()
        if self.width <= 20 or self.height <= 20:
            return

        car_sx = self.x + self.width * 0.50
        car_sy = (
            self.hud_box.top
            + 20.0
            + 12.0 * self.CAR_ARROW_SCALE
            + self.CAR_ARROW_OUTLINE_WIDTH / 2.0
        )
        avail_px = max((self.top - 140.0) - car_sy, 110.0)
        px_per_meter = avail_px / LOOKAHEAD_METERS
        fade_r_px = STREET_FADE_RADIUS_METERS * px_per_meter

        if self.current_pos is None:
            with self.canvas.after:
                self._draw_car_arrow(car_sx, car_sy)
            return

        sliced = (
            get_next_meters_slice(self.full_route_coords, self.current_pos, LOOKAHEAD_METERS)
            if self.has_destination and len(self.full_route_coords) >= 2
            else []
        )
        origin = sliced[0] if len(sliced) >= 2 else self.current_pos

        if len(sliced) >= 2:
            target_pt = sliced[1]
            for candidate in sliced[1:]:
                if get_distance_meters(sliced[0], candidate) >= 8.0:
                    target_pt = candidate
                    break
            self.current_heading = get_bearing(sliced[0], target_pt)

        cos_lat = math.cos(math.radians(origin[1]))
        cos_h = math.cos(self.current_heading)
        sin_h = math.sin(self.current_heading)

        def to_track_up(pt):
            dx = (pt[0] - origin[0]) * 111320.0 * cos_lat
            dy = (pt[1] - origin[1]) * 110540.0
            rot_x = dx * cos_h - dy * sin_h
            rot_y = dx * sin_h + dy * cos_h
            return car_sx + rot_x * px_per_meter, car_sy + rot_y * px_per_meter

        with self.canvas.after:
            for way in self.nearby_streets:
                geom = way.get("geometry") or []
                if len(geom) < 2:
                    continue
                hw = ((way.get("tags") or {}).get("highway")) or ""
                is_major = bool(re.match(r"^(motorway|trunk|primary|secondary)", hw))
                pts = []
                min_d = float("inf")
                for pt in geom:
                    sx, sy = to_track_up([pt["lon"], pt["lat"]])
                    pts.extend([sx, sy])
                    d_px = math.hypot(sx - car_sx, sy - car_sy)
                    if d_px < min_d:
                        min_d = d_px
                if len(pts) >= 4:
                    norm_d = min(1.25, min_d / max(fade_r_px * 1.15, 1.0))
                    feather = max(0.0, 1.0 - (norm_d ** 1.6))
                    if feather <= 0.04:
                        continue
                    if is_major:
                        Color(0.84, 0.89, 0.96, feather * 0.82)
                        Line(
                            points=pts,
                            width=max(18.0, 45.0 * feather),
                            cap="round",
                            joint="round",
                        )
                    else:
                        Color(0.62, 0.70, 0.80, feather * 0.60)
                        Line(
                            points=pts,
                            width=max(10.8, 27.0 * feather),
                            cap="round",
                            joint="round",
                        )

            if len(sliced) >= 2:
                ribbon_pts = []
                for pt in sliced:
                    sx, sy = to_track_up(pt)
                    ribbon_pts.extend([sx, sy])
                if len(ribbon_pts) >= 4:
                    Color(0.0, 0.90, 1.0, 0.16)
                    Line(points=ribbon_pts, width=33.0, cap="round", joint="round")
                    Color(0.0, 0.90, 1.0, 0.34)
                    Line(points=ribbon_pts, width=19.5, cap="round", joint="round")
                    Color(0.0, 0.90, 1.0, 1.0)
                    Line(points=ribbon_pts, width=9.0, cap="round", joint="round")

                end_sx, end_sy = to_track_up(sliced[-1])
                Color(0.22, 0.74, 0.97, 1.0)
                Ellipse(pos=(end_sx - 9, end_sy - 9), size=(18, 18))

            self._draw_car_arrow(car_sx, car_sy)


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
            lw = max(1.0, min(w, h) * 0.035)
            thin_lw = max(1.0, lw * 0.75)

            Line(points=[cx, stem_bottom, cx, stem_top], width=lw)

            for frac in (0.58, 0.70, 0.82):
                ty = y0 + h * frac
                Line(points=[cx, ty, cx + w * 0.09, ty], width=thin_lw)

            Line(circle=(cx, bulb_y, bulb_r), width=lw)

            for wy in (wave_y1, wave_y2):
                Line(
                    points=[
                        x0 + w * 0.12,
                        wy,
                        x0 + w * 0.28,
                        wy + amp,
                        x0 + w * 0.44,
                        wy - amp,
                        x0 + w * 0.60,
                        wy + amp,
                        x0 + w * 0.76,
                        wy - amp,
                        x0 + w * 0.88,
                        wy,
                    ],
                    width=thin_lw,
                )


class RpmGaugeWidget(Widget):
    """Symmetric Panigale-inspired tachometer with cached static background/numbers
    (drawn only on pos/size change) and lightweight dynamic needle/tick updates."""

    rpm_x1000 = NumericProperty(0.0)
    gear = StringProperty("N")
    flash_orange = NumericProperty(0)

    SHOWN_NUMBERS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._tick_labels = []
        self._last_gear = None
        self._last_flash_state = None
        self._last_lit_step = None

        self._gear_title_label = Label(
            text="Gear",
            halign="center",
            valign="middle",
            bold=False,
            italic=False,
        )
        self.add_widget(self._gear_title_label)

        self._gear_label = Label(
            text="N",
            halign="center",
            valign="middle",
            bold=True,
            italic=False,
        )
        self.add_widget(self._gear_label)

        self._rpmx_label = Label(
            text="rpmx1000",
            halign="center",
            valign="middle",
            bold=False,
            italic=True,
        )
        self.add_widget(self._rpmx_label)

        for n in self.SHOWN_NUMBERS:
            lbl = Label(
                text=str(n),
                bold=True,
                italic=True,
                halign="center",
                valign="middle",
            )
            self._tick_labels.append((n, lbl))
            self.add_widget(lbl)

        self.bind(pos=self._redraw_static, size=self._redraw_static)
        self.bind(
            rpm_x1000=self._redraw_dynamic,
            gear=self._redraw_dynamic,
            flash_orange=self._redraw_dynamic,
        )
        Clock.schedule_interval(self._update_flash, 0.14)

    def _update_flash(self, _dt):
        if self.rpm_x1000 >= 9.0:
            self.flash_orange = 1 if self.flash_orange == 0 else 0
        elif self.flash_orange != 0:
            self.flash_orange = 0

    def _rpm_to_angle_deg(self, val):
        clamped = max(0.0, min(12.0, float(val)))
        return -90.0 - ((clamped - 1.0) / 11.0) * 270.0

    def _arc_points(self, cx, cy, r, start_rpm, end_rpm, segments=32):
        pts = []
        for i in range(segments + 1):
            frac = i / float(segments)
            rpm_val = start_rpm + (end_rpm - start_rpm) * frac
            ang = math.radians(self._rpm_to_angle_deg(rpm_val))
            pts.extend([cx + math.cos(ang) * r, cy + math.sin(ang) * r])
        return pts

    def _redraw_static(self, *_args):
        self.canvas.before.clear()
        if self.width <= 10 or self.height <= 10:
            return

        cx, cy = self.center
        radius = min(self.width, self.height) * 0.41
        inner_r = radius * 0.72
        num_r = radius * 0.82

        self._gear_label.italic = False
        self._gear_label.bold = True
        self._gear_label.font_size = radius * 0.58
        self._gear_label.size = (radius * 0.95, radius * 0.95)
        self._gear_label.pos = (
            cx + radius * 0.06 - self._gear_label.width / 2.0,
            cy + radius * 0.01 - self._gear_label.height / 2.0,
        )

        self._gear_title_label.bold = False
        self._gear_title_label.italic = False
        self._gear_title_label.font_size = max(12, radius * 0.095)
        self._gear_title_label.size = (radius * 0.45, radius * 0.22)
        self._gear_title_label.color = (0.72, 0.75, 0.80, 0.92)
        self._gear_title_label.pos = (
            cx - radius * 0.34 - self._gear_title_label.width / 2.0,
            cy + radius * 0.05 - self._gear_title_label.height / 2.0,
        )

        for n, lbl in self._tick_labels:
            ang = math.radians(self._rpm_to_angle_deg(n))
            lx = cx + math.cos(ang) * num_r
            ly = cy + math.sin(ang) * num_r
            lbl.bold = True
            lbl.italic = True
            lbl.font_size = max(16, radius * 0.175)
            lbl.size = (radius * 0.36, radius * 0.36)
            lbl.pos = (lx - lbl.width / 2.0, ly - lbl.height / 2.0)

        ang12 = math.radians(self._rpm_to_angle_deg(12))
        rx = cx + math.cos(ang12) * (radius * 0.82) - radius * 0.02
        ry = cy + math.sin(ang12) * (radius * 0.82) - radius * 0.115
        self._rpmx_label.bold = False
        self._rpmx_label.italic = True
        self._rpmx_label.font_size = max(10, radius * 0.072)
        self._rpmx_label.size = (radius * 0.55, radius * 0.18)
        self._rpmx_label.color = (0.80, 0.83, 0.87, 0.94)
        self._rpmx_label.pos = (
            rx - self._rpmx_label.width / 2.0,
            ry - self._rpmx_label.height / 2.0,
        )

        with self.canvas.before:
            Color(0.08, 0.09, 0.11, 0.95)
            Ellipse(
                pos=(cx - radius * 1.01, cy - radius * 1.01),
                size=(radius * 2.02, radius * 2.02),
            )
            Color(0.04, 0.05, 0.06, 0.96)
            Ellipse(
                pos=(cx - inner_r, cy - inner_r),
                size=(inner_r * 2.0, inner_r * 2.0),
            )
            Color(0.25, 0.28, 0.33, 0.85)
            Line(circle=(cx, cy, inner_r), width=1.6)

        self._last_gear = None
        self._last_flash_state = None
        self._last_lit_step = None
        self._redraw_dynamic()

    def _redraw_dynamic(self, *_args):
        self.canvas.after.clear()
        if self.width <= 10 or self.height <= 10:
            return

        cx, cy = self.center
        radius = min(self.width, self.height) * 0.41
        is_flashing = bool(self.flash_orange and self.rpm_x1000 >= 9.0)

        g = str(self.gear).strip().upper() if self.gear else "N"
        if g != self._last_gear:
            self._last_gear = g
            if g in ("1", "2", "3", "4", "5", "6", "-"):
                self._gear_label.text = g
                self._gear_label.color = (1, 1, 1, 1)
            else:
                self._gear_label.text = "N"
                self._gear_label.color = (0.48, 0.85, 0.16, 1)

        lit_step = int(round(self.rpm_x1000 * 2.0))
        if lit_step != self._last_lit_step or is_flashing != self._last_flash_state:
            self._last_lit_step = lit_step
            self._last_flash_state = is_flashing
            for n, lbl in self._tick_labels:
                if n >= 10:
                    lbl.color = (
                        (1.0, 0.48, 0.08, 1.0)
                        if is_flashing
                        else (0.95, 0.14, 0.14, 1.0)
                    )
                else:
                    lbl.color = (
                        (0.98, 0.99, 1.0, 1.0)
                        if self.rpm_x1000 >= n - 0.5
                        else (0.72, 0.75, 0.80, 0.94)
                    )

        with self.canvas.after:
            if is_flashing:
                Color(1.0, 0.45, 0.0, 1.0)
            else:
                Color(0.90, 0.10, 0.10, 1.0)
            Line(
                points=self._arc_points(cx, cy, radius * 1.055, 10.0, 12.0, segments=32),
                width=max(4.0, radius * 0.036),
                cap="round",
                joint="round",
            )

            if is_flashing:
                Color(1.0, 0.47, 0.0, 0.9)
                Line(circle=(cx, cy, radius * 1.10), width=max(4.0, radius * 0.025))

            steps = 22
            for i in range(steps + 1):
                val = 1.0 + i * 0.5
                ang = math.radians(self._rpm_to_angle_deg(val))
                is_major = i % 2 == 0
                is_redzone = val >= 10.0
                is_lit = self.rpm_x1000 >= val - 0.15

                r_in = radius * (0.91 if is_major else 0.945)
                r_out = radius * 1.015

                if is_redzone:
                    if is_flashing:
                        Color(1.0, 0.57, 0.08, 1.0)
                    elif is_lit:
                        Color(1.0, 0.24, 0.24, 1.0)
                    else:
                        Color(0.78, 0.12, 0.12, 0.94)
                else:
                    if is_lit:
                        Color(1.0, 1.0, 1.0, 1.0)
                    else:
                        Color(0.53, 0.56, 0.60, 0.82)

                Line(
                    points=[
                        cx + math.cos(ang) * r_in,
                        cy + math.sin(ang) * r_in,
                        cx + math.cos(ang) * r_out,
                        cy + math.sin(ang) * r_out,
                    ],
                    width=max(2.5, radius * 0.026)
                    if is_major
                    else max(1.5, radius * 0.015),
                )

            marker_angle = self._rpm_to_angle_deg(self.rpm_x1000) - 90.0
            PushMatrix()
            Rotate(angle=marker_angle, origin=(cx, cy))
            Color(0.98, 0.12, 0.12, 1.0)
            Line(
                points=[cx, cy + radius * 0.75, cx, cy + radius * 1.035],
                width=max(3.5, radius * 0.03),
            )
            PopMatrix()


class DashboardRoot(FloatLayout):
    """Full-black dashboard with search, track-up map, clock, speed, temperature, and RPM."""

    def __init__(
        self,
        on_toggle_log=None,
        on_select_destination=None,
        on_clear_route=None,
        on_open_menu=None,
        on_open_bt_picker=None,
        get_current_pos=None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.on_select_destination = on_select_destination
        self.on_clear_route = on_clear_route
        self.on_open_menu = on_open_menu
        self.on_open_bt_picker = on_open_bt_picker
        self.get_current_pos = get_current_pos or (lambda: None)
        self._suppress_search = False

        with self.canvas.before:
            Color(0.0, 0.0, 0.0, 1.0)
            self._bg = Rectangle(pos=self.pos, size=self.size)
        self.bind(pos=self._sync_bg, size=self._sync_bg)

        self.nav_widget = NavigationBoxWidget(
            size_hint=(1.0 / 3.0, 0.96),
            pos_hint={"x": 0.02, "y": 0.02},
        )
        self.add_widget(self.nav_widget)

        self.log_toggle = LoggingSwitch(
            on_toggle=on_toggle_log,
            pos_hint={"x": 0.03, "top": 0.96},
        )
        self.log_toggle.active = True
        self.add_widget(self.log_toggle)

        self.search_row = BoxLayout(
            orientation="horizontal",
            spacing=6,
            size_hint=(0.26, None),
            height=150,
            pos_hint={"top": 0.96},
        )
        self.dest_input = TextInput(
            hint_text="Where to? Search city or address...",
            multiline=False,
            font_size="20sp",
            background_color=(0.07, 0.11, 0.19, 0.96),
            foreground_color=(1, 1, 1, 1),
            hint_text_color=(0.50, 0.58, 0.70, 1),
            cursor_color=(0.22, 0.78, 0.98, 1),
            padding=[14, 56, 14, 14],
        )
        self.dest_input.bind(text=self._on_search_text, on_text_validate=self._on_search_enter)

        self.side_btns = BoxLayout(
            orientation="vertical",
            size_hint=(None, 1),
            width=0,
        )
        side_btns = self.side_btns

        self.end_route_btn = CloseRouteButton(
            on_click=self._on_end_route_clicked,
            opacity=0,
            disabled=True,
        )

        side_btns.add_widget(self.end_route_btn)

        self.search_row.add_widget(self.dest_input)
        self.search_row.add_widget(side_btns)
        self.add_widget(self.search_row)

        self.clock_label = Label(
            text=datetime.now().strftime("%H:%M"),
            font_size="18sp",
            bold=True,
            color=(0.88, 0.90, 0.94, 1),
            size_hint=(0.16, 0.09),
            pos_hint={"right": 0.94, "top": 0.96},
            halign="right",
            valign="middle",
        )
        self.clock_label.bind(size=self._sync_text_size)
        self.add_widget(self.clock_label)

        self.speed_label = Label(
            text="0",
            font_size="144sp",
            bold=True,
            color=(1, 1, 1, 1),
            size_hint=(0.46, 0.34),
            pos_hint={"x": 0.01, "center_y": 0.56},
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
            size_hint=(0.14, 0.14),
            pos_hint={"x": 0.48, "center_y": 0.50},
            halign="left",
            valign="middle",
        )
        self.unit_label.bind(size=self._sync_text_size)
        self.add_widget(self.unit_label)

        # Bottom-left Menu settings button (opens overlay with Log Files, BT, GPS Track, 3D AFR)
        self.menu_btn = MenuIconButton(
            on_click=self._on_menu_clicked,
            pos_hint={"x": 0.025, "y": 0.02},
        )
        self.add_widget(self.menu_btn)

        self.status_label = Label(
            text="Initializing...",
            font_size="10sp",
            color=(0.72, 0.76, 0.80, 1),
            size_hint=(0.40, 0.11),
            pos_hint={"y": 0.015},
            halign="left",
            valign="bottom",
        )
        self.status_label.bind(size=self._sync_text_size)
        self.add_widget(self.status_label)

        self.rpm_gauge = RpmGaugeWidget(
            size_hint=(0.46, 0.80),
            pos_hint={"right": 0.98, "center_y": 0.50},
        )
        self.add_widget(self.rpm_gauge)

        self.temp_icon = TempIconWidget(
            size_hint=(0.042, 0.095),
            pos_hint={"right": 0.64, "y": 0.03},
        )
        self.add_widget(self.temp_icon)

        self.temp_value_label = Label(
            text="-- °C",
            font_size="28sp",
            bold=True,
            color=(0.9, 0.92, 0.95, 1),
            size_hint=(0.13, 0.11),
            pos_hint={"x": 0.65, "y": 0.025},
            halign="left",
            valign="middle",
        )
        self.temp_value_label.bind(size=self._sync_text_size)
        self.add_widget(self.temp_value_label)

        self.air_temp_label = Label(
            text="Air -- °C",
            font_size="22sp",
            bold=True,
            color=(0.82, 0.86, 0.92, 1),
            size_hint=(0.17, 0.11),
            pos_hint={"right": 0.94, "y": 0.025},
            halign="right",
            valign="middle",
        )
        self.air_temp_label.bind(size=self._sync_text_size)
        self.add_widget(self.air_temp_label)

        self.suggestions_box = BoxLayout(
            orientation="vertical",
            spacing=1,
            padding=[0, 2],
            size_hint=(0.26, None),
            height=0,
            opacity=0,
            disabled=True,
        )
        with self.suggestions_box.canvas.before:
            Color(0.06, 0.09, 0.16, 0.98)
            self._sug_bg = RoundedRectangle(
                pos=self.suggestions_box.pos,
                size=self.suggestions_box.size,
                radius=[8],
            )
            Color(0.22, 0.45, 0.68, 0.95)
            self._sug_border = Line(
                rounded_rectangle=(
                    self.suggestions_box.x,
                    self.suggestions_box.y,
                    self.suggestions_box.width,
                    self.suggestions_box.height,
                    8,
                ),
                width=1.2,
            )
        self.suggestions_box.bind(pos=self._sync_sug_bg, size=self._sync_sug_bg)
        self.add_widget(self.suggestions_box)

        self._search_timer = None
        self._search_seq = 0

        self.log_toggle.bind(pos=self._layout_top_row, size=self._layout_top_row)
        self.search_row.bind(pos=self._layout_top_row, size=self._layout_top_row)
        self.suggestions_box.bind(size=self._layout_top_row)
        self.bind(size=self._layout_top_row)
        Clock.schedule_once(self._layout_top_row, 0)
        self.search_row.bind(pos=self._layout_navigation_hud, size=self._layout_navigation_hud)
        self.nav_widget.bind(pos=self._layout_navigation_hud, size=self._layout_navigation_hud)
        self.menu_btn.bind(pos=self._layout_bottom_row, size=self._layout_bottom_row)
        self.bind(size=self._layout_bottom_row)
        Clock.schedule_once(self._layout_navigation_hud, 0)
        Clock.schedule_once(self._layout_bottom_row, 0)

        self.speed_limit_sign = SpeedLimitSignWidget(
            size_hint=(None, None),
            pos_hint={"center_x": 0.40, "top": 0.96},
            opacity=0,
        )
        self.add_widget(self.speed_limit_sign)
        self.bind(size=self._layout_speed_limit_sign)
        self._layout_speed_limit_sign()

    def _layout_speed_limit_sign(self, *_args):
        diameter = min(self.width, self.height) * 0.20
        self.speed_limit_sign.size = (diameter, diameter * 1.18)

    def _layout_bottom_row(self, *_args):
        self.status_label.x = self.menu_btn.right + 14

    def _on_menu_clicked(self):
        if callable(self.on_open_menu):
            self.on_open_menu()
        elif callable(self.on_open_bt_picker):
            self.on_open_bt_picker()

    def _layout_top_row(self, *_args):
        self.search_row.x = self.log_toggle.right + 14
        self.suggestions_box.x = self.search_row.x
        self.suggestions_box.top = self.search_row.y - 6

    def _layout_navigation_hud(self, *_args):
        hud_box = self.nav_widget.hud_box
        hud_left = self.nav_widget.x + self.nav_widget.width * 0.02
        hud_box.width = max(self.search_row.right - hud_left, 128)

    def _bring_suggestions_to_front(self):
        if self.suggestions_box in self.children:
            self.remove_widget(self.suggestions_box)
            self.add_widget(self.suggestions_box)

    def _sync_bg(self, *_args):
        self._bg.pos = self.pos
        self._bg.size = self.size

    def _sync_text_size(self, instance, value):
        instance.text_size = value

    def _sync_sug_bg(self, *_args):
        self._sug_bg.pos = self.suggestions_box.pos
        self._sug_bg.size = self.suggestions_box.size
        self._sug_border.rounded_rectangle = (
            self.suggestions_box.x,
            self.suggestions_box.y,
            self.suggestions_box.width,
            self.suggestions_box.height,
            8,
        )

    def _on_search_text(self, _instance, value):
        if self._suppress_search:
            return
        query = value.strip()
        if self._search_timer:
            self._search_timer.cancel()
        if len(query) < 2:
            self._hide_suggestions()
            return
        self._search_seq += 1
        seq = self._search_seq
        self._show_status_suggestion("Searching...")
        self._search_timer = Clock.schedule_once(
            lambda _dt: self._start_photon_search(query, auto_first=False, seq=seq), 0.35
        )

    def _on_search_enter(self, instance):
        query = instance.text.strip()
        if self._search_timer:
            self._search_timer.cancel()
        if len(query) >= 2:
            self._search_seq += 1
            self._start_photon_search(query, auto_first=True, seq=self._search_seq)

    def _on_end_route_clicked(self, *_args):
        self._suppress_search = True
        try:
            self.dest_input.text = ""
        finally:
            self._suppress_search = False
        self._hide_suggestions()
        self.end_route_btn.opacity = 0
        self.end_route_btn.disabled = True
        self.side_btns.width = 0
        self.nav_widget.reset_route_ui()
        if callable(self.on_clear_route):
            self.on_clear_route()

    def _hide_suggestions(self):
        self._search_seq += 1
        if self._search_timer:
            self._search_timer.cancel()
        self.suggestions_box.clear_widgets()
        self.suggestions_box.height = 0
        self.suggestions_box.opacity = 0
        self.suggestions_box.disabled = True

    def _show_status_suggestion(self, text):
        self.suggestions_box.clear_widgets()
        lbl = Label(
            text=text,
            font_size="14sp",
            bold=True,
            color=(0.78, 0.86, 0.96, 1),
            halign="left",
            valign="middle",
            padding=[12, 6],
        )
        lbl.bind(size=self._sync_text_size)
        self.suggestions_box.add_widget(lbl)
        self.suggestions_box.height = 44
        self.suggestions_box.opacity = 1
        self.suggestions_box.disabled = False
        self._bring_suggestions_to_front()

    def _start_photon_search(self, query, auto_first=False, seq=0):
        pos = self.get_current_pos()
        pos_lonlat = list(pos) if pos else None
        threading.Thread(
            target=self._photon_worker,
            args=(query, pos_lonlat, auto_first, seq),
            daemon=True,
        ).start()

    def _photon_worker(self, query, pos_lonlat, auto_first, seq):
        encoded_q = urllib.parse.quote(query)
        photon_url = f"https://photon.komoot.io/api/?q={encoded_q}&limit=5"
        if pos_lonlat:
            photon_url += f"&lat={pos_lonlat[1]}&lon={pos_lonlat[0]}"
        features = []
        try:
            payload = http_get_json(photon_url, timeout=8)
            features = (payload.get("features") if isinstance(payload, dict) else []) or []
        except Exception:
            try:
                nom_url = (
                    f"https://nominatim.openstreetmap.org/search?q={encoded_q}"
                    f"&format=jsonv2&addressdetails=1&limit=5"
                )
                nom_list = http_get_json(nom_url, timeout=8)
                if isinstance(nom_list, list):
                    for item in nom_list:
                        addr = item.get("address") or {}
                        features.append(
                            {
                                "geometry": {
                                    "coordinates": [
                                        float(item["lon"]),
                                        float(item["lat"]),
                                    ]
                                },
                                "properties": {
                                    "name": item.get("name")
                                    or item.get("display_name", "").split(",")[0],
                                    "street": addr.get("road"),
                                    "housenumber": addr.get("house_number"),
                                    "postcode": addr.get("postcode"),
                                    "city": addr.get("city")
                                    or addr.get("town")
                                    or addr.get("village"),
                                    "country": addr.get("country"),
                                },
                            }
                        )
            except Exception as exc:
                short_err = type(exc).__name__
                Clock.schedule_once(
                    lambda _dt: (
                        self._show_status_suggestion(f"Offline / lookup failed ({short_err})")
                        if seq == self._search_seq
                        else None
                    )
                )
                return

        Clock.schedule_once(
            lambda _dt: (
                self._apply_search_results(query, features, auto_first)
                if seq == self._search_seq
                else None
            )
        )

    def _apply_search_results(self, query, features, auto_first):
        if not features:
            self._show_status_suggestion("No matching address found")
            return
        if auto_first:
            self._pick_feature(features[0], query)
            return

        self.suggestions_box.clear_widgets()
        row_h = 56
        visible_feats = features[:5]

        for feat in visible_feats:
            props = feat.get("properties") or {}
            main_title = str(
                props.get("name") or props.get("street") or props.get("city") or query
            ).strip()
            sub_parts = [
                props.get("street"),
                props.get("housenumber"),
                props.get("postcode"),
                props.get("city"),
                props.get("country"),
            ]
            sub_title = ", ".join([str(p) for p in sub_parts if p]).strip()
            if len(main_title) > 48:
                main_title = main_title[:47] + "…"
            if len(sub_title) > 64:
                sub_title = sub_title[:63] + "…"

            if sub_title:
                label_txt = (
                    f"[b]{escape_markup(main_title)}[/b]\n"
                    f"[size=12sp][color=9aa4b2]{escape_markup(sub_title)}[/color][/size]"
                )
            else:
                label_txt = f"[b]{escape_markup(main_title)}[/b]"

            btn = Button(
                text=label_txt,
                markup=True,
                font_size="14sp",
                line_height=1.08,
                halign="left",
                valign="middle",
                padding=[12, 6],
                size_hint_y=None,
                height=row_h,
                background_color=(0.10, 0.16, 0.27, 0.98),
                color=(0.94, 0.97, 1.0, 1),
            )
            btn.bind(
                size=lambda inst, val: setattr(
                    inst, "text_size", (max(10, val[0] - 20), max(10, val[1] - 6))
                )
            )
            btn.bind(on_release=lambda _b, f=feat, q=query: self._pick_feature(f, q))
            self.suggestions_box.add_widget(btn)

        self.suggestions_box.height = len(visible_feats) * row_h + max(0, len(visible_feats) - 1) + 4
        self.suggestions_box.opacity = 1
        self.suggestions_box.disabled = False
        self._bring_suggestions_to_front()

    def _pick_feature(self, feature, fallback_query):
        geom = feature.get("geometry") or {}
        coords = geom.get("coordinates")
        if not coords or len(coords) < 2:
            return
        dest_lonlat = [float(coords[0]), float(coords[1])]
        props = feature.get("properties") or {}
        short_name = props.get("name") or props.get("city") or props.get("street") or fallback_query

        self._hide_suggestions()
        self._suppress_search = True
        try:
            self.dest_input.text = str(short_name)
            self.dest_input.focus = False
        finally:
            self._suppress_search = False

        self.end_route_btn.opacity = 1
        self.end_route_btn.disabled = False
        self.side_btns.width = 56
        self.nav_widget.set_routing_state(str(short_name))

        if callable(self.on_select_destination):
            self.on_select_destination(dest_lonlat, str(short_name))


class SpeedLimitSignWidget(Widget):
    """European-style speed-limit sign with a short OSM source/detail line."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._limit_label = Label(
            text="—",
            font_size=108,
            bold=True,
            color=(0.05, 0.05, 0.05, 1),
            halign="center",
            valign="middle",
        )
        self._limit_label.bind(size=self._sync_text_size)
        self.add_widget(self._limit_label)
        self._details_label = Label(
            text="OSM · waiting for GPS",
            font_size=14,
            color=(0.82, 0.86, 0.92, 1),
            halign="center",
            valign="middle",
            shorten=True,
            shorten_from="right",
        )
        self._details_label.bind(size=self._sync_text_size)
        self.add_widget(self._details_label)

        with self.canvas:
            Color(0.82, 0.03, 0.08, 1)
            self._outer_circle = Ellipse()
            Color(1, 1, 1, 1)
            self._inner_circle = Ellipse()
        self.bind(pos=self._redraw, size=self._redraw)
        self._redraw()

    @staticmethod
    def _sync_text_size(instance, value):
        instance.text_size = value

    def _redraw(self, *_args):
        details_height = max(16.0, self.height * 0.15)
        diameter = min(self.width, self.height - details_height)
        x = self.center_x - diameter / 2.0
        y = self.y + details_height
        self._outer_circle.pos = (x, y)
        self._outer_circle.size = (diameter, diameter)
        inset = diameter * 0.09
        self._inner_circle.pos = (x + inset, y + inset)
        self._inner_circle.size = (diameter - 2 * inset, diameter - 2 * inset)
        self._limit_label.size = (diameter * 0.78, diameter * 0.48)
        self._limit_label.center = (self.center_x, y + diameter / 2.0)
        self._limit_label.font_size = diameter * 0.36
        self._details_label.pos = (self.x, self.y)
        self._details_label.size = (self.width, details_height)
        self._details_label.font_size = max(8, diameter * 0.10)

    def set_speed_limit(self, speed_limit):
        if speed_limit is None:
            self.opacity = 0
            return
        self._limit_label.text = str(speed_limit["kmh"])
        self._details_label.text = (
            f"OSM · {speed_limit['road']} · {speed_limit['raw']} · "
            f"{format_distance(speed_limit['distance_m'])}"
        )
        self.opacity = 1


class DucatiFastLoggerApp(App):
    def build(self):
        self.logging_enabled = True
        self.destination_lonlat = None
        self.active_pos = None

        # Runtime state for selected Bluetooth adapter
        self.selected_mac = None
        self.selected_device_name = None
        self.no_adapter_selected = False
        self._bt_session_id = 0
        self._store = JsonStore(os.path.join(self.user_data_dir, "bluetooth_device.json"))

        self._osrm_lock = threading.Lock()
        self._last_osrm_fetch = 0.0
        self._overpass_lock = threading.Lock()
        self._fetching_overpass = False
        self._last_overpass_center = None
        self._last_overpass_attempt = 0.0

        self.root_ui = DashboardRoot(
            on_toggle_log=self.set_logging_enabled,
            on_select_destination=self.on_destination_selected,
            on_clear_route=self.on_route_cleared,
            on_open_menu=self.open_menu,
            on_open_bt_picker=self.open_bluetooth_picker,
            get_current_pos=lambda: self.active_pos,
        )
        self.status_label = self.root_ui.status_label
        self.gps = AndroidGpsTracker()
        self.running = True
        Clock.schedule_interval(self._gps_tick, 1.0)
        Clock.schedule_interval(self._update_clock, 0.5)
        return self.root_ui

    def _request_android_permissions(self):
        if autoclass is None:
            return
        try:
            from android.permissions import Permission, request_permissions

            perms = [Permission.ACCESS_FINE_LOCATION, Permission.ACCESS_COARSE_LOCATION]
            for perm_name in ("BLUETOOTH_CONNECT", "BLUETOOTH_SCAN"):
                if hasattr(Permission, perm_name):
                    perms.append(getattr(Permission, perm_name))
            request_permissions(perms)
        except Exception:
            pass

    def _sync_bt_icon_state(self):
        self.root_ui.menu_btn.has_device = bool(self.selected_mac)

    def _start_bt_session(self):
        """Increment session ID so any previous socket loop exits cleanly, then start a new one."""
        self._bt_session_id += 1
        session_id = self._bt_session_id
        self._sync_bt_icon_state()
        threading.Thread(
            target=self.log_loop,
            args=(session_id,),
            daemon=True,
        ).start()

    def on_start(self):
        self._request_android_permissions()
        try:
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            WindowManager_LayoutParams = autoclass("android.view.WindowManager$LayoutParams")
            PythonActivity.mActivity.getWindow().addFlags(
                WindowManager_LayoutParams.FLAG_KEEP_SCREEN_ON
            )
        except Exception:
            pass

        if self._store.exists("bt_device"):
            entry = self._store.get("bt_device")
            saved_no_adapter = bool(entry.get("no_adapter", False))
            saved_mac = (entry.get("mac") or "").strip()
            saved_name = (entry.get("name") or "").strip()

            if saved_no_adapter:
                self.no_adapter_selected = True
                self.selected_mac = None
                self.selected_device_name = NO_ADAPTER_LABEL
                self._start_bt_session()
                return

            if saved_mac:
                self.no_adapter_selected = False
                self.selected_mac = saved_mac
                self.selected_device_name = saved_name or "Paired Device"
                self._start_bt_session()
                return

        self.open_bluetooth_picker()

    def open_menu(self):
        bt_name = (
            self.selected_device_name
            if self.selected_mac
            else (NO_ADAPTER_LABEL if self.no_adapter_selected else "Not selected")
        )
        MenuOverlayModal(
            bt_label=bt_name,
            on_open_logs=self.open_log_files,
            on_open_bt=self.open_bluetooth_picker,
            on_open_gps=self.open_gps_viewer,
            on_open_afr=self.open_afr_viewer,
        ).open()

    def open_log_files(self):
        LogFilesModal().open()

    def open_gps_viewer(self):
        GpsTrackModal().open()

    def open_afr_viewer(self):
        AfrViewerModal().open()

    def open_bluetooth_picker(self):
        modal = BluetoothPickerModal(on_device_chosen=self._on_bluetooth_device_chosen)
        modal.open()

    def _on_bluetooth_device_chosen(self, device_name, mac_address):
        if mac_address:
            self.no_adapter_selected = False
            self.selected_mac = mac_address
            self.selected_device_name = device_name
            self._store.put(
                "bt_device",
                no_adapter=False,
                name=device_name,
                mac=mac_address,
            )
        else:
            self.no_adapter_selected = True
            self.selected_mac = None
            self.selected_device_name = NO_ADAPTER_LABEL
            self._store.put(
                "bt_device",
                no_adapter=True,
                name=NO_ADAPTER_LABEL,
                mac="",
            )
        self._start_bt_session()

    def _gps_tick(self, _dt):
        self.gps.poll_if_due(interval_s=1.0)
        snap = self.gps.snapshot()
        nav = self.root_ui.nav_widget
        nav.set_gps_status(snap["status"])
        if snap["lat"] != "" and snap["lon"] != "":
            self.active_pos = [float(snap["lon"]), float(snap["lat"])]
            self.refresh_nearby_streets(self.active_pos)
            self.trigger_osrm_fetch(self.active_pos)
            nav.update_position(self.active_pos)
        elif self.no_adapter_selected:
            self.update_ui(
                f"BT: {NO_ADAPTER_LABEL} | GPS: {snap['status']} (open Menu to change)"
            )

    def _update_clock(self, _dt):
        self.root_ui.clock_label.text = datetime.now().strftime("%H:%M")

    def set_logging_enabled(self, enabled):
        self.logging_enabled = bool(enabled)

    def on_destination_selected(self, dest_lonlat, _label_name):
        self.destination_lonlat = list(dest_lonlat)
        with self._osrm_lock:
            self._last_osrm_fetch = 0.0
        self.trigger_osrm_fetch(self.active_pos, force=True)

    def on_route_cleared(self):
        self.destination_lonlat = None

    def refresh_nearby_streets(self, center_lonlat, force=False):
        now_m = time.monotonic()
        with self._overpass_lock:
            if self._fetching_overpass:
                return
            if not force:
                if self._last_overpass_center is not None:
                    if get_distance_meters(center_lonlat, self._last_overpass_center) < 80.0:
                        return
                elif now_m - self._last_overpass_attempt < 10.0:
                    return
            self._fetching_overpass = True
            self._last_overpass_attempt = now_m

        threading.Thread(
            target=self._overpass_worker,
            args=(list(center_lonlat),),
            daemon=True,
        ).start()

    def _overpass_worker(self, center_coord):
        lon, lat = center_coord[0], center_coord[1]
        query = (
            f'[out:json][timeout:18];way["highway"~"^(motorway|motorway_link|trunk|'
            f'trunk_link|primary|primary_link|secondary|secondary_link|tertiary|'
            f'tertiary_link|unclassified|residential|living_street|service)$"]'
            f'(around:250,{lat},{lon});out geom;'
        )
        encoded_q = urllib.parse.quote(query)
        endpoints = [
            "https://overpass-api.de/api/interpreter?data=" + encoded_q,
            "https://overpass.kumi.systems/api/interpreter?data=" + encoded_q,
        ]
        ways = []
        status = "streets busy"
        succeeded = False
        for url in endpoints:
            try:
                payload = http_get_json(url, timeout=18)
                elements = (payload or {}).get("elements") or []
                ways = [el for el in elements if el.get("type") == "way" and el.get("geometry")]
                status = f"{len(ways)} streets"
                succeeded = True
                break
            except Exception:
                continue

        speed_limit = nearest_osm_speed_limit([lon, lat], ways)

        with self._overpass_lock:
            self._fetching_overpass = False
            if succeeded:
                self._last_overpass_center = [float(lon), float(lat)]
            else:
                self._last_overpass_center = None

        Clock.schedule_once(
            lambda _dt: (
                self.root_ui.nav_widget.set_streets_data(ways, status),
                self.root_ui.speed_limit_sign.set_speed_limit(speed_limit),
            )
        )

    def trigger_osrm_fetch(self, start_lonlat, force=False):
        if not self.destination_lonlat or not start_lonlat:
            return
        now_m = time.monotonic()
        with self._osrm_lock:
            if not force and (now_m - self._last_osrm_fetch < OSRM_MIN_INTERVAL_S):
                return
            self._last_osrm_fetch = now_m

        threading.Thread(
            target=self._fetch_osrm_worker,
            args=(list(start_lonlat), list(self.destination_lonlat)),
            daemon=True,
        ).start()

    def _fetch_osrm_worker(self, start_coord, end_coord):
        url = (
            f"https://router.project-osrm.org/route/v1/driving/"
            f"{start_coord[0]},{start_coord[1]};{end_coord[0]},{end_coord[1]}"
            f"?overview=full&geometries=geojson&steps=true"
        )
        try:
            data = http_get_json(url, timeout=8)
            if data.get("code") != "Ok" or not data.get("routes"):
                raise ValueError("Route not found")

            route = data["routes"][0]
            coords = route["geometry"]["coordinates"]
            steps = (route.get("legs") or [{}])[0].get("steps") or []
            minutes = round(route["duration"] / 60.0)
            km = route["distance"] / 1000.0
            summary_text = f"{minutes} min • {km:.1f} km"

            Clock.schedule_once(
                lambda _dt: self.root_ui.nav_widget.set_route_data(
                    coords=coords,
                    steps=steps,
                    summary=summary_text,
                    car_pos=start_coord,
                )
            )
        except Exception as exc:
            err_msg = type(exc).__name__
            Clock.schedule_once(lambda _dt: self.root_ui.nav_widget.set_osrm_error(err_msg))

    def update_ui(self, msg):
        Clock.schedule_once(lambda dt: setattr(self.status_label, "text", msg))

    def update_dashboard_values(
        self, rpm_raw, spd_raw, gear="N", temp_val="", air_val=""
    ):
        spd_str = "0" if spd_raw in ("", None) else str(spd_raw)

        rpm_val = 0.0
        if rpm_raw not in ("", None):
            try:
                num = float(rpm_raw)
                rpm_val = num / 1000.0 if num > 100.0 else num
            except (ValueError, TypeError):
                rpm_val = 0.0

        if (
            spd_str == getattr(self, "_ui_last_spd", None)
            and gear == getattr(self, "_ui_last_gear", None)
            and temp_val == getattr(self, "_ui_last_temp", None)
            and air_val == getattr(self, "_ui_last_air", None)
            and abs(rpm_val - getattr(self, "_ui_last_rpm", -1.0)) <= 0.025
        ):
            return

        self._ui_last_spd = spd_str
        self._ui_last_gear = gear
        self._ui_last_temp = temp_val
        self._ui_last_air = air_val
        self._ui_last_rpm = rpm_val

        def _apply(_dt):
            if self.root_ui.speed_label.text != spd_str:
                self.root_ui.speed_label.text = spd_str

            if abs(self.root_ui.rpm_gauge.rpm_x1000 - rpm_val) > 0.025:
                self.root_ui.rpm_gauge.rpm_x1000 = rpm_val

            if self.root_ui.rpm_gauge.gear != gear:
                self.root_ui.rpm_gauge.gear = gear

            if temp_val not in ("", None) and temp_val != "":
                temp_str = f"{temp_val} °C"
                if self.root_ui.temp_value_label.text != temp_str:
                    self.root_ui.temp_value_label.text = temp_str

            if air_val not in ("", None) and air_val != "":
                air_str = f"Air {air_val} °C"
                if self.root_ui.air_temp_label.text != air_str:
                    self.root_ui.air_temp_label.text = air_str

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
        """Parse '<len>61<PID><data...>' lines. Data can be 1 byte (PID 81/89)
        or 2 bytes (RPM, speed, ...); the length byte tells us which."""
        for line in re.split(r"[\r\n>|]+", raw_blob):
            m = re.match(r"^([0-9A-Fa-f]{2})61([0-9A-Fa-f]{2})([0-9A-Fa-f]+)$", line.strip())
            if not m:
                continue
            try:
                data_bytes = int(m.group(1), 16) - 2
                data_hex = m.group(3)
                if data_bytes > 0 and len(data_hex) >= data_bytes * 2:
                    data_hex = data_hex[: data_bytes * 2]
                store[m.group(2).upper()] = int(data_hex, 16)
            except ValueError:
                pass

    def log_loop(self, session_id):
        if self.no_adapter_selected or not self.selected_mac:
            self.update_ui(
                f"Bluetooth: {NO_ADAPTER_LABEL} (GPS & navigation active; open Menu to select)"
            )
            return

        if autoclass is None:
            self.update_ui("Desktop / non-Android mode: Bluetooth SPP skipped.")
            return

        target_mac = self.selected_mac
        target_name = self.selected_device_name or "Paired Device"
        sock = None
        in_s = None
        out_s = None
        csv_path = None
        try:
            BluetoothAdapter = autoclass("android.bluetooth.BluetoothAdapter")
            UUID = autoclass("java.util.UUID")
            Integer = autoclass("java.lang.Integer")
            dev = BluetoothAdapter.getDefaultAdapter().getRemoteDevice(target_mac)

            try:
                sock = dev.createInsecureRfcommSocketToServiceRecord(
                    UUID.fromString(SPP_UUID)
                )
                sock.connect()
            except Exception:
                m = dev.getClass().getDeclaredMethod("createRfcommSocket", [Integer.TYPE])
                sock = m.invoke(dev, [Integer(1)])
                sock.connect()

            in_s = sock.getInputStream()
            out_s = sock.getOutputStream()

            self.update_ui(f"Connected to {target_name}! Initializing Marelli 7SM (7E0)...")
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
            csv_name = f"hypermotard_fastlog_{ts}.csv"

            headers = [
                "Timestamp_ms",
                "RPM",
                "Speed_kmh",
                "TPS_pct",
                "Gear",
                "GPS_Lat",
                "GPS_Lon",
                "Twistgrip_pct",
                "OilTemp_C",
                "SlowPID",
                "STFT1_pct",
                "STFT2_pct",
            ]

            start_t = time.monotonic()
            cycle = 0
            oil_temp = ""
            air_temp = ""
            latest = {}

            with CsvSink(csv_name) as f:
                csv_path = f.location
                self.update_ui(f"Logging file: {csv_path}")
                w = csv.writer(f)
                w.writerow(headers)

                while self.running and session_id == self._bt_session_id:
                    if cycle % 15 == 0:
                        self.send_cmd(in_s, out_s, "021001", wait=0.03)

                    logging_enabled = self.logging_enabled
                    slow_pids = SLOW_PIDS if logging_enabled else IDLE_SLOW_PIDS
                    slow_pid = slow_pids[cycle % len(slow_pids)]
                    poll_pids = FAST_PIDS
                    if logging_enabled:
                        poll_pids += LOGGING_FAST_PIDS
                    poll_pids += (slow_pid,)
                    if DIAG_PIDS and cycle % DIAG_EVERY == 0:
                        poll_pids += (DIAG_PIDS[(cycle // DIAG_EVERY) % len(DIAG_PIDS)],)

                    vals = {}
                    raw_blob = ""
                    for pid in poll_pids:
                        reply = self.send_cmd(in_s, out_s, f"0221{pid}", wait=0.005)
                        raw_blob += "\n" + reply

                    if cycle % 40 == 0:
                        for pid in SLOW40_PIDS:
                            reply = self.send_cmd(in_s, out_s, f"0221{pid}", wait=0.005)
                            raw_blob += "\n" + reply

                    self.extract_all_pids(raw_blob, vals)
                    latest.update(vals)
                    if not logging_enabled:
                        for pid in LOGGING_ONLY_PIDS:
                            latest.pop(pid, None)

                    if "34" in latest:
                        oil_temp = latest["34"] - 40
                    if "31" in latest:
                        air_temp = latest["31"] - 40

                    ts_ms = now_ms_str()
                    t_now = round(time.monotonic() - start_t, 3)

                    rpm = latest.get("30", "")
                    spd = latest.get("79", "")
                    clutch = latest.get("89", "")
                    neutral = latest.get("81", "")
                    gear = calculate_gear(rpm, spd, clutch, neutral)

                    tps = round(latest["3C"] / 10.0, 1) if "3C" in latest else ""
                    aps = round(latest["3B"] / 10.0, 1) if "3B" in latest else ""
                    stft1 = (
                        round((latest["59"] - 40000) / 400.0, 2) if "59" in latest else ""
                    )
                    stft2 = (
                        round((latest["5A"] - 40000) / 400.0, 2) if "5A" in latest else ""
                    )
                    gps_snap = self.gps.snapshot()

                    if gps_snap["lat"] != "" and gps_snap["lon"] != "":
                        self.active_pos = [float(gps_snap["lon"]), float(gps_snap["lat"])]
                        self.refresh_nearby_streets(self.active_pos)
                        self.trigger_osrm_fetch(self.active_pos)

                    if logging_enabled and self.logging_enabled:
                        w.writerow(
                            [
                                ts_ms,
                                rpm,
                                spd,
                                tps,
                                gear,
                                gps_snap["lat"],
                                gps_snap["lon"],
                                aps,
                                oil_temp,
                                slow_pid,
                                stft1,
                                stft2,
                            ]
                        )
                        f.flush()

                    self.update_dashboard_values(
                        rpm,
                        spd,
                        gear=gear,
                        temp_val=oil_temp,
                        air_val=air_temp,
                    )

                    if cycle % 3 == 0:
                        hz = round(cycle / t_now, 1) if t_now > 0.5 else 0.0
                        log_state = (
                            "RECORDING" if self.logging_enabled else "PAUSED (NO FILE WRITE)"
                        )
                        gps_txt = (
                            f"{gps_snap['lat']},{gps_snap['lon']} ({gps_snap['status']})"
                            if gps_snap["lat"] != ""
                            else gps_snap["status"]
                        )
                        self.update_ui(
                            f"[{target_name}] [{log_state}] ({hz} Hz | {ts_ms})\n"
                            f"RPM: {rpm} | Spd: {spd} km/h | Gear: {gear}\n"
                            f"TPS: {tps}% | Grip: {aps}% | Oil: {oil_temp}°C | Air: {air_temp}°C\n"
                            f"STFT1: {stft1}% | STFT2: {stft2}% | Slow: {slow_pid}\n"
                            f"GPS: {gps_txt} | File: {csv_path}"
                        )
                    cycle += 1

        except Exception as e:
            if session_id == self._bt_session_id:
                self.update_ui(f"Error ({target_name}):\n{e}")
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
        self._bt_session_id += 1


if __name__ == "__main__":
    DucatiFastLoggerApp().run()
