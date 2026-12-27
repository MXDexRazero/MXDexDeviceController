"""适配器注册表与自动发现。

新增设备类型：在 adapters/ 下新建 .py 文件，定义继承 DeviceAdapter 的类并
设置模块级 ADAPTER_CLASS = YourAdapter，即自动被发现，无需修改本文件。
"""
from __future__ import annotations

import importlib
import pkgutil
from typing import Dict, Type

from .base import DeviceAdapter
from ..models import DeviceDescriptor

_REGISTRY: Dict[str, Type[DeviceAdapter]] = {}


def discover() -> Dict[str, Type[DeviceAdapter]]:
    """扫描当前包下所有模块，收集 ADAPTER_CLASS。"""
    _REGISTRY.clear()
    for _, module_name, _ in pkgutil.iter_modules(__path__):
        if module_name.startswith("_"):
            continue
        mod = importlib.import_module(f"{__name__}.{module_name}")
        cls = getattr(mod, "ADAPTER_CLASS", None)
        if isinstance(cls, type) and issubclass(cls, DeviceAdapter) and cls is not DeviceAdapter:
            _REGISTRY[cls.name] = cls
    return _REGISTRY


def register(cls: Type[DeviceAdapter]) -> None:
    """编程式注册自定义适配器（便于外部扩展）。"""
    if not (isinstance(cls, type) and issubclass(cls, DeviceAdapter)):
        raise TypeError("适配器必须继承 DeviceAdapter")
    _REGISTRY[cls.name] = cls


def create(descriptor: DeviceDescriptor, options=None) -> DeviceAdapter:
    if not _REGISTRY:
        discover()
    cls = _REGISTRY.get(descriptor.adapter)
    if cls is None:
        raise KeyError(
            f"未找到适配器 '{descriptor.adapter}'，已注册: {', '.join(sorted(_REGISTRY))}"
        )
    return cls(descriptor, options)


def available() -> Dict[str, Type[DeviceAdapter]]:
    if not _REGISTRY:
        discover()
    return dict(_REGISTRY)


__all__ = ["DeviceAdapter", "discover", "register", "create", "available"]
