"""音乐律动音频采集与节拍分析（Windows WASAPI 回环，纯标准库 ctypes）。

- 枚举音频输出设备与正在播放的音频程序（IAudioSessionManager2）；
- 采集输出设备回环（IAudioClient LOOPBACK），或按程序 PID 独占采集
  （ActivateAudioInterfaceAsync + VAD\\Process_Loopback，Win10 20348+，
  不支持时自动退回该程序所在输出设备的回环混音）；
- FFT 分频段能量 + 自适应归一化 + 自动频段检测 + 节拍包络，
  结果通过全局 MusicReactor 提供给 rgb_animation.render_colors(MUSIC)。
"""
from __future__ import annotations

import array
import ctypes
import math
import os
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import constants as C

IS_WIN = sys.platform == "win32"
SAMPLE_RATE_DEFAULT = 48000
FFT_SIZE = 1024

# ---------------------------------------------------------------------------
# 频段与音频分析（纯 Python，无第三方依赖，可在任意平台测试）
# ---------------------------------------------------------------------------

BAND_RANGES: Dict[str, Tuple[float, float]] = {
    "bass": (20.0, 250.0),
    "low_mid": (250.0, 500.0),
    "mid": (500.0, 2000.0),
    "high_mid": (2000.0, 4000.0),
    "high": (4000.0, 8000.0),
}
BAND_KEYS: Tuple[str, ...] = tuple(BAND_RANGES.keys())


def normalize_music_settings(raw: Any) -> Dict[str, Any]:
    """规范化音乐律动设置（非严格模式：非法值回退默认值）。"""
    defaults = C.RGB_MUSIC_DEFAULTS
    result = dict(defaults)
    if not isinstance(raw, dict):
        return result
    source_type = str(raw.get("source_type", defaults["source_type"]) or "").strip().lower()
    if source_type not in C.MUSIC_SOURCE_TYPE_LABELS:
        source_type = defaults["source_type"]
    source_id = str(raw.get("source_id", "") or "").strip()[:512]
    band = str(raw.get("band", defaults["band"]) or "").strip().lower()
    if band not in C.MUSIC_BAND_OPTIONS:
        band = defaults["band"]
    color_mode = str(raw.get("color_mode", defaults["color_mode"]) or "").strip().lower()
    if color_mode not in C.MUSIC_COLOR_MODE_LABELS:
        color_mode = defaults["color_mode"]

    def _int(key: str) -> int:
        value = raw.get(key, defaults[key])
        if isinstance(value, bool):
            return int(defaults[key])
        try:
            return int(value)
        except (TypeError, ValueError):
            return int(defaults[key])

    lo = max(C.RGB_BRIGHTNESS_MIN, min(C.RGB_BRIGHTNESS_MAX, _int("min_brightness")))
    hi = max(C.RGB_BRIGHTNESS_MIN, min(C.RGB_BRIGHTNESS_MAX, _int("max_brightness")))
    if lo > hi:
        lo, hi = hi, lo
    result.update({
        "source_type": source_type,
        "source_id": source_id,
        "band": band,
        "color_mode": color_mode,
        "min_brightness": lo,
        "max_brightness": hi,
    })
    return result


class BandAnalyzer:
    """对单声道音频帧做 FFT 分频段能量分析与节拍包络提取。"""

    def __init__(self, sample_rate: float = SAMPLE_RATE_DEFAULT,
                 fft_size: int = FFT_SIZE):
        self.sample_rate = float(sample_rate or SAMPLE_RATE_DEFAULT)
        n = max(64, int(fft_size))
        if n & (n - 1):
            n = 1 << (n - 1).bit_length()
        self.fft_size = n
        self.frame_seconds = n / self.sample_rate
        bits = n.bit_length() - 1
        rev: List[int] = [0] * n
        for i in range(n):
            r = 0
            x = i
            for _ in range(bits):
                r = (r << 1) | (x & 1)
                x >>= 1
            rev[i] = r
        self._rev = rev
        self._window = [0.5 - 0.5 * math.cos(2.0 * math.pi * i / (n - 1)) for i in range(n)]
        self._cos = [math.cos(-2.0 * math.pi * k / n) for k in range(n // 2)]
        self._sin = [math.sin(-2.0 * math.pi * k / n) for k in range(n // 2)]
        self._bins: Dict[str, List[int]] = {}
        for band, (lo, hi) in BAND_RANGES.items():
            k_lo = int(math.ceil(lo * n / self.sample_rate))
            k_hi = int(math.floor(hi * n / self.sample_rate))
            k_lo = max(1, k_lo)
            k_hi = min(n // 2, k_hi)
            if k_hi < k_lo:
                nearest = max(1, min(n // 2, int(round(((lo + hi) * 0.5) * n / self.sample_rate))))
                k_lo = k_hi = nearest
            self._bins[band] = list(range(k_lo, k_hi + 1))
        self.reset()

    def reset(self) -> None:
        self._ceil = {b: -12.0 for b in BAND_KEYS}
        self._levels = {b: 0.0 for b in BAND_KEYS}
        self._auto_mean = {b: 0.0 for b in BAND_KEYS}
        self._auto_var = {b: 0.0 for b in BAND_KEYS}
        self._detected = "bass"
        self._auto_initialized = False
        self._pending = ""
        self._pending_frames = 0
        self._envelope = 0.0
        self._pulse = 0.0
        self._avg = 0.0
        self._cooldown = 0
        self._selected = "bass"
        self._band_value = 0.0
        self._level = 0.0

    def _fft_power(self, samples: Sequence[float]) -> Tuple[List[float], List[float]]:
        n = self.fft_size
        rev = self._rev
        win = self._window
        re = [0.0] * n
        im = [0.0] * n
        for i in range(n):
            re[rev[i]] = float(samples[i]) * win[i]
        length = 2
        cos_t = self._cos
        sin_t = self._sin
        while length <= n:
            half = length >> 1
            step = n // length
            for start in range(0, n, length):
                k = 0
                end = start + half
                for j in range(start, end):
                    l = j + half
                    c = cos_t[k]
                    s = sin_t[k]
                    rl = re[l]
                    il = im[l]
                    tr = rl * c - il * s
                    ti = rl * s + il * c
                    re[l] = re[j] - tr
                    im[l] = im[j] - ti
                    re[j] += tr
                    im[j] += ti
                    k += step
            length <<= 1
        return re, im

    def process(self, samples: Sequence[float], band: str = "auto") -> Dict[str, Any]:
        """分析一帧（长度不足 fft_size 时补零），返回各频段与节拍结果。"""
        n = self.fft_size
        if len(samples) >= n:
            frame = samples[-n:]
        else:
            frame = list(samples) + [0.0] * (n - len(samples))
        re, im = self._fft_power(frame)

        # 各频段能量（dBFS）与自适应归一化（低于 -65 dBFS 视为静音/频谱泄漏）
        ref = max(1.0, n / 4.0)
        gate_db = -65.0
        for key in BAND_KEYS:
            bins = self._bins[key]
            total = 0.0
            for k in bins:
                total += re[k] * re[k] + im[k] * im[k]
            amp = math.sqrt(total / max(1, len(bins)))
            db = 20.0 * math.log10(amp / ref + 1e-12)
            if db < gate_db:
                self._ceil[key] = max(-50.0, self._ceil[key] - 0.02)
                self._levels[key] = 0.0
                continue
            if db > self._ceil[key]:
                self._ceil[key] = min(6.0, db)
            else:
                self._ceil[key] = max(db, self._ceil[key] - 0.08)
            span = max(8.0, self._ceil[key] - gate_db)
            norm = (db - gate_db) / span
            self._levels[key] = max(0.0, min(1.0, norm))

        # 自动频段检测：选能量起伏（节奏感）最明显的频段，带迟滞避免频繁切换
        alpha = 0.04
        for key in BAND_KEYS:
            val = self._levels[key]
            mean = self._auto_mean[key] + alpha * (val - self._auto_mean[key])
            self._auto_mean[key] = mean
            diff = val - mean
            var = self._auto_var[key] + alpha * (diff * diff - self._auto_var[key])
            self._auto_var[key] = max(0.0, var)
        scores = {
            key: math.sqrt(self._auto_var[key]) + 0.25 * self._auto_mean[key]
            for key in BAND_KEYS
        }
        best = max(BAND_KEYS, key=lambda k: scores[k])
        if not self._auto_initialized:
            self._detected = best
            self._auto_initialized = True
        elif best != self._detected:
            if scores[best] > scores[self._detected] * 1.15 + 0.01:
                if self._pending == best:
                    self._pending_frames += 1
                    if self._pending_frames >= max(3, int(0.25 / self.frame_seconds)):
                        self._detected = best
                        self._pending = ""
                        self._pending_frames = 0
                else:
                    self._pending = best
                    self._pending_frames = 0
            else:
                self._pending = ""
                self._pending_frames = 0
        else:
            self._pending = ""
            self._pending_frames = 0

        selected = self._detected if band == "auto" or band not in BAND_RANGES else band
        self._selected = selected
        val = self._levels[selected]
        self._band_value = val

        # 包络与节拍脉冲（按分析帧时长计算，与处理速度无关）
        dt = self.frame_seconds
        if val >= self._envelope:
            self._envelope += (val - self._envelope) * (1.0 - math.exp(-dt / 0.025))
        else:
            self._envelope += (val - self._envelope) * (1.0 - math.exp(-dt / 0.16))
        self._avg += (val - self._avg) * (1.0 - math.exp(-dt / 0.35))
        if self._cooldown > 0:
            self._cooldown -= 1
        self._pulse *= math.exp(-dt / 0.13)
        if self._cooldown == 0 and val > self._avg + 0.10 and val > self._envelope * 0.6 + 0.05:
            self._pulse = 1.0
            self._cooldown = max(1, int(0.09 / dt))
        level = max(self._envelope, self._pulse)
        self._level = max(0.0, min(1.0, level))
        return {
            "bands": dict(self._levels),
            "band_value": self._band_value,
            "selected_band": self._selected,
            "detected_band": self._detected,
            "level": self._level,
        }


# ---------------------------------------------------------------------------
# Windows COM / WASAPI 底层（ctypes）
# ---------------------------------------------------------------------------
if IS_WIN:
    from ctypes import wintypes

    HRESULT = ctypes.c_long

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class PROPERTYKEY(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]

    class _Blob(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.ULONG), ("pBlobData", ctypes.c_void_p)]

    class _PropVariantUnion(ctypes.Union):
        _fields_ = [
            ("blob", _Blob),
            ("pwszVal", ctypes.c_wchar_p),
            ("ulVal", wintypes.ULONG),
            ("raw", ctypes.c_byte * 16),
        ]

    class PROPVARIANT(ctypes.Structure):
        _fields_ = [
            ("vt", wintypes.WORD),
            ("wReserved1", wintypes.WORD),
            ("wReserved2", wintypes.WORD),
            ("wReserved3", wintypes.WORD),
            ("u", _PropVariantUnion),
        ]

    class WAVEFORMATEX(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ("wFormatTag", wintypes.WORD),
            ("nChannels", wintypes.WORD),
            ("nSamplesPerSec", wintypes.DWORD),
            ("nAvgBytesPerSec", wintypes.DWORD),
            ("nBlockAlign", wintypes.WORD),
            ("wBitsPerSample", wintypes.WORD),
            ("cbSize", wintypes.WORD),
        ]

    def _make_guid(text: str) -> GUID:
        parts = text.strip("{}").split("-")
        data4 = bytes.fromhex(parts[3] + parts[4])
        return GUID(int(parts[0], 16), int(parts[1], 16), int(parts[2], 16),
                    (ctypes.c_ubyte * 8)(*data4))

    _CLSID_MMDeviceEnumerator = _make_guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
    _IID_IMMDeviceEnumerator = _make_guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
    _IID_IAudioClient = _make_guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2")
    _IID_IAudioCaptureClient = _make_guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317")
    _IID_IAudioSessionManager2 = _make_guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
    _IID_IAudioSessionControl2 = _make_guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
    _IID_IUnknown = _make_guid("00000000-0000-0000-C000-000000000046")
    _IID_IActivateAudioInterfaceCompletionHandler = _make_guid("41D949AB-9862-444A-80F6-C261334DA5EB")
    _IID_IAgileObject = _make_guid("94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90")
    _PKEY_Device_FriendlyName = PROPERTYKEY(
        _make_guid("A45C254E-DF1C-4EFD-8020-67D146A850E0"), 14)

    _ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    _mmdevapi = ctypes.WinDLL("mmdevapi", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    _ole32.CoInitializeEx.restype = HRESULT
    _ole32.CoUninitialize.argtypes = []
    _ole32.CoUninitialize.restype = None
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
    _ole32.CoCreateInstance.restype = HRESULT
    _ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    _ole32.CoTaskMemFree.restype = None
    _ole32.PropVariantClear.argtypes = [ctypes.c_void_p]
    _ole32.PropVariantClear.restype = HRESULT
    _mmdevapi.ActivateAudioInterfaceAsync.argtypes = [
        ctypes.c_wchar_p, ctypes.POINTER(GUID), ctypes.c_void_p,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    _mmdevapi.ActivateAudioInterfaceAsync.restype = HRESULT
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    _VT_CACHE: Dict[Tuple[Any, Tuple[Any, ...]], Any] = {}

    def _vfn(ptr: int, index: int, restype: Any, *argtypes: Any):
        vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
        size = ctypes.sizeof(ctypes.c_void_p)
        addr = ctypes.cast(vtable + index * size, ctypes.POINTER(ctypes.c_void_p))[0]
        key = (restype, argtypes)
        proto = _VT_CACHE.get(key)
        if proto is None:
            proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
            _VT_CACHE[key] = proto
        return proto(addr)

    def _release(ptr: Optional[int]) -> None:
        if ptr:
            try:
                _vfn(ptr, 2, wintypes.ULONG)(ptr)
            except Exception:  # noqa: BLE001
                pass

    def _guid_eq(a: Any, b: Any) -> bool:
        try:
            return ctypes.string_at(ctypes.addressof(a), ctypes.sizeof(GUID)) == \
                ctypes.string_at(ctypes.addressof(b), ctypes.sizeof(GUID))
        except Exception:  # noqa: BLE001
            return False

    class _ComApartment:
        def __init__(self) -> None:
            self._hr: Optional[int] = None

        def __enter__(self) -> "_ComApartment":
            hr = _ole32.CoInitializeEx(None, 0)
            self._hr = int(hr) & 0xFFFFFFFF
            return self

        def __exit__(self, *exc: Any) -> None:
            if self._hr in (0, 1):
                _ole32.CoUninitialize()

    def _create_enumerator() -> int:
        ptr = ctypes.c_void_p()
        hr = _ole32.CoCreateInstance(
            ctypes.byref(_CLSID_MMDeviceEnumerator), None, 23,
            ctypes.byref(_IID_IMMDeviceEnumerator), ctypes.byref(ptr))
        if hr != 0 or not ptr.value:
            raise RuntimeError(f"创建音频设备枚举器失败 (0x{int(hr) & 0xFFFFFFFF:08X})")
        return ptr.value

    def _device_id(device: int) -> str:
        out = ctypes.c_void_p()
        hr = _vfn(device, 5, HRESULT, ctypes.POINTER(ctypes.c_void_p))(device, ctypes.byref(out))
        if hr != 0 or not out.value:
            return ""
        try:
            return ctypes.wstring_at(out.value)
        finally:
            _ole32.CoTaskMemFree(out)

    def _device_name(device: int) -> str:
        store = ctypes.c_void_p()
        hr = _vfn(device, 4, HRESULT, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(
            device, 0, ctypes.byref(store))
        if hr != 0 or not store.value:
            return ""
        pv = None
        try:
            pv = PROPVARIANT()
            hr = _vfn(store, 5, HRESULT, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(
                store, ctypes.byref(_PKEY_Device_FriendlyName), ctypes.byref(pv))
            if hr == 0 and pv.vt == 31:
                value = pv.u.pwszVal
                return str(value) if value else ""
            return ""
        finally:
            if pv is not None:
                try:
                    _ole32.PropVariantClear(ctypes.byref(pv))
                except Exception:  # noqa: BLE001
                    pass
            _release(store.value)

    def _activate(device: int, iid: GUID) -> int:
        out = ctypes.c_void_p()
        hr = _vfn(device, 3, HRESULT, ctypes.POINTER(GUID), wintypes.DWORD,
                  ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
            device, ctypes.byref(iid), 23, None, ctypes.byref(out))
        if hr != 0 or not out.value:
            raise RuntimeError(f"激活音频接口失败 (0x{int(hr) & 0xFFFFFFFF:08X})")
        return out.value

    def _get_default_endpoint(enm: int) -> Optional[int]:
        out = ctypes.c_void_p()
        hr = _vfn(enm, 4, HRESULT, wintypes.DWORD, wintypes.DWORD,
                  ctypes.POINTER(ctypes.c_void_p))(enm, 0, 0, ctypes.byref(out))
        if hr != 0 or not out.value:
            return None
        return out.value

    def _get_device_by_id(enm: int, device_id: str) -> Optional[int]:
        out = ctypes.c_void_p()
        hr = _vfn(enm, 5, HRESULT, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p))(
            enm, device_id, ctypes.byref(out))
        if hr != 0 or not out.value:
            return None
        return out.value

    _proc_name_cache: Dict[int, str] = {}
    _proc_name_lock = threading.Lock()

    def _process_name(pid: int, refresh: bool = False) -> str:
        if not pid:
            return ""
        with _proc_name_lock:
            if not refresh and pid in _proc_name_cache:
                return _proc_name_cache[pid]
        name = f"PID {pid}"
        handle = _kernel32.OpenProcess(0x1000, False, int(pid))
        if handle:
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(1024)
                if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    path = buf.value
                    base = os.path.basename(path)
                    if base.lower().endswith(".exe"):
                        base = base[:-4]
                    if base:
                        name = base
            finally:
                _kernel32.CloseHandle(handle)
        with _proc_name_lock:
            _proc_name_cache[pid] = name
        return name

    def _enum_device_sessions(device: int, dev_id: str, dev_name: str,
                              programs: Dict[int, Dict[str, Any]]) -> None:
        mgr = _activate(device, _IID_IAudioSessionManager2)
        enum = ctypes.c_void_p()
        try:
            hr = _vfn(mgr, 5, HRESULT, ctypes.POINTER(ctypes.c_void_p))(
                mgr, ctypes.byref(enum))
            if hr != 0 or not enum.value:
                return
            count = ctypes.c_int(0)
            hr = _vfn(enum.value, 3, HRESULT, ctypes.POINTER(ctypes.c_int))(
                enum.value, ctypes.byref(count))
            if hr != 0 or count.value <= 0:
                return
            self_pid = os.getpid()
            for i in range(min(count.value, 256)):
                ctrl = ctypes.c_void_p()
                hr = _vfn(enum.value, 4, HRESULT, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
                    enum.value, i, ctypes.byref(ctrl))
                if hr != 0 or not ctrl.value:
                    continue
                try:
                    ctrl2 = ctypes.c_void_p()
                    hr = _vfn(ctrl.value, 0, HRESULT, ctypes.POINTER(GUID),
                              ctypes.POINTER(ctypes.c_void_p))(
                        ctrl.value, ctypes.byref(_IID_IAudioSessionControl2), ctypes.byref(ctrl2))
                    if hr != 0 or not ctrl2.value:
                        continue
                    try:
                        pid = wintypes.DWORD(0)
                        _vfn(ctrl2.value, 14, HRESULT, ctypes.POINTER(wintypes.DWORD))(
                            ctrl2.value, ctypes.byref(pid))
                        state = ctypes.c_int(0)
                        _vfn(ctrl2.value, 3, HRESULT, ctypes.POINTER(ctypes.c_int))(
                            ctrl2.value, ctypes.byref(state))
                        proc_id = int(pid.value)
                        if proc_id <= 0 or proc_id == self_pid or state.value == 2:
                            continue
                        pname = _process_name(proc_id)
                        if (not pname or pname.startswith("PID ")
                                or pname.lower() == "audiodg"):
                            continue
                        state_text = "active" if state.value == 1 else "inactive"
                        existing = programs.get(proc_id)
                        if existing is not None:
                            if state_text == "active" and existing.get("state") != "active":
                                existing["state"] = state_text
                                existing["playing"] = True
                                existing["device_id"] = dev_id
                                existing["device_name"] = dev_name
                            continue
                        programs[proc_id] = {
                            "id": str(proc_id),
                            "pid": proc_id,
                            "name": pname,
                            "state": state_text,
                            "playing": state_text == "active",
                            "device_id": dev_id,
                            "device_name": dev_name,
                        }
                    finally:
                        _release(ctrl2.value)
                finally:
                    _release(ctrl.value)
        finally:
            _release(enum.value)
            _release(mgr)

    def _enum_sources_impl() -> Dict[str, Any]:
        devices: List[Dict[str, Any]] = []
        programs: Dict[int, Dict[str, Any]] = {}
        enm = _create_enumerator()
        try:
            default_id = ""
            default_dev = _get_default_endpoint(enm)
            if default_dev:
                try:
                    default_id = _device_id(default_dev)
                finally:
                    _release(default_dev)
            coll = ctypes.c_void_p()
            hr = _vfn(enm, 3, HRESULT, wintypes.DWORD, wintypes.DWORD,
                      ctypes.POINTER(ctypes.c_void_p))(enm, 0, 1, ctypes.byref(coll))
            if hr == 0 and coll.value:
                try:
                    count = wintypes.UINT(0)
                    _vfn(coll.value, 3, HRESULT, ctypes.POINTER(wintypes.UINT))(
                        coll.value, ctypes.byref(count))
                    for i in range(min(int(count.value), 64)):
                        dev = ctypes.c_void_p()
                        hr = _vfn(coll.value, 4, HRESULT, wintypes.UINT,
                                  ctypes.POINTER(ctypes.c_void_p))(
                            coll.value, i, ctypes.byref(dev))
                        if hr != 0 or not dev.value:
                            continue
                        try:
                            dev_id = _device_id(dev.value)
                            name = _device_name(dev.value) or f"音频输出设备 {i + 1}"
                            devices.append({
                                "id": dev_id,
                                "name": name,
                                "is_default": bool(dev_id) and dev_id == default_id,
                            })
                            try:
                                _enum_device_sessions(dev.value, dev_id, name, programs)
                            except Exception:  # noqa: BLE001
                                pass
                        finally:
                            _release(dev.value)
                finally:
                    _release(coll.value)
        finally:
            _release(enm)
        proc_list = sorted(
            programs.values(),
            key=lambda p: (0 if p.get("playing") else 1, str(p.get("name", "")).lower(),
                           int(p.get("pid", 0))))
        return {"devices": devices, "programs": proc_list}

    class _CaptureSession:
        def __init__(self, client: int, capture: int, fmt: Dict[str, Any]):
            self.client = client
            self.capture = capture
            self.fmt = dict(fmt)
            self._started = False

        def start(self) -> None:
            hr = _vfn(self.client, 10, HRESULT)(self.client)
            if hr != 0:
                raise RuntimeError(f"启动音频回环采集失败 (0x{int(hr) & 0xFFFFFFFF:08X})")
            self._started = True

        def read_mono(self) -> Optional[List[float]]:
            chunks: List[List[float]] = []
            for _ in range(64):
                nxt = wintypes.UINT(0)
                hr = _vfn(self.capture, 5, HRESULT, ctypes.POINTER(wintypes.UINT))(
                    self.capture, ctypes.byref(nxt))
                if hr != 0 or nxt.value == 0:
                    break
                data = ctypes.c_void_p()
                frames = wintypes.UINT(0)
                flags = wintypes.DWORD(0)
                hr = _vfn(self.capture, 3, HRESULT, ctypes.POINTER(ctypes.c_void_p),
                          ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.DWORD),
                          ctypes.c_void_p, ctypes.c_void_p)(
                    self.capture, ctypes.byref(data), ctypes.byref(frames),
                    ctypes.byref(flags), None, None)
                if hr != 0:
                    break
                try:
                    if frames.value:
                        chunks.append(self._convert(
                            data.value, int(frames.value), bool(flags.value & 0x2)))
                finally:
                    _vfn(self.capture, 4, HRESULT, wintypes.UINT)(self.capture, frames.value)
            if not chunks:
                return None
            if len(chunks) == 1:
                return chunks[0]
            out: List[float] = []
            for chunk in chunks:
                out.extend(chunk)
            return out

        def _convert(self, addr: Optional[int], frames: int, silent: bool) -> List[float]:
            ch = int(self.fmt.get("channels", 2) or 2)
            bits = int(self.fmt.get("bits", 16) or 16)
            is_float = bool(self.fmt.get("is_float"))
            if silent or not addr:
                return [0.0] * frames
            raw = ctypes.string_at(addr, frames * int(self.fmt.get("block_align", ch * bits // 8)))
            if is_float and bits == 32:
                arr = array.array("f")
                arr.frombytes(raw)
                scale = 1.0 / ch
            elif bits == 16 and not is_float:
                arr = array.array("h")
                arr.frombytes(raw)
                scale = 1.0 / (32768.0 * ch)
            elif bits == 32 and not is_float:
                arr = array.array("i")
                arr.frombytes(raw)
                scale = 1.0 / (2147483648.0 * ch)
            elif bits == 24 and not is_float:
                vals: List[float] = []
                for i in range(0, len(raw) - 2, 3):
                    v = raw[i] | (raw[i + 1] << 8) | (raw[i + 2] << 16)
                    if v & 0x800000:
                        v -= 0x1000000
                    vals.append(v / 8388608.0)
                arr = vals  # type: ignore[assignment]
                scale = 1.0 / ch
            elif bits == 8:
                arr = array.array("B")
                arr.frombytes(raw)
                vals = [(v - 128) / 128.0 for v in arr]
                arr = vals  # type: ignore[assignment]
                scale = 1.0 / ch
            else:
                raise RuntimeError(f"不支持的音频采样格式: {bits} bit / float={is_float}")
            n = len(arr)
            if ch == 1:
                return [float(v) * scale for v in arr[:frames]]
            out = [0.0] * frames
            idx = 0
            step = ch
            for i in range(0, min(n, frames * ch), step):
                total = 0.0
                for j in range(step):
                    total += arr[i + j]
                out[idx] = float(total) * scale
                idx += 1
            return out

        def close(self) -> None:
            try:
                if self._started:
                    _vfn(self.client, 11, HRESULT)(self.client)
            except Exception:  # noqa: BLE001
                pass
            self._started = False
            _release(self.capture)
            _release(self.client)
            self.capture = 0
            self.client = 0

    def _parse_mix_format(fmt_ptr: int) -> Dict[str, Any]:
        wf = ctypes.cast(fmt_ptr, ctypes.POINTER(WAVEFORMATEX)).contents
        tag = int(wf.wFormatTag)
        is_float = tag == 3
        if tag == 0xFFFE and int(wf.cbSize) >= 22:
            sub_tag = int.from_bytes(ctypes.string_at(fmt_ptr + 24, 2), "little")
            is_float = sub_tag == 3
        return {
            "tag": tag,
            "channels": max(1, int(wf.nChannels)),
            "rate": max(8000, int(wf.nSamplesPerSec)),
            "bits": int(wf.wBitsPerSample),
            "is_float": is_float,
            "block_align": max(1, int(wf.nBlockAlign)),
        }

    def _open_device_session(device_id: str) -> Tuple[_CaptureSession, Dict[str, Any], str]:
        enm = _create_enumerator()
        device = 0
        client = 0
        fmt_ptr = ctypes.c_void_p()
        try:
            if device_id:
                device = _get_device_by_id(enm, device_id)
                if not device:
                    raise RuntimeError("找不到所选音频输出设备（可能已拔出或已切换）")
            else:
                device = _get_default_endpoint(enm)
                if not device:
                    raise RuntimeError("未找到可用的音频输出设备")
            name = _device_name(device) or "默认音频输出设备"
            client = _activate(device, _IID_IAudioClient)
            hr = _vfn(client, 8, HRESULT, ctypes.POINTER(ctypes.c_void_p))(
                client, ctypes.byref(fmt_ptr))
            if hr != 0 or not fmt_ptr.value:
                raise RuntimeError("读取音频混音格式失败")
            fmt = _parse_mix_format(fmt_ptr.value)
            hr = _vfn(client, 3, HRESULT, ctypes.c_int, wintypes.DWORD, ctypes.c_int64,
                      ctypes.c_int64, ctypes.c_void_p, ctypes.c_void_p)(
                client, 0, 0x00020000, 2_000_000, 0, fmt_ptr, None)
            if hr != 0:
                raise RuntimeError(f"初始化音频回环失败 (0x{int(hr) & 0xFFFFFFFF:08X})")
            capture = ctypes.c_void_p()
            hr = _vfn(client, 14, HRESULT, ctypes.POINTER(GUID),
                      ctypes.POINTER(ctypes.c_void_p))(
                client, ctypes.byref(_IID_IAudioCaptureClient), ctypes.byref(capture))
            if hr != 0 or not capture.value:
                raise RuntimeError(f"获取音频采集接口失败 (0x{int(hr) & 0xFFFFFFFF:08X})")
            session = _CaptureSession(client, capture.value, fmt)
            client = 0
            return session, fmt, name
        finally:
            if fmt_ptr.value:
                _ole32.CoTaskMemFree(fmt_ptr)
            if client:
                _release(client)
            if device:
                _release(device)
            _release(enm)

    class _ActivateCompletionHandler:
        """IActivateAudioInterfaceCompletionHandler 的 ctypes 实现。"""

        def __init__(self) -> None:
            self.event = threading.Event()
            self._refs = 1
            qi_proto = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.POINTER(GUID),
                                          ctypes.POINTER(ctypes.c_void_p))
            add_proto = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
            rel_proto = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
            done_proto = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.c_void_p)
            self._qi_fn = qi_proto(self._query_interface)
            self._add_fn = add_proto(self._add_ref)
            self._rel_fn = rel_proto(self._release_ref)
            self._done_fn = done_proto(self._activate_completed)
            self._vtable = (ctypes.c_void_p * 4)(
                ctypes.cast(self._qi_fn, ctypes.c_void_p),
                ctypes.cast(self._add_fn, ctypes.c_void_p),
                ctypes.cast(self._rel_fn, ctypes.c_void_p),
                ctypes.cast(self._done_fn, ctypes.c_void_p))
            self._obj = (ctypes.c_void_p * 2)(ctypes.cast(self._vtable, ctypes.c_void_p), 0)
            self.address = ctypes.addressof(self._obj)

        def _query_interface(self, this: int, riid: Any, ppv: Any) -> int:
            try:
                if not ppv:
                    return -2147467261  # E_POINTER
                if riid and (_guid_eq(riid.contents, _IID_IUnknown)
                             or _guid_eq(riid.contents, _IID_IAgileObject)
                             or _guid_eq(riid.contents, _IID_IActivateAudioInterfaceCompletionHandler)):
                    ppv[0] = self.address
                    self._refs += 1
                    return 0
                ppv[0] = None
                return -2147467262  # E_NOINTERFACE
            except Exception:  # noqa: BLE001
                return -2147467259  # E_FAIL

        def _add_ref(self, this: int) -> int:
            self._refs += 1
            return self._refs

        def _release_ref(self, this: int) -> int:
            self._refs = max(0, self._refs - 1)
            return self._refs

        def _activate_completed(self, this: int, operation: Any) -> int:
            try:
                self.event.set()
            except Exception:  # noqa: BLE001
                pass
            return 0

    def _activate_process_client(pid: int) -> Tuple[_CaptureSession, Dict[str, Any]]:
        handler = _ActivateCompletionHandler()
        params = (wintypes.DWORD * 3)(1, int(pid) & 0xFFFFFFFF, 0)
        pv = PROPVARIANT()
        pv.vt = 65  # VT_BLOB
        pv.u.blob.cbSize = ctypes.sizeof(params)
        pv.u.blob.pBlobData = ctypes.cast(params, ctypes.c_void_p)
        op = ctypes.c_void_p()
        hr = _mmdevapi.ActivateAudioInterfaceAsync(
            "VAD\\Process_Loopback", ctypes.byref(_IID_IAudioClient),
            ctypes.cast(ctypes.byref(pv), ctypes.c_void_p),
            handler.address, ctypes.byref(op))
        if hr != 0 or not op.value:
            raise RuntimeError(f"程序独占音频回环接口不可用 (0x{int(hr) & 0xFFFFFFFF:08X})")
        client = 0
        client_ptr = ctypes.c_void_p()
        try:
            if not handler.event.wait(5.0):
                raise RuntimeError("程序独占音频回环激活超时")
            activate_hr = ctypes.c_long(0)
            hr = _vfn(op.value, 3, HRESULT, ctypes.POINTER(ctypes.c_long),
                      ctypes.POINTER(ctypes.c_void_p))(
                op.value, ctypes.byref(activate_hr), ctypes.byref(client_ptr))
            if hr != 0 or activate_hr.value != 0 or not client_ptr.value:
                code = int(activate_hr.value) & 0xFFFFFFFF if hr == 0 else int(hr) & 0xFFFFFFFF
                raise RuntimeError(f"程序独占音频回环激活失败 (0x{code:08X})")
            client = client_ptr.value
            fmt = {
                "tag": 1, "channels": 2, "rate": 48000, "bits": 16,
                "is_float": False, "block_align": 4,
            }
            wf = WAVEFORMATEX()
            wf.wFormatTag = 1
            wf.nChannels = fmt["channels"]
            wf.nSamplesPerSec = fmt["rate"]
            wf.wBitsPerSample = fmt["bits"]
            wf.nBlockAlign = fmt["block_align"]
            wf.nAvgBytesPerSec = fmt["rate"] * fmt["block_align"]
            wf.cbSize = 0
            flags = 0x00020000 | 0x80000000 | 0x08000000
            hr = _vfn(client, 3, HRESULT, ctypes.c_int, wintypes.DWORD, ctypes.c_int64,
                      ctypes.c_int64, ctypes.c_void_p, ctypes.c_void_p)(
                client, 0, flags, 20_000_000, 0, ctypes.byref(wf), None)
            if hr != 0:
                raise RuntimeError(f"初始化程序音频回环失败 (0x{int(hr) & 0xFFFFFFFF:08X})")
            capture = ctypes.c_void_p()
            hr = _vfn(client, 14, HRESULT, ctypes.POINTER(GUID),
                      ctypes.POINTER(ctypes.c_void_p))(
                client, ctypes.byref(_IID_IAudioCaptureClient), ctypes.byref(capture))
            if hr != 0 or not capture.value:
                raise RuntimeError(f"获取程序音频采集接口失败 (0x{int(hr) & 0xFFFFFFFF:08X})")
            session = _CaptureSession(client, capture.value, fmt)
            client = 0
            return session, fmt
        finally:
            if client:
                _release(client)
            _release(op.value)

    def _find_program_device(pid: int) -> Tuple[str, str]:
        try:
            data = _enum_sources_impl()
        except Exception:  # noqa: BLE001
            return "", ""
        for item in data.get("programs", []):
            if int(item.get("pid", 0)) == int(pid):
                return str(item.get("device_id", "")), str(item.get("device_name", ""))
        return "", ""

else:  # pragma: no cover - 非 Windows 平台占位
    class _ComApartment:  # type: ignore[no-redef]
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None


# ---------------------------------------------------------------------------
# 音频源枚举（带短时缓存）
# ---------------------------------------------------------------------------
_cache_lock = threading.Lock()
_cache_time = 0.0
_cache_data: Dict[str, Any] = {"devices": [], "programs": []}
_CACHE_TTL = 3.0
_backend_error = ""


def list_audio_sources(force: bool = False) -> Dict[str, Any]:
    """返回 {'devices': [...], 'programs': [...]}；短时缓存避免频繁 COM 枚举。"""
    global _cache_time, _cache_data, _backend_error
    if not IS_WIN:
        return {"devices": [], "programs": []}
    now = time.monotonic()
    with _cache_lock:
        if not force and now - _cache_time < _CACHE_TTL:
            return {
                "devices": [dict(x) for x in _cache_data.get("devices", [])],
                "programs": [dict(x) for x in _cache_data.get("programs", [])],
            }
    try:
        with _ComApartment():
            data = _enum_sources_impl()
        with _cache_lock:
            _cache_time = time.monotonic()
            _cache_data = data
            _backend_error = ""
        return {
            "devices": [dict(x) for x in data.get("devices", [])],
            "programs": [dict(x) for x in data.get("programs", [])],
        }
    except Exception as exc:  # noqa: BLE001
        _backend_error = str(exc)
        with _cache_lock:
            return {
                "devices": [dict(x) for x in _cache_data.get("devices", [])],
                "programs": [dict(x) for x in _cache_data.get("programs", [])],
            }


def list_audio_devices(force: bool = False) -> List[Dict[str, Any]]:
    return list_audio_sources(force).get("devices", [])


def list_audio_programs(force: bool = False) -> List[Dict[str, Any]]:
    return list_audio_sources(force).get("programs", [])


def backend_error() -> str:
    return _backend_error


def is_available() -> bool:
    return IS_WIN


# ---------------------------------------------------------------------------
# 全局音乐律动反应器
# ---------------------------------------------------------------------------
class MusicReactor:
    """管理音频采集线程、当前节拍/频段状态与音乐律动配置。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._settings = dict(C.RGB_MUSIC_DEFAULTS)
        self._settings_loaded = False
        self._analyzer: Optional[BandAnalyzer] = None
        self._pending: List[float] = []
        self._sample_rate = float(SAMPLE_RATE_DEFAULT)
        self._state = "idle"
        self._error = ""
        self._level = 0.0
        self._band_value = 0.0
        self._bands = {b: 0.0 for b in BAND_KEYS}
        self._selected_band = "bass"
        self._detected_band = "bass"
        self._capture_mode = ""
        self._source_label = ""
        self._thread: Optional[threading.Thread] = None
        self._stop: Optional[threading.Event] = None
        self._last_audio = 0.0

    # ---- 配置 ----
    def _ensure_settings_locked(self) -> None:
        if self._settings_loaded:
            return
        try:
            from . import preferences
            raw = preferences.music_settings()
        except Exception:  # noqa: BLE001
            raw = dict(C.RGB_MUSIC_DEFAULTS)
        self._settings = normalize_music_settings(raw)
        self._settings_loaded = True

    def settings(self) -> Dict[str, Any]:
        with self._lock:
            self._ensure_settings_locked()
            return dict(self._settings)

    def apply_settings(self, settings: Any, start: bool = False) -> Dict[str, Any]:
        thread_to_stop: Optional[threading.Thread] = None
        stop_event: Optional[threading.Event] = None
        with self._lock:
            old = dict(self._settings)
            new = normalize_music_settings(settings)
            self._settings = new
            self._settings_loaded = True
            source_changed = (
                old.get("source_type"), old.get("source_id")
            ) != (new.get("source_type"), new.get("source_id"))
            was_running = self._thread is not None and self._thread.is_alive()
            if source_changed and was_running:
                thread_to_stop = self._thread
                stop_event = self._stop
                self._thread = None
                self._stop = None
                self._state = "starting"
                self._error = ""
                self._reset_analysis_locked()
            should_start = start or was_running
        if thread_to_stop is not None and stop_event is not None:
            stop_event.set()
            if thread_to_stop is not threading.current_thread():
                thread_to_stop.join(timeout=1.5)
        if should_start and (start or was_running):
            self.ensure_started()
        return self.settings()

    def _reset_analysis_locked(self) -> None:
        self._pending = []
        if self._analyzer is not None:
            self._analyzer.reset()
        self._level = 0.0
        self._band_value = 0.0
        self._bands = {b: 0.0 for b in BAND_KEYS}

    # ---- 生命周期 ----
    def ensure_started(self) -> None:
        if not IS_WIN:
            with self._lock:
                self._state = "unavailable"
                self._error = "当前系统不支持 Windows 音频采集"
            return
        with self._lock:
            self._ensure_settings_locked()
            if self._thread is not None and self._thread.is_alive():
                return
            stop = threading.Event()
            self._stop = stop
            self._state = "starting"
            self._error = ""
            thread = threading.Thread(
                target=self._worker_loop, args=(stop,),
                name="rgb-music-audio", daemon=True)
            self._thread = thread
            thread.start()

    def stop(self) -> None:
        with self._lock:
            thread, stop = self._thread, self._stop
            self._thread = None
            self._stop = None
        if stop is not None:
            stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        with self._lock:
            if self._thread is None:
                self._state = "idle"
                self._error = ""
            self._reset_analysis_locked()

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def _capture_settings(self) -> Dict[str, Any]:
        with self._lock:
            self._ensure_settings_locked()
            return dict(self._settings)

    # ---- 音频分析与状态 ----
    def _set_error(self, message: str) -> None:
        with self._lock:
            self._state = "error"
            self._error = message
            self._reset_analysis_locked()

    def _feed_block(self, mono: Sequence[float], sample_rate: Optional[float] = None) -> None:
        if not mono:
            return
        with self._lock:
            rate = float(sample_rate or self._sample_rate or SAMPLE_RATE_DEFAULT)
            if self._analyzer is None or abs(rate - self._sample_rate) > 1.0:
                self._sample_rate = rate
                self._analyzer = BandAnalyzer(rate, FFT_SIZE)
                self._pending = []
            self._pending.extend(float(x) for x in mono)
            band = self._settings.get("band", "auto")
            while len(self._pending) >= FFT_SIZE:
                chunk = self._pending[:FFT_SIZE]
                del self._pending[:FFT_SIZE]
                result = self._analyzer.process(chunk, band)
                self._apply_result_locked(result)
                self._last_audio = time.monotonic()

    def _apply_result_locked(self, result: Dict[str, Any]) -> None:
        self._level = float(result.get("level", 0.0))
        self._band_value = float(result.get("band_value", 0.0))
        self._bands = {k: float(v) for k, v in (result.get("bands") or {}).items()}
        self._selected_band = str(result.get("selected_band", "bass"))
        self._detected_band = str(result.get("detected_band", "bass"))

    def feed_samples(self, samples: Sequence[float], sample_rate: float = SAMPLE_RATE_DEFAULT) -> Dict[str, Any]:
        """供测试/外部喂入单声道浮点样本（-1..1）。"""
        self._feed_block(samples, sample_rate)
        return self.snapshot()

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            self._ensure_settings_locked()
            return {
                "level": float(self._level),
                "settings": dict(self._settings),
                "state": self._state,
                "detected_band": self._detected_band,
                "selected_band": self._selected_band,
                "bands": dict(self._bands),
            }

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "state": self._state,
                "running": self._state == "running",
                "error": self._error,
                "level": round(float(self._level), 3),
                "band_value": round(float(self._band_value), 3),
                "bands": {k: round(float(v), 3) for k, v in self._bands.items()},
                "selected_band": self._selected_band,
                "detected_band": self._detected_band,
                "capture_mode": self._capture_mode,
                "source_label": self._source_label,
                "available": IS_WIN,
            }

    # ---- 采集线程 ----
    def _open_capture(self, settings: Dict[str, Any]) -> Tuple[_CaptureSession, str, str]:
        source_type = str(settings.get("source_type", "device"))
        source_id = str(settings.get("source_id", "") or "").strip()
        if source_type == "program":
            try:
                pid = int(source_id)
            except (TypeError, ValueError):
                raise RuntimeError("请选择要采集的音频程序") from None
            if pid <= 0:
                raise RuntimeError("请选择要采集的音频程序")
            proc_name = _process_name(pid, refresh=True) or f"PID {pid}"
            try:
                session, _fmt = _activate_process_client(pid)
                return session, "process", proc_name
            except Exception as exc:  # noqa: BLE001
                dev_id, dev_name = _find_program_device(pid)
                if not dev_id:
                    raise RuntimeError(f"无法采集程序 {proc_name} 的音频：{exc}") from exc
                try:
                    session, _fmt, name = _open_device_session(dev_id)
                except Exception as exc2:  # noqa: BLE001
                    raise RuntimeError(
                        f"无法采集程序 {proc_name} 的音频：{exc}；设备混音也失败：{exc2}") from exc2
                return session, "program-mix", f"{proc_name}（{name or dev_name or '输出设备'} 混音）"
        if not IS_WIN:
            raise RuntimeError("当前系统不支持 Windows 音频采集")
        session, _fmt, name = _open_device_session(source_id)
        return session, "device", name

    def _worker_loop(self, stop: threading.Event) -> None:
        if not IS_WIN:
            self._set_error("当前系统不支持 Windows 音频采集")
            return
        try:
            with _ComApartment():
                while not stop.is_set():
                    settings = self._capture_settings()
                    try:
                        session, mode, label = self._open_capture(settings)
                    except Exception as exc:  # noqa: BLE001
                        self._set_error(str(exc))
                        if stop.wait(2.0):
                            break
                        continue
                    with self._lock:
                        self._state = "running"
                        self._error = ""
                        self._capture_mode = mode
                        self._source_label = label
                        self._sample_rate = float(session.fmt.get("rate", SAMPLE_RATE_DEFAULT))
                        self._analyzer = BandAnalyzer(self._sample_rate, FFT_SIZE)
                        self._pending = []
                        self._level = 0.0
                        self._band_value = 0.0
                        self._bands = {b: 0.0 for b in BAND_KEYS}
                        self._last_audio = time.monotonic()
                    try:
                        session.start()
                        idle_at = time.monotonic()
                        while not stop.is_set():
                            mono = session.read_mono()
                            now = time.monotonic()
                            if mono:
                                self._feed_block(mono, self._sample_rate)
                                idle_at = now
                            elif now - idle_at >= 0.05:
                                count = max(FFT_SIZE, int(self._sample_rate * (now - idle_at)))
                                self._feed_block([0.0] * count, self._sample_rate)
                                idle_at = now
                                if stop.wait(0.004):
                                    break
                            else:
                                if stop.wait(0.008):
                                    break
                    except Exception as exc:  # noqa: BLE001
                        self._set_error(str(exc))
                    finally:
                        try:
                            session.close()
                        except Exception:  # noqa: BLE001
                            pass
                    if stop.is_set():
                        break
                    if stop.wait(1.0):
                        break
        finally:
            with self._lock:
                if self._stop is stop:
                    self._thread = None
                    self._stop = None
                    if not self._error:
                        self._state = "idle"
                    self._level = 0.0
                    self._band_value = 0.0
                    self._bands = {b: 0.0 for b in BAND_KEYS}


_reactor = MusicReactor()


def get_reactor() -> MusicReactor:
    return _reactor
