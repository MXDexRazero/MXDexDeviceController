"""设备适配器抽象基类与桥接工具。

新增设备类型只需继承 DeviceAdapter 并在模块级暴露 ADAPTER_CLASS，
框架会自动发现注册（见 adapters/__init__.py）。
"""
from __future__ import annotations

import json
import os
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, Optional

from ..models import DeviceDescriptor

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BRIDGE_DIR = PROJECT_ROOT / "runtime"


class DeviceAdapter(ABC):
    """统一设备适配器接口。"""

    name = "base"
    capabilities: tuple = ()

    def __init__(self, descriptor: DeviceDescriptor, options: Optional[Dict[str, Any]] = None):
        self.descriptor = descriptor
        self.options = dict(options or descriptor.options)
        self.bridge_dir = Path(self.options.get("bridge_dir", DEFAULT_BRIDGE_DIR))
        self.connected = False
        self._mode = "bridge"

    # ---- 生命周期 ----
    def connect(self) -> bool:
        self.connected = True
        return True

    def disconnect(self) -> None:
        self.connected = False

    @property
    def mode(self) -> str:
        return self._mode

    # ---- 状态与遥测 ----
    def probe(self) -> Dict[str, Any]:
        """只读探测：返回设备在线信息与遥测数据。"""
        return {"online": True, "adapter": self.name, "mode": self.mode}

    def readback(self, category, target: Dict[str, Any]) -> Dict[str, Any]:
        """回读硬件当前状态；默认回显目标值（由子类按硬件能力覆盖）。"""
        return dict(target)

    def takeover_state(self, target: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """检查真实硬件当前灯效是否被其他程序改写；不支持监测时返回 None。"""
        return None

    # ---- 指令下发（按能力实现） ----
    def apply_rgb(self, target: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError(f"{self.name} 不支持 RGB 灯光控制")

    def apply_fan(self, target: Dict[str, Any], telemetry: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        raise NotImplementedError(f"{self.name} 不支持风扇控制")

    def apply_lcd(self, target: Dict[str, Any], telemetry: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        raise NotImplementedError(f"{self.name} 不支持水冷显示屏控制")

    # ---- 桥接文件工具 ----
    def write_bridge_text(self, filename: str, content: str) -> None:
        self.bridge_dir.mkdir(parents=True, exist_ok=True)
        (self.bridge_dir / filename).write_text(content, encoding="utf-8")

    def write_bridge_json(self, filename: str, data: Any) -> None:
        self.bridge_dir.mkdir(parents=True, exist_ok=True)
        (self.bridge_dir / filename).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def write_bridge_bytes(self, filename: str, data: bytes) -> None:
        self.bridge_dir.mkdir(parents=True, exist_ok=True)
        (self.bridge_dir / filename).write_bytes(data)

    def read_bridge_json(self, filename: str, default: Any = None) -> Any:
        path = self.bridge_dir / filename
        if not path.exists():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    @staticmethod
    def is_windows() -> bool:
        return os.name == "nt"
