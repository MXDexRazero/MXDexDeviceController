"""设备支持列表：从独立文件加载受支持设备型号的元数据。

文件 `config/device_support.json` 结构稳定、字段扁平，便于整体导入数据库；
设备清单 `config/devices.json` 中的每一项可通过 `support_id` 引用本表，
控制台与面板据此补全设备信息并调用对应设备。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SUPPORT_FILE = PROJECT_ROOT / "config" / "device_support.json"


def resolve_support_path(path: Optional[str | Path] = None) -> Path:
    if path:
        return Path(path)
    return DEFAULT_SUPPORT_FILE


def load_support_document(path: Optional[str | Path] = None) -> Dict[str, Any]:
    """读取设备支持列表完整文档（供导入数据库 / --json 输出）。"""
    file_path = resolve_support_path(path)
    data = json.loads(file_path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"设备支持列表格式错误（应为 JSON 对象）: {file_path}")
    devices = data.get("devices")
    if not isinstance(devices, list):
        data["devices"] = []
    data.setdefault("schema_version", 1)
    return data


def load_support_list(path: Optional[str | Path] = None) -> List[Dict[str, Any]]:
    """读取设备支持列表条目；文件不存在或损坏时返回空列表（不抛异常）。"""
    try:
        doc = load_support_document(path)
    except (OSError, ValueError):
        return []
    return [dict(item) for item in doc.get("devices", []) if isinstance(item, dict)]


def index_support_list(items: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    result: Dict[str, Dict[str, Any]] = {}
    for item in items:
        support_id = str(item.get("support_id") or "").strip()
        if support_id:
            result[support_id] = item
    return result


def get_supported_device(support_id: str, path: Optional[str | Path] = None) -> Optional[Dict[str, Any]]:
    for item in load_support_list(path):
        if str(item.get("support_id") or "").strip() == support_id:
            return item
    return None
