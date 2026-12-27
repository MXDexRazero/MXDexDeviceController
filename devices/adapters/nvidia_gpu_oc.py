"""NVIDIA GPU 超频调校适配器（NVML 直控 + UAC 提权助手）。

对应面板「GPU 超频」页（类七彩虹 iGC 硬件调控）：
- 核心/显存频率偏移、功耗上限%、核心温度上限°C、安全时间（超时未确认自动回滚）
- 风扇：自动 / 手动固定转速 / 自定义温控曲线 + 风扇停转开关
- 非提权进程只读探测；写入经 UAC 启动的 ``gpu-oc-helper`` 助手执行
- ``options.simulate=true`` 时使用内存模拟后端（无 NVIDIA 硬件也可演示/测试）
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Dict, Optional

from .. import constants as C, gpu_oc
from ..models import compute_gpu_fan_speed
from .base import DeviceAdapter


class NvidiaGpuOcAdapter(DeviceAdapter):
    name = "nvidia_gpu_oc"
    capabilities = ("gpu_oc",)

    def __init__(self, descriptor, options=None):
        super().__init__(descriptor, options)
        self._simulate = (bool(self.options.get("simulate"))
                          or os.environ.get("MXDEX_GPU_OC_SIMULATE") == "1")
        self._controller: Optional[gpu_oc.GpuOcController] = None
        self._online = False
        self._probe_error = ""
        self._helper: Optional[gpu_oc.GpuHelperClient] = None
        self._helper_info: Optional[Dict[str, Any]] = None
        self._helper_ok = False
        self._helper_checked = 0.0
        self._last_state: Dict[str, Any] = {}
        self._applied_target: Optional[Dict[str, Any]] = None
        self._pending = False
        self._deadline = 0.0
        self._timer: Optional[threading.Timer] = None
        self._lock = threading.RLock()
        self._notice = ""
        self._notice_at = 0.0
        self._curve_stop = threading.Event()
        self._curve_thread: Optional[threading.Thread] = None
        self._curve_target: Optional[Dict[str, Any]] = None
        self._curve_last_speed: Optional[int] = None
        self._curve_errors = 0
        self._fan_interval = max(0.2, float(self.options.get(
            "fan_curve_interval", C.GPU_OC_FAN_CURVE_INTERVAL)))
        self.log_callback = None
        self._mode = "offline"

    # ---------------- 生命周期 ----------------
    def connect(self) -> bool:
        try:
            backend = (gpu_oc.SimulatedNvmlBackend() if self._simulate else
                       gpu_oc.NvmlBackend(int(self.options.get("device_index", 0) or 0)))
            self._controller = gpu_oc.GpuOcController(backend)
            self._last_state = self._controller.state()
            self._online = True
            self._probe_error = ""
            self._mode = "simulated" if self._simulate else "real"
        except Exception as exc:  # noqa: BLE001
            self._controller = None
            self._online = False
            self._probe_error = str(exc)
            self._mode = "offline"
        self.connected = self._online
        return True

    def disconnect(self) -> None:
        with self._lock:
            pending = self._pending
            self._cancel_timer_locked()
            self._pending = False
            self._deadline = 0.0
            self._curve_stop.set()
            self._curve_target = None
            thread = self._curve_thread
            self._curve_thread = None
        if pending:
            try:
                self._invoke("revert", allow_launch=False)
            except Exception:  # noqa: BLE001
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        with self._lock:
            self._applied_target = None
        if self._controller is not None:
            self._controller.close()
            self._controller = None
        self._online = False
        self.connected = False

    # ---------------- 通道与工具 ----------------
    def _emit(self, level: str, message: str) -> None:
        cb = self.log_callback
        if cb is not None:
            try:
                cb(level, message)
            except Exception:  # noqa: BLE001
                pass

    def _direct_writable(self) -> bool:
        return self._simulate or gpu_oc.is_elevated()

    def _refresh_helper(self, max_age: float = 1.0) -> bool:
        if self._direct_writable():
            self._helper_ok = True
            return True
        now = time.time()
        if self._helper_checked and now - self._helper_checked < max_age:
            return self._helper_ok
        self._helper_checked = now
        info = gpu_oc.helper_alive(0.35)
        if info:
            self._helper_info = info
            self._helper = gpu_oc.GpuHelperClient(info)
            self._helper_ok = True
            return True
        self._helper = None
        self._helper_info = None
        self._helper_ok = False
        return False

    def _ensure_writer(self, allow_launch: bool = True):
        if self._direct_writable():
            return "direct", None
        info = self._helper_info
        if info and gpu_oc.helper_ping(info, 0.4):
            self._helper = gpu_oc.GpuHelperClient(info)
            self._helper_ok = True
            return "helper", self._helper
        granted = gpu_oc.ensure_gpu_helper(allow_launch=allow_launch)
        self._helper_info = granted
        self._helper = gpu_oc.GpuHelperClient(granted)
        self._helper_ok = True
        self._helper_checked = time.time()
        return "helper", self._helper

    def _invoke(self, op: str, allow_launch: bool = True, **fields: Any) -> Dict[str, Any]:
        """执行写操作：提权直控或经提权助手转发。返回写入后的硬件状态。"""
        if self._controller is None:
            raise RuntimeError(f"未检测到可用的 NVIDIA GPU：{self._probe_error or 'NVML 不可用'}")
        transport, client = self._ensure_writer(allow_launch=allow_launch)
        if transport == "direct":
            try:
                if op == "apply":
                    return self._controller.apply(fields["target"])
                if op == "revert":
                    return self._controller.revert()
                if op == "fan_speed":
                    return self._controller.set_fan_speed(int(fields["speed"]))
                raise ValueError(f"未知操作: {op}")
            except gpu_oc.NvmlError as exc:
                raise gpu_oc.GpuOcController._translate(exc) from exc
        resp = client.rpc(op, **fields)
        return resp.get("state") or {}

    def _cancel_timer_locked(self) -> None:
        timer = self._timer
        self._timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:  # noqa: BLE001
                pass

    # ---------------- 状态探测 ----------------
    def probe(self) -> Dict[str, Any]:
        now = time.time()
        state: Dict[str, Any] = {}
        online = False
        error = self._probe_error
        if self._controller is not None:
            try:
                state = self._controller.state()
                self._last_state = state
                self._online = True
                online = True
                error = ""
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
                self._online = False
        if online and not self._direct_writable():
            self._refresh_helper(1.0)
        writable = bool(online and (self._direct_writable() or self._helper_ok))
        with self._lock:
            pending = self._pending
            applied = self._applied_target is not None
            remaining = round(max(0.0, self._deadline - now), 1) if pending else 0.0
            applied_target = dict(self._applied_target or {})
            notice, notice_at = self._notice, self._notice_at
        data: Dict[str, Any] = {
            "online": online,
            "adapter": self.name,
            "mode": self.mode if online else "offline",
            **state,
            "applied": applied,
            "pending": pending,
            "pending_remaining": remaining,
            "safety_seconds": int(applied_target.get("safety_seconds", 0)) if applied else 0,
            "applied_target": applied_target,
            "writable": writable,
            "needs_admin": bool(online and not writable),
            "simulated": self._simulate,
            "helper": bool(self._helper_ok and not self._direct_writable()),
            "error": error,
            "notice": notice,
            "notice_at": notice_at,
        }
        if state.get("temp_c") is not None:
            data["gpu_temp"] = state["temp_c"]
        if state.get("fan_speed") is not None:
            data["gpu_fan"] = state["fan_speed"]
        if state.get("gpu_usage") is not None:
            data["gpu_usage"] = data["gpu_percent"] = state["gpu_usage"]
        return data

    def readback(self, category, target: Dict[str, Any]) -> Dict[str, Any]:
        data = self.probe()
        data["handshake_ok"] = bool(data.get("online"))
        return data

    # ---------------- 超频应用 / 确认 / 回滚 ----------------
    def apply_gpu(self, target: Dict[str, Any], telemetry: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if self._controller is None:
            raise RuntimeError(f"未检测到可用的 NVIDIA GPU：{self._probe_error or 'NVML 不可用'}")
        with self._lock:
            had_pending = self._pending
            self._cancel_timer_locked()
            self._curve_stop.set()
            self._curve_target = None
            self._pending = False
            self._deadline = 0.0
        if had_pending or self._applied_target is not None:
            # 重新应用前先恢复默认，避免叠加旧的风扇/偏移设置
            try:
                self._invoke("revert", allow_launch=False)
            except Exception as exc:  # noqa: BLE001
                self._emit("WARN", f"重新应用前恢复默认失败: {exc}")
            with self._lock:
                self._applied_target = None
        state = self._invoke("apply", allow_launch=True, target=dict(target))
        if state:
            self._last_state = state
        safety = int(target.get("safety_seconds", 0) or 0)
        with self._lock:
            self._applied_target = dict(target)
            if safety > 0:
                self._pending = True
                self._deadline = time.time() + safety
                timer = threading.Timer(safety, self._on_safety_timeout)
                timer.daemon = True
                self._timer = timer
                timer.start()
            else:
                self._pending = False
                self._deadline = 0.0
            self._notice = ""
            self._notice_at = 0.0
        self._start_curve_if_needed(target)
        data = self.probe()
        data["handshake_ok"] = bool(data.get("online"))
        return data

    def confirm_gpu(self) -> Dict[str, Any]:
        with self._lock:
            if not self._pending:
                raise ValueError("当前没有等待确认的超频设置")
            self._cancel_timer_locked()
            self._pending = False
            self._deadline = 0.0
        self._emit("OK", "超频设置已确认保留")
        return self.probe()

    def revert_gpu(self) -> Dict[str, Any]:
        with self._lock:
            self._cancel_timer_locked()
            self._curve_stop.set()
            self._curve_target = None
            self._pending = False
            self._deadline = 0.0
            need_revert = (self._applied_target is not None or self._direct_writable()
                           or self._helper_ok)
        if self._controller is not None and need_revert:
            state = self._invoke("revert", allow_launch=True)
            if state:
                self._last_state = state
        with self._lock:
            self._applied_target = None
            self._notice = ""
            self._notice_at = 0.0
        data = self.probe()
        data["handshake_ok"] = bool(data.get("online"))
        return data

    def _on_safety_timeout(self) -> None:
        with self._lock:
            if not self._pending:
                return
            self._timer = None
            self._pending = False
            self._deadline = 0.0
            self._applied_target = None
            self._curve_stop.set()
            self._curve_target = None
        try:
            state = self._invoke("revert", allow_launch=False)
            if state:
                self._last_state = state
            level = "WARN"
            message = "安全时间已到，未确认超频设置，已自动恢复默认设置"
        except Exception as exc:  # noqa: BLE001
            level = "ERROR"
            message = f"安全时间已到，自动恢复默认设置失败: {exc}"
        with self._lock:
            self._notice = message
            self._notice_at = time.time()
        self._emit(level, message)

    # ---------------- 自定义风扇曲线软件调速 ----------------
    def _start_curve_if_needed(self, target: Dict[str, Any]) -> None:
        with self._lock:
            self._curve_stop.set()
            self._curve_target = None
            self._curve_thread = None
            if target.get("fan_mode") != "curve":
                return
            stop = threading.Event()
            self._curve_stop = stop
            self._curve_target = dict(target)
            self._curve_last_speed = None
            self._curve_errors = 0
            thread = threading.Thread(target=self._curve_loop, args=(stop,),
                                      name="gpu-fan-curve", daemon=True)
            self._curve_thread = thread
            thread.start()

    def _curve_loop(self, stop: threading.Event) -> None:
        while not stop.wait(self._fan_interval):
            with self._lock:
                target = dict(self._curve_target or {})
                if not target or self._applied_target is None:
                    return
            try:
                if self._controller is None:
                    return
                state = self._controller.state()
                self._last_state = state
                temp = state.get("temp_c")
                if temp is None:
                    continue
                speed = compute_gpu_fan_speed(target, float(temp))
                if speed is None:
                    return
                if self._curve_last_speed is not None and abs(int(speed) - self._curve_last_speed) < 1:
                    continue
                self._invoke("fan_speed", allow_launch=False, speed=int(speed))
                self._curve_last_speed = int(speed)
                self._curve_errors = 0
            except Exception as exc:  # noqa: BLE001
                self._curve_errors += 1
                if self._curve_errors in (1, 5):
                    self._emit("WARN", f"GPU 风扇曲线调速失败: {exc}")
                if self._curve_errors >= 5:
                    return


ADAPTER_CLASS = NvidiaGpuOcAdapter
