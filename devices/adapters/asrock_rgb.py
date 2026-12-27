"""华擎主板 Polychrome / ARGB 头灯控适配器（统一层桥接模式）。

依据参考排查结论：iGame Center 无法驱动华擎 Polychrome（SMBus 私有协议），
本适配器输出统一灯效描述供 SignalRGB 管理端消费，并与显卡桥接文件保持同色同步。
实际 SMBus 寄存器写入需要 WinRing0/内核驱动，故默认以 bridge 模式安全运行，
不触碰主板 SMBus 总线，避免与 Polychrome / SignalRGB 抢占。
"""
from __future__ import annotations

from typing import Any, Dict

from .base import DeviceAdapter


class AsrockPolychromeAdapter(DeviceAdapter):
    name = "asrock_polychrome"
    capabilities = ("rgb",)

    def __init__(self, descriptor, options=None):
        super().__init__(descriptor, options)
        self.header = self.options.get("header", "ADDR_LED1")
        self.led_count = int(self.options.get("led_count", 12))

    def connect(self) -> bool:
        self._mode = "bridge"
        self.connected = True
        return True

    def probe(self) -> Dict[str, Any]:
        return {
            "online": self.connected,
            "adapter": self.name,
            "mode": self.mode,
            "header": self.header,
            "led_count": self.led_count,
            "consumer": "SignalRGB / ASRock Polychrome SYNC",
        }

    def apply_rgb(self, target: Dict[str, Any]) -> Dict[str, Any]:
        payload = {
            "device": self.descriptor.id,
            "header": self.header,
            "leds": target.get("led_count", self.led_count),
            **target,
        }
        self.write_bridge_json("asrock_rgb.json", payload)
        self.write_bridge_text("sync_color.txt", target.get("color", "#FFFFFF"))
        return dict(target)

    def readback(self, category, target: Dict[str, Any]) -> Dict[str, Any]:
        saved = self.read_bridge_json("asrock_rgb.json", {})
        return {**target, "bridge_ack": saved.get("device") == self.descriptor.id}


ADAPTER_CLASS = AsrockPolychromeAdapter
