"""Lightweight native Windows services for the 165 FPS Liquid Glass Dynamic Island.

Provides:
1. CoreAudioVolumeController — Pure ctypes COM IAudioEndpointVolume (0ms master volume & mute)
2. SystemTelemetryReader     — Pure Win32 CPU %, RAM %, Battery % & Camera/Mic Privacy Dots
3. LiveLyricsFetcher         — Async LRCLIB synced LRC fetcher with persistent atomic disk cache
4. MediaMonitorWorker        — Native WinRT SMTC (Spotify, Chrome/YouTube, Edge, Apple Music, VLC)
"""

from __future__ import annotations

import asyncio
from bisect import bisect_right
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import queue
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid
import winreg

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QColor, QImage

from .paths import data_root
from .ui.apple_tokens import extract_dominant_color


# ---------------------------------------------------------------------------
# Data Snapshots
# ---------------------------------------------------------------------------
@dataclass
class MediaSnapshot:
    has_media: bool = False
    is_playing: bool = False
    source_app: str = ""
    title: str = ""
    artist: str = ""
    album: str = ""
    duration_sec: float = 0.0
    position_sec: float = 0.0
    position_anchor_ts: float = 0.0
    playback_rate: float = 1.0
    session_index: int = 0
    session_count: int = 0
    track_key: str = ""
    artwork: QImage | None = None
    ambient_color: QColor | None = None

    def interpolated_position(self, now: float | None = None) -> float:
        """Smooth 165 FPS playback clock without polling SMTC every frame."""
        t = time.monotonic() if now is None else float(now)
        if not self.is_playing or self.position_anchor_ts <= 0.0:
            pos = self.position_sec
        else:
            dt = max(0.0, t - self.position_anchor_ts)
            pos = self.position_sec + dt * max(0.25, min(2.5, self.playback_rate))
        if self.duration_sec > 0.0:
            return max(0.0, min(self.duration_sec, pos))
        return max(0.0, pos)


@dataclass
class SystemTelemetry:
    cpu_pct: float = 0.0
    ram_pct: int = 0
    ram_used_gb: float = 0.0
    ram_total_gb: float = 0.0
    battery_pct: int = 100
    battery_charging: bool = False
    has_battery: bool = False
    cam_in_use: bool = False
    mic_in_use: bool = False


# ---------------------------------------------------------------------------
# 1. Pure Win32 ctypes COM Master Volume Controller (Zero Dependencies!)
# ---------------------------------------------------------------------------
class _GUID(ctypes.Structure):
    _fields_ = [
        ("D1", ctypes.c_uint32),
        ("D2", ctypes.c_uint16),
        ("D3", ctypes.c_uint16),
        ("D4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, s: str) -> "_GUID":
        return cls.from_buffer_copy(uuid.UUID(s).bytes_le)


_CLSID_MMDeviceEnumerator = _GUID.from_str("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_IMMDeviceEnumerator = _GUID.from_str("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_IID_IAudioEndpointVolume = _GUID.from_str("{5CDF2C82-841E-4546-9722-0CF74078229A}")


class CoreAudioVolumeController:
    """Thread-safe pure Win32 CoreAudio master volume & mute controller."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ole32 = ctypes.windll.ole32
        self._ole32.CoCreateInstance.argtypes = (
            ctypes.POINTER(_GUID),
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        )
        self._ole32.CoCreateInstance.restype = ctypes.c_long

    def _with_endpoint(self, fn):
        with self._lock:
            self._ole32.CoInitializeEx(None, 0)
            enum_p = ctypes.c_void_p()
            dev_p = ctypes.c_void_p()
            vol_p = ctypes.c_void_p()
            e_vt = d_vt = v_vt = None
            try:
                hr = self._ole32.CoCreateInstance(
                    ctypes.byref(_CLSID_MMDeviceEnumerator),
                    None,
                    23,  # CLSCTX_ALL
                    ctypes.byref(_IID_IMMDeviceEnumerator),
                    ctypes.byref(enum_p),
                )
                if hr != 0 or not enum_p.value:
                    return None
                e_vt = ctypes.cast(
                    ctypes.cast(enum_p, ctypes.POINTER(ctypes.c_void_p))[0],
                    ctypes.POINTER(ctypes.c_void_p),
                )
                get_def = ctypes.WINFUNCTYPE(
                    ctypes.c_long,
                    ctypes.c_void_p,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.POINTER(ctypes.c_void_p),
                )(e_vt[4])
                if get_def(enum_p, 0, 1, ctypes.byref(dev_p)) != 0 or not dev_p.value:
                    return None
                d_vt = ctypes.cast(
                    ctypes.cast(dev_p, ctypes.POINTER(ctypes.c_void_p))[0],
                    ctypes.POINTER(ctypes.c_void_p),
                )
                activate = ctypes.WINFUNCTYPE(
                    ctypes.c_long,
                    ctypes.c_void_p,
                    ctypes.POINTER(_GUID),
                    wintypes.DWORD,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p),
                )(d_vt[3])
                if activate(dev_p, ctypes.byref(_IID_IAudioEndpointVolume), 23, None, ctypes.byref(vol_p)) != 0 or not vol_p.value:
                    return None
                v_vt = ctypes.cast(
                    ctypes.cast(vol_p, ctypes.POINTER(ctypes.c_void_p))[0],
                    ctypes.POINTER(ctypes.c_void_p),
                )
                return fn(vol_p, v_vt)
            except Exception:
                return None
            finally:
                for ptr, vt in ((vol_p, v_vt), (dev_p, d_vt), (enum_p, e_vt)):
                    if ptr and ptr.value and vt is not None:
                        try:
                            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])(ptr)
                        except Exception:
                            pass

    def get_volume(self) -> tuple[float, bool]:
        """Return (scalar_0_to_1, is_muted)."""
        def _read(vol_p, v_vt):
            get_vol = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float)
            )(v_vt[9])
            get_mute = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL)
            )(v_vt[15])
            lvl = ctypes.c_float(0.5)
            muted = wintypes.BOOL(0)
            get_vol(vol_p, ctypes.byref(lvl))
            get_mute(vol_p, ctypes.byref(muted))
            return max(0.0, min(1.0, float(lvl.value))), bool(muted.value)

        res = self._with_endpoint(_read)
        return res if res is not None else (0.5, False)

    def set_volume(self, level: float) -> tuple[float, bool]:
        clamped = max(0.0, min(1.0, float(level)))

        def _write(vol_p, v_vt):
            set_vol = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_float, ctypes.c_void_p
            )(v_vt[7])
            set_mute = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, wintypes.BOOL, ctypes.c_void_p
            )(v_vt[14])
            set_vol(vol_p, ctypes.c_float(clamped), None)
            if clamped > 0.005:
                set_mute(vol_p, wintypes.BOOL(0), None)
            return clamped, (clamped <= 0.005)

        res = self._with_endpoint(_write)
        return res if res is not None else (clamped, False)

    def step_volume(self, delta: float) -> tuple[float, bool]:
        cur, _ = self.get_volume()
        return self.set_volume(cur + float(delta))

    def toggle_mute(self) -> tuple[float, bool]:
        def _toggle(vol_p, v_vt):
            get_vol = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float)
            )(v_vt[9])
            get_mute = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL)
            )(v_vt[15])
            set_mute = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, wintypes.BOOL, ctypes.c_void_p
            )(v_vt[14])
            lvl = ctypes.c_float(0.5)
            muted = wintypes.BOOL(0)
            get_vol(vol_p, ctypes.byref(lvl))
            get_mute(vol_p, ctypes.byref(muted))
            new_m = not bool(muted.value)
            set_mute(vol_p, wintypes.BOOL(1 if new_m else 0), None)
            return max(0.0, min(1.0, float(lvl.value))), new_m

        res = self._with_endpoint(_toggle)
        return res if res is not None else (0.5, False)


# ---------------------------------------------------------------------------
# 2. Pure Win32 System Telemetry & iOS Camera/Mic Privacy Dots
# ---------------------------------------------------------------------------
class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_byte),
        ("BatteryFlag", ctypes.c_byte),
        ("BatteryLifePercent", ctypes.c_byte),
        ("SystemStatusFlag", ctypes.c_byte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


def _ft_to_int(ft: _FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def _is_consent_device_active(device_name: str) -> bool:
    """Detect whether ANY Windows app is currently using 'webcam' or 'microphone' via Registry."""
    base = rf"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\{device_name}"

    def _scan_key(path: str) -> bool:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as k:
                sub_count = winreg.QueryInfoKey(k)[0]
                for i in range(sub_count):
                    sub_name = winreg.EnumKey(k, i)
                    sub_path = f"{path}\\{sub_name}"
                    if sub_name == "NonPackaged":
                        if _scan_key(sub_path):
                            return True
                        continue
                    try:
                        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub_path) as sk:
                            start_val, _ = winreg.QueryValueEx(sk, "LastUsedTimeStart")
                            stop_val, _ = winreg.QueryValueEx(sk, "LastUsedTimeStop")
                            if int(start_val) > 0 and int(stop_val) == 0:
                                return True
                    except OSError:
                        continue
        except OSError:
            pass
        return False

    return _scan_key(base)


class SystemTelemetryReader:
    """Zero-dependency native Win32 CPU %, RAM %, Battery & Camera/Mic Privacy Dots."""

    def __init__(self) -> None:
        self._prev_idle = 0
        self._prev_total = 0

    def sample(self, check_privacy_dots: bool = True) -> SystemTelemetry:
        tel = SystemTelemetry()
        # 1. CPU % via GetSystemTimes delta
        try:
            idle, kern, user = _FILETIME(), _FILETIME(), _FILETIME()
            if ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user)
            ):
                i_v = _ft_to_int(idle)
                t_v = _ft_to_int(kern) + _ft_to_int(user)
                if self._prev_total > 0 and t_v > self._prev_total:
                    d_tot = t_v - self._prev_total
                    d_idl = max(0, i_v - self._prev_idle)
                    tel.cpu_pct = max(0.0, min(100.0, (1.0 - d_idl / float(d_tot)) * 100.0))
                self._prev_idle = i_v
                self._prev_total = t_v
        except Exception:
            pass

        # 2. RAM % & GB via GlobalMemoryStatusEx
        try:
            ms = _MEMORYSTATUSEX()
            ms.dwLength = ctypes.sizeof(ms)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                tel.ram_pct = int(ms.dwMemoryLoad)
                tel.ram_total_gb = round(ms.ullTotalPhys / 1073741824.0, 1)
                tel.ram_used_gb = round((ms.ullTotalPhys - ms.ullAvailPhys) / 1073741824.0, 1)
        except Exception:
            pass

        # 3. Battery via GetSystemPowerStatus
        try:
            ps = _SYSTEM_POWER_STATUS()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(ps)):
                flag = int(ps.BatteryFlag) & 0xFF
                pct = int(ps.BatteryLifePercent) & 0xFF
                if flag != 128 and flag != 255 and pct <= 100:
                    tel.has_battery = True
                    tel.battery_pct = pct
                    tel.battery_charging = bool((int(ps.ACLineStatus) & 0xFF) == 1 or (flag & 8))
        except Exception:
            pass

        # 4. iOS Camera & Mic Privacy Dots
        if check_privacy_dots:
            tel.cam_in_use = _is_consent_device_active("webcam")
            tel.mic_in_use = _is_consent_device_active("microphone")
        return tel


# ---------------------------------------------------------------------------
# 3. Native Live Synced Lyrics Parser & Cached LRCLIB Fetcher
# ---------------------------------------------------------------------------
_LRC_TS_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_ENHANCED_WORD_RE = re.compile(r"<\d{1,3}:\d{2}(?:[.:]\d{1,3})?>")
_NOISE_TAG_RE = re.compile(
    r"(\(|\[|\|)\s*(official\s*(music\s*)?(video|mv|audio|lyric[s]?|visualizer|performance)|"
    r"lyric[s]?\s*video|m/v|mv|hd|4k|remaster(ed)?|slowed(\s*\+\s*reverb)?|sped\s*up|nightcore|"
    r"prod\.?[^)\]|]*|feat\.?[^)\]|]*|ft\.?[^)\]|]*)(\)|\]|$)",
    re.IGNORECASE,
)


_BROWSER_SUFFIX_RE = re.compile(
    r"\s*[-–—|]\s*(youtube(\s*music)?|spotify|soundcloud|apple\s*music|chrome|microsoft\s*edge)\s*$",
    re.IGNORECASE,
)


def clean_track_metadata(title: str, artist: str) -> tuple[str, str]:
    """Strip YouTube MV / Official Video / browser suffix / pipe noise so LRCLIB matches accurately."""
    t = (title or "").strip()
    a = (artist or "").strip()
    if a.lower().endswith(" - topic"):
        a = a[:-8].strip()
    t = _BROWSER_SUFFIX_RE.sub("", t).strip()
    # Handle "Artist - Song Title | Official MV" when artist is missing or just browser/app name
    if " - " in t and (not a or a.lower() in ("youtube", "youtube music", "chrome", "edge", "topic", "vlc")):
        parts = t.split(" - ", 1)
        if len(parts[0].strip()) >= 2 and len(parts[1].strip()) >= 2:
            a = parts[0].strip()
            t = parts[1].strip()
    if "|" in t:
        t = t.split("|", 1)[0].strip()
    t = _NOISE_TAG_RE.sub("", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -–—|")
    a = re.sub(r"\s*,\s*.*$", "", a).strip() if len(a) > 36 else a
    return t, a


def parse_lrc(lrc_text: str) -> list[tuple[float, str]]:
    """Parse LRC synced lyrics into sorted (timestamp_sec, clean_line) tuples."""
    if not lrc_text:
        return []
    out: list[tuple[float, str]] = []
    # Support inline missing-newline LRC lines too
    normalized = re.sub(r"(?<!\n)(?=\[\d{1,3}:\d{2})", "\n", lrc_text)
    for raw_line in normalized.splitlines():
        matches = list(_LRC_TS_RE.finditer(raw_line))
        if not matches:
            continue
        text = _LRC_TS_RE.sub("", raw_line)
        text = _ENHANCED_WORD_RE.sub("", text).strip()
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac_s = m.group(3) or "0"
            frac = int(frac_s) / (1000.0 if len(frac_s) == 3 else (100.0 if len(frac_s) == 2 else 10.0))
            ts = mins * 60.0 + secs + frac
            out.append((ts, text))
    out.sort(key=lambda pair: pair[0])
    return out


def lookup_active_lyrics(
    lines: list[tuple[float, str]],
    pos_sec: float,
    offset_sec: float = 0.0,
) -> tuple[str, str, str, float]:
    """Return (prev_line, cur_line, next_line, cur_progress_0_to_1) via O(log N) binary search."""
    if not lines:
        return "", "", "", 0.0
    t = float(pos_sec) + float(offset_sec)
    timestamps = [p[0] for p in lines]
    idx = bisect_right(timestamps, t) - 1
    if idx < 0:
        return "", "", lines[0][1] if lines else "", 0.0
    cur_ts, cur_txt = lines[idx]
    prev_txt = lines[idx - 1][1] if idx > 0 else ""
    next_txt = lines[idx + 1][1] if (idx + 1) < len(lines) else ""
    next_ts = lines[idx + 1][0] if (idx + 1) < len(lines) else (cur_ts + 4.5)
    # Clear during long instrumental breaks (> 6s after line ended)
    span = max(0.4, next_ts - cur_ts)
    if not cur_txt and span > 5.0:
        return prev_txt, "", next_txt, 0.0
    prog = max(0.0, min(1.0, (t - cur_ts) / span))
    return prev_txt, cur_txt, next_txt, prog


class LiveLyricsFetcher:
    """Thread-safe LRCLIB synced lyrics client with persistent JSON disk cache."""

    def __init__(self, cache_dir: Path | None = None) -> None:
        self._cache_dir = cache_dir or (data_root() / "lyrics_cache")
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._mem_cache: dict[str, list[tuple[float, str]]] = {}

    def _cache_file(self, key: str) -> Path:
        h = hashlib.sha256(key.encode("utf-8", errors="ignore")).hexdigest()[:24]
        return self._cache_dir / f"{h}.json"

    def fetch_synced(self, title: str, artist: str, duration_sec: float = 0.0) -> list[tuple[float, str]]:
        clean_t, clean_a = clean_track_metadata(title, artist)
        if not clean_t or len(clean_t) < 2:
            return []
        key = f"{clean_t.lower()}|{clean_a.lower()}"
        if key in self._mem_cache:
            return self._mem_cache[key]

        cf = self._cache_file(key)
        now = time.time()
        if cf.exists():
            try:
                rec = json.loads(cf.read_text(encoding="utf-8"))
                ttl = 14 * 86400 if rec.get("found") else 2 * 86400
                if (now - float(rec.get("ts", 0))) < ttl:
                    parsed = parse_lrc(str(rec.get("lrc", "")))
                    self._mem_cache[key] = parsed
                    return parsed
            except Exception:
                pass

        lrc_raw = self._query_lrclib(clean_t, clean_a, duration_sec)
        parsed = parse_lrc(lrc_raw)
        self._mem_cache[key] = parsed
        try:
            cf.write_text(
                json.dumps({"ts": now, "found": bool(parsed), "lrc": lrc_raw}, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            pass
        return parsed

    @staticmethod
    def _http_json(url: str, timeout: float = 4.0):
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "FaceLockAI-LiquidGlass/1.6.0 (https://github.com/mamungthoi-ctrl/FaceLock-AI)"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode("utf-8", errors="ignore"))

    def _query_lrclib(self, title: str, artist: str, duration_sec: float) -> str:
        # 1) Exact match endpoint
        if artist:
            params = {"track_name": title, "artist_name": artist}
            if duration_sec > 20.0:
                params["duration"] = str(int(round(duration_sec)))
            url = "https://lrclib.net/api/get?" + urllib.parse.urlencode(params)
            try:
                data = self._http_json(url)
                if isinstance(data, dict) and data.get("syncedLyrics"):
                    return str(data["syncedLyrics"])
            except Exception:
                pass

        # 2) Fuzzy search endpoint with strict duration & title match guard
        q = f"{title} {artist}".strip() if artist else title
        url = "https://lrclib.net/api/search?" + urllib.parse.urlencode({"q": q})
        try:
            items = self._http_json(url)
            if not isinstance(items, list):
                return ""
            t_words = {w for w in re.findall(r"\w+", title.lower()) if len(w) >= 2}
            best_lrc = ""
            best_score = -1.0
            for it in items[:8]:
                if not isinstance(it, dict) or not it.get("syncedLyrics"):
                    continue
                if it.get("instrumental"):
                    continue
                cand_dur = float(it.get("duration") or 0.0)
                if duration_sec > 25.0 and cand_dur > 25.0 and abs(cand_dur - duration_sec) > 25.0:
                    continue
                cand_name = str(it.get("trackName") or "").lower()
                c_words = {w for w in re.findall(r"\w+", cand_name) if len(w) >= 2}
                overlap = (
                    len(t_words & c_words) / float(max(1, len(t_words)))
                    if t_words
                    else 0.0
                )
                if overlap < 0.55 and title.lower() not in cand_name:
                    continue
                dur_bonus = (
                    max(0.0, 1.0 - abs(cand_dur - duration_sec) / 25.0)
                    if (duration_sec > 25.0 and cand_dur > 25.0)
                    else 0.3
                )
                score = overlap * 2.0 + dur_bonus
                if score > best_score:
                    best_score = score
                    best_lrc = str(it["syncedLyrics"])
            return best_lrc
        except Exception:
            return ""


# ---------------------------------------------------------------------------
# 4. Native WinRT SMTC Media & Telemetry Background Worker (0% Idle Bloat!)
# ---------------------------------------------------------------------------
def _clean_source_badge(aumid: str) -> str:
    low = (aumid or "").lower()
    for needle, label in (
        ("spotify", "SPOTIFY"),
        ("chrome", "CHROME"),
        ("msedge", "EDGE"),
        ("coccoc", "CỐC CỐC"),
        ("brave", "BRAVE"),
        ("firefox", "FIREFOX"),
        ("opera", "OPERA"),
        ("vivaldi", "VIVALDI"),
        ("applemusic", "APPLE MUSIC"),
        ("itunes", "APPLE MUSIC"),
        ("vlc", "VLC"),
        ("foobar", "FOOBAR"),
        ("zune", "MEDIA"),
        ("music", "MUSIC"),
        ("potplayer", "POTPLAYER"),
        ("mpv", "MPV"),
    ):
        if needle in low:
            return label
    raw = (aumid or "").split("!")[0].split("\\")[-1].replace(".exe", "").strip()
    return raw[:14].upper() if raw else "MEDIA"


_SHORT_FEED_HINTS = ("tiktok", "shorts", "reels", "instagram", "threads", "facebook")


class IslandServicesWorker(QThread):
    """Lightweight event-friendly background worker for SMTC Media, Lyrics, Volume & Telemetry."""

    media_updated = Signal(object)              # MediaSnapshot
    lyrics_updated = Signal(str, object)        # (track_key, list[tuple[float, str]])
    volume_changed = Signal(float, bool, bool)  # (level_0_1, is_muted, from_os_key)
    telemetry_updated = Signal(object)          # SystemTelemetry

    def __init__(self, config, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._stop_evt = threading.Event()
        self._cmd_q: queue.Queue[tuple[str, object]] = queue.Queue()
        self._vol = CoreAudioVolumeController()
        self._tel = SystemTelemetryReader()
        self._lyrics = LiveLyricsFetcher()
        self._session_offset = 0
        self._last_art_key = ""
        self._cached_art: QImage | None = None
        self._cached_ambient: QColor | None = None
        self._last_lyrics_key = ""
        self._last_vol_val: float = -1.0
        self._last_vol_muted: bool = False

    def request_stop(self) -> None:
        self._stop_evt.set()

    def play_pause(self) -> None:
        self._cmd_q.put(("play_pause", None))

    def next_track(self) -> None:
        self._cmd_q.put(("next", None))

    def prev_track(self) -> None:
        self._cmd_q.put(("prev", None))

    def seek_to(self, sec: float) -> None:
        self._cmd_q.put(("seek", float(sec)))

    def cycle_session(self) -> None:
        self._cmd_q.put(("cycle_session", None))

    def set_volume(self, level: float) -> None:
        self._cmd_q.put(("set_vol", float(level)))

    def step_volume(self, delta: float) -> None:
        self._cmd_q.put(("step_vol", float(delta)))

    def toggle_mute(self) -> None:
        self._cmd_q.put(("toggle_mute", None))

    def _spawn_lyrics_lookup(self, track_key: str, title: str, artist: str, duration: float) -> None:
        def _bg():
            lines = self._lyrics.fetch_synced(title, artist, duration_sec=duration)
            if not self._stop_evt.is_set():
                self.lyrics_updated.emit(track_key, lines)

        threading.Thread(target=_bg, daemon=True).start()

    def run(self) -> None:
        try:
            asyncio.run(self._async_loop())
        except Exception:
            pass

    async def _decode_thumbnail(self, thumb_ref) -> QImage | None:
        if thumb_ref is None:
            return None
        try:
            from winrt.windows.storage.streams import DataReader

            stream = await asyncio.wait_for(thumb_ref.open_read_async(), timeout=1.5)
            size = int(stream.size)
            if size <= 0 or size > 8 * 1024 * 1024:
                return None
            reader = DataReader(stream.get_input_stream_at(0))
            await asyncio.wait_for(reader.load_async(size), timeout=1.5)
            buf = bytearray(size)
            reader.read_bytes(buf)
            img = QImage.fromData(bytes(buf))
            if img.isNull():
                return None
            if max(img.width(), img.height()) > 160:
                img = img.scaled(
                    160,
                    160,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
            return img
        except Exception:
            return None

    async def _async_loop(self) -> None:
        mgr = None
        try:
            from winrt.windows.media.control import (
                GlobalSystemMediaTransportControlsSessionManager as Mgr,
            )
            mgr = await asyncio.wait_for(Mgr.request_async(), timeout=2.5)
        except Exception:
            mgr = None

        # Initial volume readout
        v0, m0 = self._vol.get_volume()
        self._last_vol_val, self._last_vol_muted = v0, m0
        self.volume_changed.emit(v0, m0, False)

        last_media_ts = 0.0
        last_tel_ts = 0.0
        last_vol_poll_ts = 0.0
        last_sig: tuple | None = None

        while not self._stop_evt.is_set():
            now = time.monotonic()

            # 1) Drain instant interactive commands (play/pause, seek, next/prev, volume)
            while True:
                try:
                    cmd, arg = self._cmd_q.get_nowait()
                except queue.Empty:
                    break
                try:
                    if cmd == "set_vol":
                        nv, nm = self._vol.set_volume(float(arg))
                        self._last_vol_val, self._last_vol_muted = nv, nm
                        self.volume_changed.emit(nv, nm, False)
                    elif cmd == "step_vol":
                        nv, nm = self._vol.step_volume(float(arg))
                        self._last_vol_val, self._last_vol_muted = nv, nm
                        self.volume_changed.emit(nv, nm, False)
                    elif cmd == "toggle_mute":
                        nv, nm = self._vol.toggle_mute()
                        self._last_vol_val, self._last_vol_muted = nv, nm
                        self.volume_changed.emit(nv, nm, False)
                    elif cmd == "cycle_session":
                        self._session_offset += 1
                        last_media_ts = 0.0
                    elif mgr is not None:
                        sess = self._pick_session(mgr)
                        if sess is not None:
                            if cmd == "play_pause":
                                await asyncio.wait_for(sess.try_toggle_play_pause_async(), timeout=1.0)
                            elif cmd == "next":
                                await asyncio.wait_for(sess.try_skip_next_async(), timeout=1.0)
                            elif cmd == "prev":
                                await asyncio.wait_for(sess.try_skip_previous_async(), timeout=1.0)
                            elif cmd == "seek":
                                ticks = int(max(0.0, float(arg)) * 10_000_000)
                                await asyncio.wait_for(sess.try_change_playback_position_async(ticks), timeout=1.0)
                            last_media_ts = 0.0
                except Exception:
                    pass

            # 2) Volume watcher (~350ms) so hardware volume keys trigger the Liquid Glass Volume HUD!
            if (now - last_vol_poll_ts) >= 0.35:
                last_vol_poll_ts = now
                try:
                    cv, cm = self._vol.get_volume()
                    if abs(cv - self._last_vol_val) >= 0.008 or cm != self._last_vol_muted:
                        self._last_vol_val, self._last_vol_muted = cv, cm
                        self.volume_changed.emit(cv, cm, True)
                except Exception:
                    pass

            # 3) WinRT SMTC Media snapshot (~450ms when enabled — 0% CPU when disabled!)
            if self.config.island_media_enabled and mgr is not None and (now - last_media_ts) >= 0.45:
                last_media_ts = now
                snap = await self._poll_smtc(mgr, now)
                sig = (
                    snap.has_media,
                    snap.is_playing,
                    snap.track_key,
                    round(snap.position_sec, 1),
                    round(snap.duration_sec, 1),
                    snap.session_index,
                    snap.session_count,
                )
                if sig != last_sig:
                    last_sig = sig
                    self.media_updated.emit(snap)
            elif not self.config.island_media_enabled and last_sig is not None and last_sig[0]:
                last_sig = (False,)
                self.media_updated.emit(MediaSnapshot(has_media=False))

            # 4) System Telemetry + Camera/Mic Privacy Dots (~1.4s — ultra-lightweight Win32!)
            if (now - last_tel_ts) >= 1.4:
                last_tel_ts = now
                try:
                    tel = self._tel.sample(check_privacy_dots=bool(self.config.island_show_privacy_dots))
                    self.telemetry_updated.emit(tel)
                except Exception:
                    pass

            await asyncio.sleep(0.06)

    def _pick_session(self, mgr):
        try:
            sessions = list(mgr.get_sessions())
            if not sessions:
                return mgr.get_current_session()
            if self._session_offset == 0:
                cur = mgr.get_current_session()
                return cur if cur is not None else sessions[0]
            return sessions[self._session_offset % len(sessions)]
        except Exception:
            return None

    async def _poll_smtc(self, mgr, now: float) -> MediaSnapshot:
        try:
            sessions = list(mgr.get_sessions())
            sess = self._pick_session(mgr)
            if sess is None:
                return MediaSnapshot(has_media=False)

            props = await asyncio.wait_for(sess.try_get_media_properties_async(), timeout=1.2)
            pb = sess.get_playback_info()
            tl = sess.get_timeline_properties()
            src = _clean_source_badge(str(sess.source_app_user_model_id or ""))
            title = str(props.title or "").strip() if props else ""
            artist = str(props.artist or "").strip() if props else ""
            album = str(props.album_title or "").strip() if props else ""

            if not title:
                return MediaSnapshot(has_media=False)

            status_val = int(pb.playback_status) if pb is not None else 0
            # GlobalSystemMediaTransportControlsSessionPlaybackStatus.PLAYING == 4
            is_playing = status_val == 4
            rate = float(pb.playback_rate) if (pb is not None and pb.playback_rate) else 1.0

            dur_sec = max(0.0, float(tl.end_time.total_seconds())) if tl is not None else 0.0
            pos_sec = max(0.0, float(tl.position.total_seconds())) if tl is not None else 0.0
            if tl is not None and tl.last_updated_time is not None and is_playing:
                try:
                    # Compensate elapsed wall time since SMTC last updated position
                    from datetime import datetime, timezone

                    lut = tl.last_updated_time
                    if isinstance(lut, datetime):
                        age = max(0.0, (datetime.now(timezone.utc) - lut.astimezone(timezone.utc)).total_seconds())
                        if age < 600.0:
                            pos_sec = min(dur_sec, pos_sec + age * rate) if dur_sec > 0 else (pos_sec + age * rate)
                except Exception:
                    pass

            # Web Browsing Mode filter: skip short <55s noisy Reels/Shorts/TikTok clips!
            if self.config.island_web_filter_shorts and src in ("CHROME", "EDGE", "CỐC CỐC", "BRAVE", "FIREFOX", "OPERA"):
                low_all = f"{title} {artist}".lower()
                if (0.0 < dur_sec < 55.0) or any(h in low_all for h in _SHORT_FEED_HINTS):
                    return MediaSnapshot(has_media=False)

            tkey = f"{src}|{title}|{artist}"
            if tkey != self._last_art_key:
                self._last_art_key = tkey
                art = await self._decode_thumbnail(props.thumbnail if props else None)
                self._cached_art = art
                self._cached_ambient = extract_dominant_color(art) if art is not None else QColor("#38BDF8")

            if self.config.island_lyrics_enabled and tkey != self._last_lyrics_key:
                self._last_lyrics_key = tkey
                self._spawn_lyrics_lookup(tkey, title, artist, dur_sec)

            s_count = max(1, len(sessions))
            s_idx = (self._session_offset % s_count) if sessions else 0
            return MediaSnapshot(
                has_media=True,
                is_playing=is_playing,
                source_app=src,
                title=title,
                artist=artist,
                album=album,
                duration_sec=dur_sec,
                position_sec=pos_sec,
                position_anchor_ts=now,
                playback_rate=rate,
                session_index=s_idx,
                session_count=s_count,
                track_key=tkey,
                artwork=self._cached_art,
                ambient_color=self._cached_ambient,
            )
        except Exception:
            return MediaSnapshot(has_media=False)
