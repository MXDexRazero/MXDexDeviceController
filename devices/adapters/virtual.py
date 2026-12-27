"""虚拟设备仿真适配器：无硬件环境下完整演示与自动化测试。"""
from __future__ import annotations

import time
from typing import Any, Dict

from .. import constants as C
from ..models import compute_fan_duty, is_pump_name
from .base import DeviceAdapter


class VirtualAdapter(DeviceAdapter):
    name = "virtual"
    capabilities = ("rgb", "fan", "lcd")

    def __init__(self, descriptor, options=None):
        super().__init__(descriptor, options)
        self._state: Dict[str, Any] = {}
        self._start = time.time()

    def connect(self) -> bool:
        self._mode = "simulated"
        self.connected = True
        return True

    # ---- 仿真规格（可由面板/接口自定义并持久化） ----
    def spec_led_count(self) -> int:
        raw = self.options.get("led_count")
        if raw is None:
            raw = self._state.get("led_count", C.RGB_LED_COUNT_MIN)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = C.RGB_LED_COUNT_MIN
        return max(C.RGB_LED_COUNT_MIN, min(C.RGB_LED_COUNT_MAX, value))

    def spec_max_rpm(self) -> int:
        raw = self.options.get("max_rpm", C.VIRTUAL_DEFAULT_MAX_RPM)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = C.VIRTUAL_DEFAULT_MAX_RPM
        return max(C.VIRTUAL_FAN_RPM_MIN, min(C.VIRTUAL_FAN_RPM_MAX, value))

    def spec_resolution_key(self) -> str:
        key = self.options.get("resolution") or self._state.get("resolution")
        return key if key in C.LCD_RESOLUTIONS else C.VIRTUAL_DEFAULT_RESOLUTION

    def spec_resolution(self) -> str:
        w, h = C.LCD_RESOLUTIONS.get(self.spec_resolution_key(), (0, 0))
        return f"{w}x{h}"

    def specs(self) -> Dict[str, Any]:
        key = self.spec_resolution_key()
        return {
            "led_count": self.spec_led_count(),
            "max_rpm": self.spec_max_rpm(),
            "resolution": key,
            "resolution_px": self.spec_resolution(),
        }

    def probe(self) -> Dict[str, Any]:
        t = 38.0 + 6.0 * ((time.time() - self._start) % 20) / 20
        duty = max(0.0, min(100.0, float(self._state.get("duty", 40) or 0)))
        max_rpm = self.spec_max_rpm()
        return {
            "online": True,
            "adapter": self.name,
            "mode": "simulated",
            "cpu_temp": round(t, 1),
            "fan_rpm": int(duty / 100 * max_rpm),
            "max_rpm": max_rpm,
            "led_count": self.spec_led_count(),
            "resolution": self.spec_resolution(),
            "resolution_key": self.spec_resolution_key(),
            "uptime_s": int(time.time() - self._start),
        }

    def apply_rgb(self, target: Dict[str, Any]) -> Dict[str, Any]:
        self._state.update(target)
        try:
            led_count = int(target.get("led_count"))
        except (TypeError, ValueError):
            led_count = None
        if led_count is not None and C.RGB_LED_COUNT_MIN <= led_count <= C.RGB_LED_COUNT_MAX:
            self.options["led_count"] = led_count
        return dict(target)

    def apply_fan(self, target: Dict[str, Any], telemetry=None) -> Dict[str, Any]:
        self._state.update(target)
        temp = (telemetry or {}).get("cpu_temp", 42)
        pump_floor = C.FAN_PUMP_MIN_DUTY if is_pump_name(self.descriptor.name) else 0
        duty = compute_fan_duty(target, float(temp), min_floor=pump_floor)
        self._state["computed_duty"] = duty
        return {**target, "computed_duty": duty}

    def apply_lcd(self, target: Dict[str, Any], telemetry=None) -> Dict[str, Any]:
        self._state.update(target)
        return dict(target)

    def readback(self, category, target: Dict[str, Any]) -> Dict[str, Any]:
        return dict(self._state) if self._state else dict(target)


ADAPTER_CLASS = VirtualAdapter
