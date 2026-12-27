"""SignalRGB 生态设备桥接适配器（键盘 / 鼠标 / 第三方 ARGB 设备）。

统一中心把目标灯效写入 signalrgb_devices.json，由 SignalRGB 侧（或用户插件）
读取并应用到对应 HID/USB 设备；不直接抢占 HID 端点，避免与 G HUB / 原厂驱动冲突。
"""
from __future__ import annotations

from typing import Any, Dict

from .base import DeviceAdapter


class SignalRGBBridgeAdapter(DeviceAdapter):
    name = "signalrgb_bridge"
    capabilities = ("rgb",)

    def connect(self) -> bool:
        self._mode = "bridge"
        self.connected = True
        return True

    def probe(self) -> Dict[str, Any]:
        return {
            "online": self.connected,
            "adapter": self.name,
            "mode": self.mode,
            "hardware_id": self.descriptor.hardware_id,
            "led_count": int(self.options.get("led_count", 0) or 0),
            "consumer": "SignalRGB / 原厂灯控 (配色对齐)",
        }

    def apply_rgb(self, target: Dict[str, Any]) -> Dict[str, Any]:
        current = self.read_bridge_json("signalrgb_devices.json", {})
        current[self.descriptor.id] = {
            "name": self.descriptor.name,
            "hardware_id": self.descriptor.hardware_id,
            **target,
        }
        self.write_bridge_json("signalrgb_devices.json", current)
        self.write_bridge_text("sync_color.txt", target.get("color", "#FFFFFF"))
        return dict(target)

    def readback(self, category, target: Dict[str, Any]) -> Dict[str, Any]:
        saved = self.read_bridge_json("signalrgb_devices.json", {})
        return {**target, "bridge_ack": self.descriptor.id in saved}


ADAPTER_CLASS = SignalRGBBridgeAdapter
