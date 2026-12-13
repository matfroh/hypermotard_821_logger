import csv
import math
import os
import re
import threading
import time
import urllib.parse
from datetime import datetime

import requests
import urllib3
from kivy.app import App
from kivy.clock import Clock
from kivy.graphics import (
    Color,
    Ellipse,
    Line,
    PopMatrix,
    PushMatrix,
    Rectangle,
    Rotate,
    RoundedRectangle,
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

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

try:
    from jnius import PythonJavaClass, autoclass, java_method
except Exception:
    autoclass = None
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
LOGGING_SLOW_PIDS = ("3B", "44", "59", "5A", "57", "58")
IDLE_SLOW_PIDS = ("31", "89", "81")  # Air temp, clutch, neutral
SLOW_PIDS = LOGGING_SLOW_PIDS + IDLE_SLOW_PIDS
LOGGING_ONLY_PIDS = LOGGING_FAST_PIDS + LOGGING_SLOW_PIDS

# Polled together every 40 rows: 34 = oil temp
SLOW40_PIDS = ("34",)

DIAG_PIDS = ()
DIAG_EVERY = 2
LOG_RAW = True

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
                            width=max(6.0, 15.0 * feather),
                            cap="round",
                            joint="round",
                        )
                    else:
                        Color(0.62, 0.70, 0.80, feather * 0.60)
                        Line(
                            points=pts,
                            width=max(3.6, 9.0 * feather),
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
        on_open_bt_picker=None,
        get_current_pos=None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.on_select_destination = on_select_destination
        self.on_clear_route = on_clear_route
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

        self.end_route_btn = Button(
            text="End",
            font_size="22sp",
            bold=True,
            background_color=(0.68, 0.12, 0.12, 0.96),
            color=(1, 1, 1, 1),
            opacity=0,
            disabled=True,
        )
        self.end_route_btn.bind(on_release=self._on_end_route_clicked)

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

        # Small bottom-left Bluetooth icon button + status text beside it
        self.bt_btn = BluetoothIconButton(
            on_click=self._on_bt_icon_clicked,
            pos_hint={"x": 0.025, "y": 0.02},
        )
        self.add_widget(self.bt_btn)

        self.status_label = Label(
            text="Initializing...",
            font_size="10sp",
            color=(0.72, 0.76, 0.80, 1),
            size_hint=(0.40, 0.11),
            pos_hint={"x": 0.075, "y": 0.015},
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
            spacing=4,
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
        Clock.schedule_once(self._layout_navigation_hud, 0)

    def _on_bt_icon_clicked(self):
        if callable(self.on_open_bt_picker):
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
            font_size="16sp",
            bold=True,
            color=(0.78, 0.86, 0.96, 1),
            halign="left",
            valign="middle",
            padding=[12, 8],
        )
        lbl.bind(size=self._sync_text_size)
        self.suggestions_box.add_widget(lbl)
        self.suggestions_box.height = 90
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
        row_h = 210
        visible_feats = features[:5]
        effective_count = max(2, len(visible_feats)) if len(visible_feats) == 1 else len(visible_feats)
        each_h = (effective_count * row_h) / float(len(visible_feats))

        for feat in visible_feats:
            props = feat.get("properties") or {}
            main_title = props.get("name") or props.get("street") or props.get("city") or query
            sub_parts = [
                props.get("street"),
                props.get("housenumber"),
                props.get("postcode"),
                props.get("city"),
                props.get("country"),
            ]
            sub_title = ", ".join([str(p) for p in sub_parts if p])
            label_txt = f"{main_title}" + (f"\n{sub_title}" if sub_title else "")

            btn = Button(
                text=label_txt,
                font_size="16sp",
                halign="left",
                valign="middle",
                size_hint_y=None,
                height=each_h,
                background_color=(0.10, 0.16, 0.27, 0.98),
                color=(0.94, 0.97, 1.0, 1),
                shorten=True,
                shorten_from="right",
            )
            btn.bind(size=self._sync_text_size)
            btn.bind(on_release=lambda _b, f=feat, q=query: self._pick_feature(f, q))
            self.suggestions_box.add_widget(btn)

        self.suggestions_box.height = effective_count * row_h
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
        self.side_btns.width = 104
        self.nav_widget.set_routing_state(str(short_name))

        if callable(self.on_select_destination):
            self.on_select_destination(dest_lonlat, str(short_name))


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
        self.root_ui.bt_btn.has_device = bool(self.selected_mac)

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
                f"BT: {NO_ADAPTER_LABEL} | GPS: {snap['status']} (tap BT icon to change)"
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

        with self._overpass_lock:
            self._fetching_overpass = False
            if succeeded:
                self._last_overpass_center = [float(lon), float(lat)]
            else:
                self._last_overpass_center = None

        Clock.schedule_once(
            lambda _dt: self.root_ui.nav_widget.set_streets_data(ways, status)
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
                f"Bluetooth: {NO_ADAPTER_LABEL} (GPS & navigation active; tap BT icon to select)"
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
            raw_name = f"hypermotard_fastlog_{ts}_raw.csv"

            headers = [
                "Timestamp_ms",
                "Time_s",
                "Elapsed_ms",
                "RPM",
                "Speed_kmh",
                "Gear",
                "TPS_pct",
                "Twistgrip_pct",
                "PID44_x0.01",
                "STFT1_pct",
                "STFT2_pct",
                "PID57_raw",
                "PID58_raw",
                "OilTemp_C",
                "AirTemp_C",
                "Clutch89",
                "Neutral81",
                "GPS_Lat",
                "GPS_Lon",
                "GPS_Alt_m",
                "GPS_Speed_mps",
                "GPS_Age_s",
                "SlowPID",
            ]

            start_t = time.monotonic()
            cycle = 0
            oil_temp = ""
            air_temp = ""
            latest = {}

            with CsvSink(csv_name) as f, CsvSink(raw_name) as rf:
                csv_path = f.location
                self.update_ui(f"Logging file: {csv_path}")
                w = csv.writer(f)
                w.writerow(headers)
                rw = csv.writer(rf)
                rw.writerow(["Timestamp_ms", "Time_s", "Cycle", "Cmd", "Reply"])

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
                    raw_rows = []
                    for pid in poll_pids:
                        reply = self.send_cmd(in_s, out_s, f"0221{pid}", wait=0.005)
                        raw_blob += "\n" + reply
                        raw_rows.append(
                            (
                                now_ms_str(),
                                round(time.monotonic() - start_t, 3),
                                f"0221{pid}",
                                reply,
                            )
                        )

                    if cycle % 40 == 0:
                        for pid in SLOW40_PIDS:
                            reply = self.send_cmd(in_s, out_s, f"0221{pid}", wait=0.005)
                            raw_blob += "\n" + reply
                            raw_rows.append(
                                (
                                    now_ms_str(),
                                    round(time.monotonic() - start_t, 3),
                                    f"0221{pid}",
                                    reply,
                                )
                            )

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
                    elapsed_s = time.monotonic() - start_t
                    t_now = round(elapsed_s, 3)
                    elapsed_ms = int(round(elapsed_s * 1000.0))

                    rpm = latest.get("30", "")
                    spd = latest.get("79", "")
                    clutch = latest.get("89", "")
                    neutral = latest.get("81", "")
                    gear = calculate_gear(rpm, spd, clutch, neutral)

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
                    gps_snap = self.gps.snapshot()

                    if gps_snap["lat"] != "" and gps_snap["lon"] != "":
                        self.active_pos = [float(gps_snap["lon"]), float(gps_snap["lat"])]
                        self.refresh_nearby_streets(self.active_pos)
                        self.trigger_osrm_fetch(self.active_pos)

                    if logging_enabled and self.logging_enabled:
                        w.writerow(
                            [
                                ts_ms,
                                t_now,
                                elapsed_ms,
                                rpm,
                                spd,
                                gear,
                                tps,
                                aps,
                                inj1,
                                stft1,
                                stft2,
                                o2_1,
                                o2_2,
                                oil_temp,
                                air_temp,
                                clutch,
                                neutral,
                                gps_snap["lat"],
                                gps_snap["lon"],
                                gps_snap["alt"],
                                gps_snap["speed_mps"],
                                gps_snap["age_s"],
                                slow_pid,
                            ]
                        )
                        f.flush()

                        if LOG_RAW:
                            for t_ms_req, t_req, cmd, reply in raw_rows:
                                rw.writerow(
                                    [
                                        t_ms_req,
                                        t_req,
                                        cycle,
                                        cmd,
                                        reply.strip().replace("\n", "|"),
                                    ]
                                )
                            rf.flush()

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
                            f"TPS: {tps}% | Grip: {aps}% | Air: {air_temp}°C\n"
                            f"Inj*: {inj1} | Oil: {oil_temp}°C | T1: {stft1}% | T2: {stft2}%\n"
                            f"O2: {o2_1}/{o2_2} | Clt89: {clutch} | Neu81: {neutral}\n"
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
