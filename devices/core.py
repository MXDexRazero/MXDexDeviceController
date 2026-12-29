"""核心设备管理器：注册、校验、下发、回读确认、状态监测与全局同步。"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import adapters, constants as C, hardware, preferences, support
from .models import (
    DeviceDescriptor,
    DeviceStatus,
    compute_fan_duty,
    default_target,
    is_pump_name,
    validate_fan,
    validate_gpu_oc,
    validate_lcd,
    validate_rgb,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "devices.json"
STATE_FILE = PROJECT_ROOT / "runtime" / "state.json"


class DeviceManager:
    def __init__(self, config_path: Optional[str | Path] = None, auto_resync: bool = True,
                 support_path: Optional[str | Path] = None):
        self.config_path = Path(config_path) if config_path else DEFAULT_CONFIG
        self.state_path = STATE_FILE.parent / f"state_{self.config_path.stem}.json"
        self.overrides_path = self.config_path.with_name(f"{self.config_path.stem}_overrides.json")
        if support_path is not None:
            self.support_path = Path(support_path)
        else:
            sibling = self.config_path.with_name("device_support.json")
            self.support_path = sibling if sibling.exists() else support.DEFAULT_SUPPORT_FILE
        self.auto_resync = auto_resync
        self.statuses: Dict[str, DeviceStatus] = {}
        self.adapter_map: Dict[str, adapters.DeviceAdapter] = {}
        self.telemetry: Dict[str, Any] = {"cpu_temp": 42.0, "fan_rpm": 1200}
        self._telemetry_real_keys: set[str] = set()
        self.logs: deque = deque(maxlen=300)
        self._rgb_applying: set[str] = set()
        self._rgb_apply_lock = threading.RLock()
        self._fan_lock = threading.RLock()
        # 设备管理：可控制开关 / 自定义名称（独立持久化文件）
        self._controllable: Dict[str, bool] = {}
        self._fan_group: Dict[str, bool] = {}
        self._custom_names: Dict[str, str] = {}
        self._specs: Dict[str, Dict[str, Any]] = {}
        self._default_names: Dict[str, str] = {}
        self._deleted_devices: set[str] = set()
        self._support_items: List[Dict[str, Any]] = []
        self._support_by_id: Dict[str, Dict[str, Any]] = {}
        self.load()
        self._update_rgb_color_telemetry()
        try:
            self.telemetry["fan_rpms"] = self._collect_fan_rpms()
        except Exception:  # noqa: BLE001
            pass

    # ---------------- 加载与注册 ----------------
    def _load_support(self) -> None:
        try:
            doc = support.load_support_document(self.support_path)
            self._support_items = list(doc.get("devices", []))
        except (OSError, ValueError) as exc:
            self._support_items = []
            self._log("WARN", "*", f"设备支持列表读取失败 ({self.support_path}): {exc}")
        self._support_by_id = support.index_support_list(self._support_items)

    def _merge_support_entry(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """通过 support_id 引用独立设备支持列表，补全缺省字段（清单字段优先）。"""
        support_id = str(item.get("support_id") or "").strip()
        if not support_id:
            return item
        entry = self._support_by_id.get(support_id)
        if not entry:
            self._log("WARN", item.get("id", "*"), f"设备支持列表中不存在 support_id={support_id}")
            return item
        merged = dict(entry)
        merged.update({k: v for k, v in item.items() if k != "options"})
        merged["options"] = {**(entry.get("options") or {}), **(item.get("options") or {})}
        merged.setdefault("id", support_id)
        if not item.get("name"):
            merged["name"] = entry.get("name", support_id)
        merged["support_id"] = support_id
        return merged

    def _expand_device_items(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """展开自动发现模板（如风扇控制器按 FanControl 配置拆成逐控制器设备）。"""
        expanded: List[Dict[str, Any]] = []
        for item in items:
            options = item.get("options") or {}
            if str(options.get("auto_discover", "")).lower() == "fancontrol":
                from .adapters.fan_controller import discover_fancontrol_devices
                try:
                    discovered = discover_fancontrol_devices(options)
                except Exception as exc:  # noqa: BLE001
                    self._log("WARN", item.get("id", "*"), f"FanControl 控制器自动发现失败: {exc}")
                    discovered = []
                if discovered:
                    expanded.extend(discovered)
                    continue
            expanded.append(item)
        return expanded

    def load(self) -> None:
        adapters.discover()
        self.statuses.clear()
        self.adapter_map.clear()
        self._default_names.clear()
        self._controllable.clear()
        self._fan_group.clear()
        self._custom_names.clear()
        self._specs.clear()
        self._deleted_devices.clear()
        self._load_support()
        data = json.loads(self.config_path.read_text(encoding="utf-8"))
        saved = self._load_state()
        overrides = self._load_overrides()
        raw_items = [self._merge_support_entry(item) for item in data.get("devices", [])]
        items = self._expand_device_items(raw_items)

        for item in items:
            desc = DeviceDescriptor.from_dict(item)
            if not desc.enabled or desc.id in self._deleted_devices:
                continue
            self._default_names[desc.id] = desc.name
            self._apply_overrides(desc, overrides.get(desc.id) or {})
            try:
                adapter = adapters.create(desc)
                adapter.connect()
            except Exception as exc:  # noqa: BLE001
                self._log("ERROR", desc.id, f"适配器初始化失败: {exc}")
                status = DeviceStatus(desc, online=False, mode="offline", last_error=str(exc))
                self.statuses[desc.id] = status
                continue
            self.adapter_map[desc.id] = adapter
            if hasattr(adapter, "log_callback"):
                adapter.log_callback = (
                    lambda level, msg, _id=desc.id: self._log(level, _id, msg)
                )
            try:
                probe = adapter.probe()
            except Exception as exc:  # noqa: BLE001
                probe = {"online": False, "error": str(exc)}
            status = DeviceStatus(
                desc,
                online=bool(probe.get("online", True)),
                mode=adapter.mode,
                last_error=str(probe.get("error", "")),
                telemetry=dict(probe),
                target=self._resolve_target(desc, saved.get(desc.id)),
            )
            self.statuses[desc.id] = status
            self._merge_telemetry(probe)
            self._log("INFO", desc.id, f"已加载 [{adapter.mode}] {desc.name} ({desc.connection})")

        lcd_online = self._lcd_presence()
        for dev_id, online in lcd_online.items():
            if dev_id in self.statuses and not online:
                self.statuses[dev_id].online = False

    # ---------------- 设备管理（独立持久化） ----------------
    def _apply_overrides(self, desc: DeviceDescriptor, override: Dict[str, Any]) -> None:
        self._controllable[desc.id] = bool(override.get("controllable", True))
        if "fan_group" in override:
            self._fan_group[desc.id] = bool(override["fan_group"])
        custom = str(override.get("custom_name") or "").strip()
        if custom:
            self._custom_names[desc.id] = custom
            desc.name = custom
        specs = override.get("specs")
        if isinstance(specs, dict) and desc.adapter == "virtual":
            clean: Dict[str, Any] = {}
            for key in C.VIRTUAL_SPEC_KEYS:
                if key not in specs:
                    continue
                value = specs[key]
                if key in ("led_count", "max_rpm"):
                    try:
                        value = int(value)
                    except (TypeError, ValueError):
                        continue
                elif value not in C.LCD_RESOLUTIONS:
                    continue
                desc.options[key] = value
                clean[key] = value
            if clean:
                self._specs[desc.id] = clean

    def _load_overrides(self) -> Dict[str, Dict[str, Any]]:
        if not self.overrides_path.exists():
            return {}
        try:
            data = json.loads(self.overrides_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        deleted = data.get("deleted_devices")
        if isinstance(deleted, list):
            self._deleted_devices = {str(x).strip() for x in deleted if str(x).strip()}
        devices = data.get("devices")
        if not isinstance(devices, dict):
            return {}
        return {str(k): v for k, v in devices.items() if isinstance(v, dict)}

    def _save_overrides(self) -> None:
        payload: Dict[str, Dict[str, Any]] = {}
        for dev_id in self.statuses:
            entry: Dict[str, Any] = {}
            if not self._controllable.get(dev_id, True):
                entry["controllable"] = False
            if dev_id in self._fan_group:
                desc = self.statuses[dev_id].descriptor
                if self._fan_group[dev_id] != self._default_fan_group(desc):
                    entry["fan_group"] = bool(self._fan_group[dev_id])
            custom = self._custom_names.get(dev_id)
            if custom:
                entry["custom_name"] = custom
            specs = self._specs.get(dev_id)
            if specs:
                entry["specs"] = dict(specs)
            if entry:
                payload[dev_id] = entry
        doc: Dict[str, Any] = {"schema_version": 1, "devices": payload}
        if self._deleted_devices:
            doc["deleted_devices"] = sorted(self._deleted_devices)
        self.overrides_path.parent.mkdir(parents=True, exist_ok=True)
        self.overrides_path.write_text(
            json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def is_controllable(self, device_id: str) -> bool:
        self.get(device_id)
        return self._controllable.get(device_id, True)

    @staticmethod
    def _default_fan_group(desc: DeviceDescriptor) -> bool:
        """水冷水泵默认不加入统一批量列表；仅检查控制器名是否包含「泵」或 Pump。"""
        return not is_pump_name(desc.name)

    @staticmethod
    def _is_pump_device(desc: DeviceDescriptor) -> bool:
        return is_pump_name(desc.name)

    def in_fan_group(self, device_id: str) -> bool:
        """该风扇控制器是否加入「全部风扇控制器」批量应用列表。"""
        st = self.get(device_id)
        return self._fan_group.get(device_id, self._default_fan_group(st.descriptor))

    def set_fan_group(self, device_id: str, included: bool) -> DeviceStatus:
        st = self.get(device_id)
        if st.descriptor.category != C.Category.FAN:
            raise ValueError(f"设备 {device_id} 不是风扇控制器（类别: {st.descriptor.category.value}）")
        value = bool(included)
        self._fan_group[device_id] = value
        self._save_overrides()
        self._log("INFO", device_id,
                  f"已{'加入' if value else '移出'}「全部风扇控制器」批量列表", category="system")
        return st

    def fan_group_ids(self) -> List[str]:
        """可参与「全部风扇控制器」统一应用的设备 ID 列表。"""
        return [st.descriptor.id for st in self.list_devices(C.Category.FAN)
                if self.is_controllable(st.descriptor.id) and self.in_fan_group(st.descriptor.id)]

    def set_controllable(self, device_id: str, controllable: bool) -> DeviceStatus:
        st = self.get(device_id)
        value = bool(controllable)
        self._controllable[device_id] = value
        self._save_overrides()
        state = "允许控制" if value else "禁止控制"
        self._log("INFO", device_id, f"设备控制权限已更新：{state}", category="system")
        return st

    def default_name(self, device_id: str) -> str:
        st = self.get(device_id)
        return self._default_names.get(device_id, st.descriptor.name)

    def custom_name(self, device_id: str) -> str:
        self.get(device_id)
        return self._custom_names.get(device_id, "")

    def rename_device(self, device_id: str, new_name: str) -> DeviceStatus:
        st = self.get(device_id)
        name = str(new_name or "").strip()
        if not name:
            raise ValueError("设备名不能为空")
        if len(name) > C.DEVICE_NAME_MAX_LEN:
            raise ValueError(f"设备名长度不能超过 {C.DEVICE_NAME_MAX_LEN} 字符")
        default = self._default_names.get(device_id, st.descriptor.name)
        st.descriptor.name = name
        if name == default:
            self._custom_names.pop(device_id, None)
        else:
            self._custom_names[device_id] = name
        self._save_overrides()
        self._log("INFO", device_id, f"设备名已修改为: {name}", category="system")
        return st

    def reset_device_name(self, device_id: str) -> DeviceStatus:
        st = self.get(device_id)
        default = self._default_names.get(device_id, st.descriptor.name)
        st.descriptor.name = default
        self._custom_names.pop(device_id, None)
        self._save_overrides()
        self._log("INFO", device_id, f"设备名已重置为: {default}", category="system")
        return st

    # ---------------- 删除离线设备 ----------------
    def deleted_devices(self) -> List[str]:
        return sorted(self._deleted_devices)

    def _remove_device_from_config(self, device_id: str) -> bool:
        """从 devices.json 清单中移除直接配置的设备条目。"""
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict):
            return False
        items = data.get("devices")
        if not isinstance(items, list):
            return False
        kept = [
            item for item in items
            if not (isinstance(item, dict) and str(item.get("id", "")) == device_id)
        ]
        if len(kept) == len(items):
            return False
        data["devices"] = kept
        tmp = self.config_path.with_name(self.config_path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.config_path)
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
            return False
        return True

    def _remove_from_state_file(self, device_id: str) -> None:
        if not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict) and device_id in data:
            data.pop(device_id, None)
            try:
                self.state_path.write_text(
                    json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except OSError:
                pass

    def delete_device(self, device_id: str) -> DeviceStatus:
        """删除已确认完全离线的设备；在线设备禁止删除。"""
        st = self.get(device_id)
        adapter = self.adapter_map.get(device_id)
        # 删除前立即重新探测，避免使用过期的离线状态误删在线设备
        if adapter is not None:
            try:
                probe = adapter.probe()
                st.telemetry = dict(probe)
                self._merge_telemetry(probe)
                online = bool(probe.get("online", True))
                if st.descriptor.category == C.Category.LCD and st.descriptor.options.get("detect"):
                    online = self._lcd_presence().get(device_id, online)
                st.online = online
            except Exception as exc:  # noqa: BLE001
                st.online = False
                st.note(str(exc))
        if st.online:
            raise RuntimeError(
                f"设备 {device_id}（{st.descriptor.name}）仍在线，只有确认完全离线的设备才能删除"
            )
        removed_from_config = self._remove_device_from_config(device_id)
        if removed_from_config:
            self._deleted_devices.discard(device_id)
        else:
            # 自动发现/运行时展开的设备不在 devices.json 中，用删除标记阻止下次加载
            self._deleted_devices.add(device_id)
        if adapter is not None:
            try:
                adapter.disconnect()
            except Exception:  # noqa: BLE001
                pass
        self.adapter_map.pop(device_id, None)
        self.statuses.pop(device_id, None)
        self._controllable.pop(device_id, None)
        self._fan_group.pop(device_id, None)
        self._custom_names.pop(device_id, None)
        self._specs.pop(device_id, None)
        self._default_names.pop(device_id, None)
        self._save_overrides()
        self._remove_from_state_file(device_id)
        self._log("INFO", device_id, f"已删除离线设备: {st.descriptor.name}", category="system")
        return st

    # ---------------- 虚拟仿真设备信息 ----------------
    def device_specs(self, device_id: str) -> Dict[str, Any]:
        """返回仿真设备可自定义的设备信息（灯珠数量 / 风扇最大转速 / 显示屏分辨率）。"""
        st = self.get(device_id)
        adapter = self.adapter_map.get(device_id)
        if st.descriptor.adapter != "virtual" or adapter is None:
            return {}
        if hasattr(adapter, "specs"):
            return dict(adapter.specs())
        opts = st.descriptor.options or {}
        res_key = opts.get("resolution") if opts.get("resolution") in C.LCD_RESOLUTIONS else C.VIRTUAL_DEFAULT_RESOLUTION
        w, h = C.LCD_RESOLUTIONS[res_key]
        return {
            "led_count": int(opts.get("led_count") or C.RGB_LED_COUNT_MIN),
            "max_rpm": int(opts.get("max_rpm") or C.VIRTUAL_DEFAULT_MAX_RPM),
            "resolution": res_key,
            "resolution_px": f"{w}x{h}",
        }

    def set_device_specs(self, device_id: str, **specs) -> DeviceStatus:
        """自定义虚拟仿真设备信息并持久化到 overrides（灯珠数量、风扇最大速度、显示屏分辨率）。"""
        st = self.get(device_id)
        desc = st.descriptor
        adapter = self.adapter_map.get(device_id)
        if desc.adapter != "virtual" or adapter is None:
            raise ValueError(f"设备 {device_id} 不是虚拟仿真设备，无法自定义设备信息")
        base = self.device_specs(device_id)
        merged = {**base, **{k: v for k, v in specs.items()
                             if k in C.VIRTUAL_SPEC_KEYS and v is not None}}
        try:
            led_count = int(merged.get("led_count", C.RGB_LED_COUNT_MIN))
        except (TypeError, ValueError):
            raise ValueError("灯珠数量必须为整数")
        if not C.RGB_LED_COUNT_MIN <= led_count <= C.RGB_LED_COUNT_MAX:
            raise ValueError(
                f"灯珠数量超出 {C.RGB_LED_COUNT_MIN}..{C.RGB_LED_COUNT_MAX}: {led_count}")
        try:
            max_rpm = int(merged.get("max_rpm", C.VIRTUAL_DEFAULT_MAX_RPM))
        except (TypeError, ValueError):
            raise ValueError("风扇最大转速必须为整数")
        if not C.VIRTUAL_FAN_RPM_MIN <= max_rpm <= C.VIRTUAL_FAN_RPM_MAX:
            raise ValueError(
                f"风扇最大转速超出 {C.VIRTUAL_FAN_RPM_MIN}..{C.VIRTUAL_FAN_RPM_MAX} RPM: {max_rpm}")
        resolution = merged.get("resolution") or C.VIRTUAL_DEFAULT_RESOLUTION
        if resolution not in C.LCD_RESOLUTIONS:
            raise ValueError(
                f"未知分辨率档位: {resolution}（可用: {', '.join(C.LCD_RESOLUTIONS)}）")
        clean = {"led_count": led_count, "max_rpm": max_rpm, "resolution": resolution}
        desc.options.update(clean)
        adapter.options.update(clean)
        self._specs[device_id] = dict(clean)
        self._save_overrides()
        # RGB 设备同步当前灯效灯珠数，保证演示预览与设备信息一致
        if desc.category == C.Category.RGB and st.target.get("led_count") != led_count:
            self.set_rgb(device_id, **{**st.target, "led_count": led_count})
        try:
            probe = adapter.probe()
            st.telemetry = dict(probe)
            st.online = bool(probe.get("online", True))
        except Exception as exc:  # noqa: BLE001
            self._log("WARN", device_id, f"仿真设备信息刷新失败: {exc}")
        w, h = C.LCD_RESOLUTIONS.get(resolution, (0, 0))
        self._log("INFO", device_id,
                  f"仿真设备信息已更新：灯珠 {led_count} 颗 / 风扇最大 {max_rpm} RPM / 显示屏 {w}×{h}",
                  category="system")
        return st

    def device_detail(self, status: DeviceStatus) -> Dict[str, Any]:
        """返回在线详情：RGB 灯珠数 / 风扇转速 / 显示屏分辨率。"""
        cat = status.descriptor.category
        if cat == C.Category.RGB:
            led = status.telemetry.get("led_count")
            if not led:
                led = status.descriptor.options.get("led_count")
            if not led:
                led = status.target.get("led_count")
            try:
                led = int(led) if led is not None else None
            except (TypeError, ValueError):
                led = None
            return {"led_count": led}
        if cat == C.Category.FAN:
            rpm = status.actual.get("rpm")
            if rpm is None:
                rpm = status.telemetry.get("fan_rpm")
            try:
                rpm = int(rpm) if rpm is not None else None
            except (TypeError, ValueError):
                rpm = None
            return {"fan_rpm": rpm}
        if cat == C.Category.GPU:
            data = status.actual or status.telemetry or {}
            return {
                "gpu_core_clock": data.get("core_clock"),
                "gpu_mem_clock": data.get("mem_clock"),
                "gpu_core_offset": data.get("core_offset"),
                "gpu_mem_offset": data.get("mem_offset"),
                "gpu_applied": bool(data.get("applied")),
                "gpu_pending": bool(data.get("pending")),
            }
        resolution = status.telemetry.get("resolution")
        if not resolution:
            key = status.target.get("resolution") or status.descriptor.options.get("resolution")
            if key in C.LCD_RESOLUTIONS:
                w, h = C.LCD_RESOLUTIONS[key]
                resolution = f"{w}x{h}"
        return {"resolution": resolution}

    def online_summary(self, status: DeviceStatus) -> str:
        """在线状态摘要（用于 CLI / 控制台 / 设备管理）。"""
        if not status.online:
            return "离线"
        detail = self.device_detail(status)
        cat = status.descriptor.category
        if cat == C.Category.RGB and detail.get("led_count") is not None:
            return f"在线 · {detail['led_count']} 颗灯珠"
        if cat == C.Category.FAN and detail.get("fan_rpm") is not None:
            return f"在线 · {detail['fan_rpm']} RPM"
        if cat == C.Category.LCD and detail.get("resolution"):
            return f"在线 · {detail['resolution']}"
        if cat == C.Category.GPU:
            data = status.actual or status.telemetry or {}
            if data.get("pending"):
                return f"在线 · 待确认 ({data.get('pending_remaining', 0)}s)"
            if data.get("applied"):
                return (f"在线 · 核心 {int(detail.get('gpu_core_offset') or 0):+d} / "
                        f"显存 {int(detail.get('gpu_mem_offset') or 0):+d} MHz")
            return "在线 · 未应用超频"
        return "在线"

    def supported_devices(self) -> List[Dict[str, Any]]:
        """设备支持列表（独立文件 config/device_support.json）。"""
        return [dict(item) for item in self._support_items]

    def register_adapter(self, cls) -> None:
        """扩展点：注册自定义适配器类。"""
        adapters.register(cls)

    def _resolve_target(self, desc: DeviceDescriptor, saved_target: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """合并保存状态与设备默认值；LCD 设备以配置的原生分辨率/字节序为准修正旧状态。"""
        base = default_target(desc.category, desc)
        if not saved_target:
            return base
        merged = {**base, **saved_target}
        if desc.category == C.Category.LCD:
            opts = desc.options or {}
            if opts.get("resolution") in C.LCD_RESOLUTIONS:
                merged["resolution"] = opts["resolution"]
            if opts.get("pixel_order") in ("rgb565_le", "rgb565_be"):
                merged["pixel_order"] = opts["pixel_order"]
            try:
                merged = validate_lcd(**merged)
            except (ValueError, TypeError):
                merged = base
        elif desc.category == C.Category.GPU:
            try:
                merged = validate_gpu_oc(**merged)
            except (ValueError, TypeError):
                merged = base
        return merged

    def add_device(self, descriptor: DeviceDescriptor) -> None:
        """运行时动态新增设备。"""
        adapter = adapters.create(descriptor)
        adapter.connect()
        self.adapter_map[descriptor.id] = adapter
        if hasattr(adapter, "log_callback"):
            adapter.log_callback = (
                lambda level, msg, _id=descriptor.id: self._log(level, _id, msg)
            )
        self._default_names.setdefault(descriptor.id, descriptor.name)
        self._controllable.setdefault(descriptor.id, True)
        self.statuses[descriptor.id] = DeviceStatus(
            descriptor, online=True, mode=adapter.mode,
            target=default_target(descriptor.category, descriptor)
        )
        self._log("INFO", descriptor.id, f"动态新增设备 {descriptor.name}")

    def shutdown(self) -> None:
        """停止所有适配器后台线程并释放硬件句柄。"""
        for adapter in list(self.adapter_map.values()):
            try:
                adapter.disconnect()
            except Exception:  # noqa: BLE001
                pass
        try:
            from . import fan_hw
            fan_hw.restore_all()
        except Exception:  # noqa: BLE001
            pass

    def _load_state(self) -> Dict[str, Dict[str, Any]]:
        if not self.state_path.exists():
            return {}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return self._migrate_state(data)

    @staticmethod
    def _migrate_state(data: Dict[str, Any]) -> Dict[str, Any]:
        """迁移旧版 LCD 设备 ID（新旧设备标反：旧 frozen_warframe=960x540 Bulk、旧 dv_series=320x240 SCSI）。"""
        if not isinstance(data, dict):
            return {}
        if "lcd.dynamic_vision" in data:
            return data
        old_fw = data.get("lcd.frozen_warframe")
        old_dv = data.get("lcd.dv_series")
        if isinstance(old_fw, dict) and old_fw.get("resolution") == "bulk_960x540":
            data["lcd.dynamic_vision"] = old_fw
            if isinstance(old_dv, dict):
                data["lcd.frozen_warframe"] = old_dv
            else:
                data.pop("lcd.frozen_warframe", None)
            data.pop("lcd.dv_series", None)
        return data

    def save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {dev_id: st.target for dev_id, st in self.statuses.items() if st.target}
        self.state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------------- 查询 ----------------
    def get(self, device_id: str) -> DeviceStatus:
        if device_id not in self.statuses:
            raise KeyError(f"未知设备: {device_id}（可用: {', '.join(self.statuses)}）")
        return self.statuses[device_id]

    def _is_hidden_virtual(self, status: DeviceStatus) -> bool:
        """设置中关闭虚拟设备后，仿真设备对设备列表/控制/统计均不可见。"""
        return (status.descriptor.adapter == "virtual"
                and not preferences.virtual_devices_enabled())

    def list_devices(self, category: Optional[C.Category] = None) -> List[DeviceStatus]:
        items = [s for s in self.statuses.values() if not self._is_hidden_virtual(s)]
        if category is not None:
            items = [s for s in items if s.descriptor.category == category]
        return items

    # ---------------- 指令下发 ----------------
    def _apply(self, device_id: str, category: C.Category, target: Dict[str, Any],
               auto: bool = False) -> DeviceStatus:
        st = self.get(device_id)
        if self._is_hidden_virtual(st):
            raise RuntimeError(f"虚拟设备 {device_id}（{st.descriptor.name}）已在设置中关闭，请先在「设置」页开启虚拟设备")
        if st.descriptor.category != category:
            raise ValueError(f"设备 {device_id} 属于 {st.descriptor.category.value}，非 {category.value}")
        feature = {C.Category.RGB: "rgb", C.Category.FAN: "fan", C.Category.LCD: "lcd",
                   C.Category.GPU: "gpu_overclock"}.get(category)
        if feature and not preferences.feature_enabled(feature):
            label = preferences.FEATURE_OPTIONS[feature][0]
            raise RuntimeError(f"{label}功能已在设置中关闭，请先在「设置」页开启")
        if not self.is_controllable(device_id):
            raise RuntimeError(f"设备 {device_id}（{st.descriptor.name}）已关闭控制，请在设备管理中勾选「可控制」")
        adapter = self.adapter_map.get(device_id)
        if adapter is None:
            raise RuntimeError(f"设备 {device_id} 无可用适配器: {st.last_error}")
        method = {C.Category.RGB: "apply_rgb", C.Category.FAN: "apply_fan",
                  C.Category.LCD: "apply_lcd", C.Category.GPU: "apply_gpu"}[category]
        try:
            if category == C.Category.RGB:
                with self._rgb_apply_lock:
                    self._rgb_applying.add(device_id)
            try:
                fn = getattr(adapter, method)
                actual = fn(target) if category == C.Category.RGB else fn(target, self.telemetry)
                readback = adapter.readback(category, target)
                st.target = dict(target)
                st.actual = dict(actual)
                st.mode = adapter.mode
                st.online = True
                st.last_error = ""
                st.synced_now()
                if category == C.Category.RGB:
                    self._update_rgb_color_telemetry()
                ack = readback.get("bridge_ack", readback.get("handshake_ok", True))
                prefix = "自动重同步" if auto else "指令已下发并确认"
                self._log("OK", device_id, f"{category.value.upper()} {prefix} "
                          f"(mode={adapter.mode}, ack={ack})", category="auto" if auto else "command")
                if ack is False:
                    st.note("回读确认未通过，请检查桥接服务/设备占用")
                    self._log("WARN", device_id, st.last_error)
            finally:
                if category == C.Category.RGB:
                    with self._rgb_apply_lock:
                        self._rgb_applying.discard(device_id)
        except Exception as exc:  # noqa: BLE001
            if category not in (C.Category.LCD, C.Category.GPU):
                st.online = False
            st.note(str(exc))
            self._log("ERROR", device_id, f"{category.value.upper()} 下发失败: {exc}")
            raise
        self.save_state()
        return st

    def _sync_music_capture(self, start: bool) -> None:
        """音乐律动时确保音频采集线程运行；整机无音乐模式时停止采集。"""
        try:
            from . import audio_capture
            reactor = audio_capture.get_reactor()
            if start:
                reactor.ensure_started()
                return
            has_music = any(
                (st.target or {}).get("mode") == C.RGBMode.MUSIC.value
                for st in self.list_devices(C.Category.RGB)
            )
            if not has_music:
                reactor.stop()
        except Exception:  # noqa: BLE001 - 音频采集异常不影响灯光下发
            pass

    def set_rgb(self, device_id: str, **params) -> DeviceStatus:
        old = self.statuses.get(device_id)
        old_target = (old.target or {}) if old is not None else {}
        if "wave_colors" not in params or params.get("wave_colors") is None:
            existing = old_target.get("wave_colors")
            if isinstance(existing, (list, tuple)) and existing:
                params["wave_colors"] = list(existing)
        if "led_colors" not in params or params.get("led_colors") is None:
            existing = old_target.get("led_colors")
            if isinstance(existing, (list, tuple)) and existing:
                params["led_colors"] = list(existing)
        target = validate_rgb(**params)
        if target.get("mode") == C.RGBMode.MUSIC.value:
            self._sync_music_capture(True)
        try:
            st = self._apply(device_id, C.Category.RGB, target)
        except Exception:
            if target.get("mode") == C.RGBMode.MUSIC.value:
                self._sync_music_capture(False)
            raise
        if target.get("mode") != C.RGBMode.MUSIC.value:
            self._sync_music_capture(False)
        # 虚拟灯带：灯珠数量属于设备信息，随灯效下发保持一致并持久化
        if st.descriptor.adapter == "virtual":
            adapter = self.adapter_map.get(device_id)
            if adapter is not None:
                st.descriptor.options["led_count"] = target["led_count"]
                if hasattr(adapter, "specs"):
                    cur = adapter.specs()
                    entry = {k: cur[k] for k in C.VIRTUAL_SPEC_KEYS if cur.get(k) is not None}
                else:
                    entry = {}
                entry["led_count"] = target["led_count"]
                if self._specs.get(device_id) != entry:
                    self._specs[device_id] = entry
                    self._save_overrides()
        return st

    def set_fan(self, device_id: str, **params) -> DeviceStatus:
        target = validate_fan(**params)
        st = self.get(device_id)
        if self._is_pump_device(st.descriptor):
            if target["strategy"] == C.FanStrategy.STOP.value:
                raise ValueError(f"{st.descriptor.name} 是水冷水泵，不能使用停转策略")
            target["curve"] = [[t, max(C.FAN_PUMP_MIN_DUTY, int(d))]
                               for t, d in target["curve"]]
            target["duty"] = max(C.FAN_PUMP_MIN_DUTY, int(target["duty"]))
            target["min_duty"] = max(C.FAN_PUMP_MIN_DUTY, int(target["min_duty"]))
            target["stop_temp"] = 0
        with self._fan_lock:
            return self._apply(device_id, C.Category.FAN, target)

    def set_lcd(self, device_id: str, **params) -> DeviceStatus:
        target = validate_lcd(**params)
        return self._apply(device_id, C.Category.LCD, target)

    def set_gpu(self, device_id: str, **params) -> DeviceStatus:
        """应用 GPU 超频设置（核心/显存偏移、功耗/温度上限、安全时间、风扇）。"""
        target = validate_gpu_oc(**params)
        st = self._apply(device_id, C.Category.GPU, target)
        st.synced_now()
        return st

    def confirm_gpu(self, device_id: str) -> DeviceStatus:
        """确认保留当前待确认的 GPU 超频设置（取消安全回滚倒计时）。"""
        st = self.get(device_id)
        if st.descriptor.category != C.Category.GPU:
            raise ValueError(f"设备 {device_id} 属于 {st.descriptor.category.value}，非 GPU 超频设备")
        if self._is_hidden_virtual(st):
            raise RuntimeError(f"设备 {device_id} 当前不可用")
        if not preferences.feature_enabled("gpu_overclock"):
            raise RuntimeError("GPU 超频功能已在设置中关闭，请先在「设置」页开启")
        adapter = self.adapter_map.get(device_id)
        if adapter is None or not hasattr(adapter, "confirm_gpu"):
            raise RuntimeError(f"设备 {device_id} 无可用 GPU 超频适配器: {st.last_error}")
        try:
            actual = adapter.confirm_gpu()
        except Exception as exc:  # noqa: BLE001
            st.note(str(exc))
            self._log("ERROR", device_id, f"GPU 超频确认失败: {exc}")
            raise
        st.actual = dict(actual)
        st.telemetry = dict(actual)
        st.last_error = ""
        st.synced_now()
        return st

    def reset_gpu(self, device_id: str) -> DeviceStatus:
        """一键恢复 GPU 默认设置（立即回滚时钟偏移/功耗/温度/风扇并重置目标参数）。"""
        st = self.get(device_id)
        if st.descriptor.category != C.Category.GPU:
            raise ValueError(f"设备 {device_id} 属于 {st.descriptor.category.value}，非 GPU 超频设备")
        if self._is_hidden_virtual(st):
            raise RuntimeError(f"设备 {device_id} 当前不可用")
        if not preferences.feature_enabled("gpu_overclock"):
            raise RuntimeError("GPU 超频功能已在设置中关闭，请先在「设置」页开启")
        if not self.is_controllable(device_id):
            raise RuntimeError(f"设备 {device_id}（{st.descriptor.name}）已关闭控制，请在设备管理中勾选「可控制」")
        adapter = self.adapter_map.get(device_id)
        if adapter is None or not hasattr(adapter, "revert_gpu"):
            raise RuntimeError(f"设备 {device_id} 无可用 GPU 超频适配器: {st.last_error}")
        try:
            actual = adapter.revert_gpu()
        except Exception as exc:  # noqa: BLE001
            st.note(str(exc))
            self._log("ERROR", device_id, f"GPU 恢复默认设置失败: {exc}")
            raise
        st.target = validate_gpu_oc()
        st.actual = dict(actual)
        st.telemetry = dict(actual)
        st.online = bool(actual.get("online", st.online))
        st.last_error = ""
        st.synced_now()
        self.save_state()
        self._log("OK", device_id,
                  "GPU 已恢复默认设置（频率偏移归零 / 默认功耗与温度 / 自动风扇）",
                  category="command")
        return st

    def gpu_state(self) -> Dict[str, Any]:
        """GPU 超频页实时状态（供 /api/stats 高频轮询），探测结果同步回设备状态。"""
        for st in self.list_devices(C.Category.GPU):
            adapter = self.adapter_map.get(st.descriptor.id)
            base = {"device": st.descriptor.id, "name": st.descriptor.name,
                    "controllable": self.is_controllable(st.descriptor.id),
                    "target": dict(st.target)}
            if adapter is None:
                return {**base, "online": False, "mode": "offline", "state": {},
                        "error": st.last_error}
            try:
                probe = adapter.probe()
            except Exception as exc:  # noqa: BLE001
                return {**base, "online": False, "mode": "offline", "state": {},
                        "error": str(exc)}
            st.telemetry = dict(probe)
            st.actual = dict(probe)
            st.online = bool(probe.get("online", False))
            if st.online:
                self._merge_telemetry(probe)
            return {**base, "online": st.online,
                    "mode": st.mode if st.online else "offline",
                    "state": probe, "error": probe.get("error") or st.last_error}
        return {}

    def auto_resume_lcd(self) -> List[str]:
        """启动时按持久化状态恢复各 LCD 的实时帧流（失败仅记录警告）。"""
        if not preferences.feature_enabled("lcd"):
            return []
        resumed: List[str] = []
        for st in self.list_devices(C.Category.LCD):
            target = st.target or {}
            if not target:
                continue
            try:
                self.set_lcd(st.descriptor.id, **target)
                resumed.append(st.descriptor.id)
            except Exception as exc:  # noqa: BLE001
                self._log("WARN", st.descriptor.id, f"LCD 自动恢复失败: {exc}")
        return resumed

    def auto_resume_rgb(self) -> List[str]:
        """启动时按持久化目标恢复真实 RGB 设备（重启后立即恢复同步与灯效）。"""
        if not preferences.feature_enabled("rgb"):
            return []
        resumed: List[str] = []
        for st in self.list_devices(C.Category.RGB):
            if st.descriptor.adapter == "virtual" or st.mode != "real" or not st.online:
                continue
            target = st.target or {}
            if not target or not self.is_controllable(st.descriptor.id):
                continue
            try:
                self.set_rgb(st.descriptor.id, **target)
                resumed.append(st.descriptor.id)
            except Exception as exc:  # noqa: BLE001
                self._log("WARN", st.descriptor.id, f"RGB 自动恢复失败: {exc}")
        return resumed

    # ---------------- 全局同步与预设 ----------------
    def sync_rgb_all(self, **params) -> List[str]:
        """统一调节所有 RGB 设备，实现整机灯效同步。"""
        if not preferences.feature_enabled("rgb"):
            raise RuntimeError("RGB 灯光功能已在设置中关闭，请先在「设置」页开启")
        changed = []
        for st in self.list_devices(C.Category.RGB):
            if not self.is_controllable(st.descriptor.id):
                continue
            opts = dict(params)
            # 整机同步时灯珠数量自动跟随各设备自身灯珠数，不接受统一的 led_count 覆盖
            opts.pop("led_count", None)
            if st.descriptor.adapter == "colorful_gpu_v1" and opts.get("mode") not in (
                None, "off", "static", "breathing", "rainbow", "wave", "music", "custom", "follow"
            ):
                opts["mode"] = "rainbow"
            self.set_rgb(st.descriptor.id, **{**st.target, **opts})
            changed.append(st.descriptor.id)
        return changed

    def sync_fan_all(self, **params) -> List[str]:
        """统一调节已加入「全部风扇控制器」列表的风扇控制器（保留各自已有曲线等未指定字段）。"""
        if not preferences.feature_enabled("fan"):
            raise RuntimeError("风扇控制功能已在设置中关闭，请先在「设置」页开启")
        changed = []
        requested = params.get("strategy")
        is_stop = str(getattr(requested, "value", requested) or "").lower() == "stop"
        for st in self.list_devices(C.Category.FAN):
            if not self.is_controllable(st.descriptor.id):
                continue
            if not self.in_fan_group(st.descriptor.id):
                continue
            if is_stop and self._is_pump_device(st.descriptor):
                self._log("WARN", st.descriptor.id, "水冷水泵不能停转，已跳过停转策略",
                          category="warning")
                continue
            merged = {**st.target, **params}
            self.set_fan(st.descriptor.id, **merged)
            changed.append(st.descriptor.id)
        return changed

    def _device_temp(self, adapter) -> float:
        """按控制器配置的温度源选择遥测温度（GPU 风扇跟随显卡温度）。"""
        source = str(getattr(adapter, "options", {}).get("temp_source", "cpu")).lower()
        if source in ("gpu", "gpu_hotspot") and self.telemetry.get("gpu_temp") is not None:
            return float(self.telemetry["gpu_temp"])
        return float(self.telemetry.get("cpu_temp", 42.0))

    def apply_preset(self, name: str) -> List[str]:
        if name not in C.PRESETS:
            raise ValueError(f"未知预设: {name}（可用: {', '.join(C.PRESETS)}）")
        preset = C.PRESETS[name]
        self._log("INFO", "*", f"应用预设 [{name}]: {preset['description']}")
        changed = []
        skipped = 0
        skipped_group = 0
        for cat, key in ((C.Category.RGB, "rgb"), (C.Category.FAN, "fan"), (C.Category.LCD, "lcd")):
            if not preferences.feature_enabled(key):
                continue
            for st in self.list_devices(cat):
                if not self.is_controllable(st.descriptor.id):
                    skipped += 1
                    continue
                if cat == C.Category.FAN and not self.in_fan_group(st.descriptor.id):
                    skipped_group += 1
                    continue
                merged = {**st.target, **preset[key]}
                getattr(self, f"set_{cat.value}")(st.descriptor.id, **merged)
                changed.append(st.descriptor.id)
        if skipped:
            self._log("INFO", "*", f"预设 [{name}] 已跳过 {skipped} 个已关闭控制的设备")
        if skipped_group:
            self._log("INFO", "*",
                      f"预设 [{name}] 已跳过 {skipped_group} 个未加入「全部风扇控制器」列表的设备")
        return changed

    # ---------------- 状态监测与实时反馈 ----------------
    def _update_rgb_color_telemetry(self) -> None:
        """刷新 telemetry['rgb_color']：当前 RGB 灯光颜色/彩虹（LCD 主题色「跟随 RGB 灯光」使用）。"""
        def _valid(st: DeviceStatus) -> str:
            c = str((st.target or {}).get("color") or "").strip()
            return c.upper() if len(c) == 7 and c.startswith("#") else ""

        try:
            music_rainbow = str(preferences.music_settings().get("color_mode") or "") == "rainbow"
        except Exception:  # noqa: BLE001
            music_rainbow = False

        def _is_rainbow(st: DeviceStatus) -> bool:
            mode = str((st.target or {}).get("mode") or "").strip().lower()
            if mode == "rainbow":
                return True
            return mode == "music" and music_rainbow

        def _scan(states, require_controllable: bool = False,
                  skip_virtual: bool = False, require_on: bool = False) -> str:
            first_color = ""
            for st in states:
                if skip_virtual and st.descriptor.adapter == "virtual":
                    continue
                if require_controllable and not self.is_controllable(st.descriptor.id):
                    continue
                mode = str((st.target or {}).get("mode") or "").strip().lower()
                if mode != "off" and _is_rainbow(st):
                    return "rainbow"
                if require_on and mode == "off":
                    continue
                if not first_color:
                    c = _valid(st)
                    if c:
                        first_color = c
            return first_color

        rgb = self.list_devices(C.Category.RGB)
        color = (
            _scan(rgb, require_controllable=True, skip_virtual=True, require_on=True)
            or _scan(rgb, skip_virtual=True)
            or _scan(rgb)
        )
        self.telemetry["rgb_color"] = color or "#00E5FF"

    def _collect_fan_rpms(self) -> Dict[str, int]:
        """从各风扇控制器当前状态汇总 {设备ID: RPM}（供 LCD 仪表选择风扇来源）。"""
        result: Dict[str, int] = {}
        for st in self.list_devices(C.Category.FAN):
            rpm = st.actual.get("rpm") if isinstance(st.actual, dict) else None
            if rpm is None:
                rpm = st.telemetry.get("fan_rpm")
            if rpm is None:
                continue
            try:
                result[st.descriptor.id] = int(round(float(rpm)))
            except (TypeError, ValueError):
                continue
        return result

    def poll_fan_rpms(self, min_interval: float = 0.8) -> Dict[str, int]:
        """轻量轮询各风扇控制器转速，更新 telemetry['fan_rpms']（供实时仪表与预览）。"""
        now = time.time()
        if now - getattr(self, "_fan_rpm_poll_at", 0.0) < min_interval:
            return dict(self.telemetry.get("fan_rpms") or {})
        try:
            if preferences.feature_enabled("fan"):
                for st in self.list_devices(C.Category.FAN):
                    adapter = self.adapter_map.get(st.descriptor.id)
                    if adapter is None:
                        continue
                    try:
                        probe = adapter.probe()
                        st.telemetry = dict(probe)
                        if probe.get("fan_rpm") is not None and getattr(adapter, "hardware_controlled", False):
                            if not isinstance(st.actual, dict):
                                st.actual = {}
                            st.actual["rpm"] = probe.get("fan_rpm")
                    except Exception:  # noqa: BLE001
                        continue
        except Exception:  # noqa: BLE001
            pass
        self._fan_rpm_poll_at = now
        mapping = self._collect_fan_rpms()
        self.telemetry["fan_rpms"] = mapping
        return dict(mapping)

    def _merge_telemetry(self, probe: Dict[str, Any]) -> None:
        virtual = str(probe.get("adapter") or "") == "virtual"
        for key in (
            "cpu_temp", "fan_rpm", "gpu_temp",
            "cpu_usage", "cpu_percent", "gpu_usage", "gpu_percent",
            "gpu_mem_used", "gpu_mem_total", "gpu_fan", "gpu_clock", "gpu_mem_clock",
            "cpu_clock_mhz", "cpu_clock_ghz", "mem_temp",
            "gpu_devices", "mem_modules",
            "net_up_bps", "net_down_bps",
            "disk_read_bps", "disk_write_bps", "disk_usage", "disk_temp",
            "mem_percent", "mem_used_gb", "mem_total_gb",
        ):
            value = probe.get(key)
            if value is None:
                continue
            if virtual and key in ("cpu_temp", "gpu_temp") and key in self._telemetry_real_keys:
                continue
            self.telemetry[key] = value
            if not virtual and key in ("cpu_temp", "gpu_temp"):
                self._telemetry_real_keys.add(key)

    def _lcd_presence(self) -> Dict[str, bool]:
        """按配置把物理在线的 LCD 设备分配给各 LCD 配置项，返回 {设备ID: 是否在线}。

        每项通过 options.detect 指定 PnP 实例 ID 匹配串（支持用 | 分隔多个，
        任一命中即算在线），例如：
          - 利民 Dynamic Vision 360 ARGB（5.5 寸 960×540）: USB\\VID_87AD&PID_70DB (USBDISPLAY)
          - 利民寒冰堡垒 Frozen Warframe（2.4 寸 320×240）: USB\\VID_0402&PID_3922 或 USBSTOR\\...VEN_USBLCD...
        同一匹配串对应多块屏时，按配置顺序逐个分配给不同物理设备。
        """
        lcd_items = [s for s in self.statuses.values()
                     if s.descriptor.category == C.Category.LCD and s.descriptor.options.get("detect")]
        if not lcd_items:
            return {}
        present = hardware.present_device_ids()
        # 仅保留物理总线节点，避免同一设备的 STORAGE\VOLUME、SWD\WPDBUSENUM 副本重复计数
        present = [d for d in present
                   if d.upper().startswith(("USB\\", "USBSTOR\\", "HID\\", "DISPLAY\\", "PCI\\"))]
        used: set = set()
        result: Dict[str, bool] = {}
        for st in lcd_items:
            patterns = [p.strip().upper() for p in str(st.descriptor.options["detect"]).split("|") if p.strip()]
            matches: list[str] = []
            for pattern in patterns:
                matches = [d for d in present if d not in used and pattern in d.upper()]
                if matches:
                    break
            if matches:
                used.add(matches[0])
                result[st.descriptor.id] = True
            else:
                result[st.descriptor.id] = False
        return result

    def refresh(self) -> Dict[str, Any]:
        """轮询所有设备状态，检测漂移并在必要时自动重同步。"""
        try:
            self._update_rgb_color_telemetry()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._merge_telemetry(hardware.live_stats())
        except Exception:  # noqa: BLE001
            pass
        lcd_online = self._lcd_presence()
        for dev_id, st in self.statuses.items():
            adapter = self.adapter_map.get(dev_id)
            if adapter is None:
                continue
            prev_online = st.online
            try:
                probe = adapter.probe()
                st.telemetry = dict(probe)
                if st.descriptor.category == C.Category.GPU:
                    st.actual = dict(probe)
                if st.descriptor.category == C.Category.FAN:
                    if st.mode != adapter.mode:
                        st.mode = adapter.mode
                    if not isinstance(st.actual, dict):
                        st.actual = {}
                    if probe.get("fan_rpm") is not None and getattr(adapter, "hardware_controlled", False):
                        st.actual["rpm"] = probe.get("fan_rpm")
                    if probe.get("hardware_duty") is not None:
                        st.actual["hardware_duty"] = probe.get("hardware_duty")
                self._merge_telemetry(probe)
                online = bool(probe.get("online", True))
                if dev_id in lcd_online:
                    online = lcd_online[dev_id]
                st.online = online
            except Exception as exc:  # noqa: BLE001
                st.online = False
                st.note(str(exc))
                self._log("ERROR", dev_id, f"状态轮询失败: {exc}")
                continue

            if prev_online != st.online:
                if st.online:
                    self._log("INFO", dev_id, "设备已连接", category="system")
                else:
                    self._log("WARN", dev_id, "设备未检测到（可能已断开）", category="warning")

            if (st.descriptor.category == C.Category.FAN and self.auto_resync and st.target
                    and self.is_controllable(dev_id) and preferences.feature_enabled("fan")):
                temp = self._device_temp(adapter)
                floor = C.FAN_PUMP_MIN_DUTY if self._is_pump_device(st.descriptor) else 0
                duty = compute_fan_duty(st.target, temp,
                                        is_critical=temp >= C.FAN_CRITICAL_TEMP, min_floor=floor)
                if duty != st.actual.get("computed_duty"):
                    try:
                        with self._fan_lock:
                            self._apply(dev_id, C.Category.FAN, st.target, auto=True)
                    except Exception:  # noqa: BLE001
                        pass
        return dict(self.telemetry)

    def refresh_fans(self, reassert_interval: float = 5.0) -> Dict[str, Any]:
        """高频风扇控制循环：刷新实时温度/转速，按策略更新硬件 PWM。

        由后台线程周期性调用：温度变化导致目标占空比变化时立即下发；对真实
        硬件控制器每隔 ``reassert_interval`` 秒重写一次手动模式与占空比，
        防止 BIOS/原厂服务在后台把通道切回自动。
        """
        if not preferences.feature_enabled("fan"):
            return dict(self.telemetry)
        with self._fan_lock:
            fans = self.list_devices(C.Category.FAN)
            if not fans:
                return dict(self.telemetry)
            now = time.time()
            for st in fans:
                dev_id = st.descriptor.id
                adapter = self.adapter_map.get(dev_id)
                if adapter is None:
                    continue
                try:
                    probe = adapter.probe()
                    st.telemetry = dict(probe)
                    self._merge_telemetry(probe)
                    if probe.get("online") is not None:
                        st.online = bool(probe.get("online", True))
                    if st.mode != adapter.mode:
                        st.mode = adapter.mode
                    if not isinstance(st.actual, dict):
                        st.actual = {}
                    if probe.get("fan_rpm") is not None and getattr(adapter, "hardware_controlled", False):
                        st.actual["rpm"] = probe.get("fan_rpm")
                    if probe.get("hardware_duty") is not None:
                        st.actual["hardware_duty"] = probe.get("hardware_duty")
                except Exception:  # noqa: BLE001
                    continue
                if not (self.auto_resync and st.target and self.is_controllable(dev_id)):
                    continue
                temp = self._device_temp(adapter)
                floor = C.FAN_PUMP_MIN_DUTY if self._is_pump_device(st.descriptor) else 0
                duty = compute_fan_duty(st.target, temp,
                                        is_critical=temp >= C.FAN_CRITICAL_TEMP, min_floor=floor)
                reassert = (bool(getattr(adapter, "hardware_controlled", False))
                            and now - st.last_sync >= reassert_interval)
                if duty != st.actual.get("computed_duty") or reassert:
                    try:
                        self._apply(dev_id, C.Category.FAN, st.target, auto=True)
                    except Exception:  # noqa: BLE001
                        pass
        try:
            self.telemetry["fan_rpms"] = self._collect_fan_rpms()
        except Exception:  # noqa: BLE001
            pass
        return dict(self.telemetry)

    def monitor(self, interval: float = 1.0, duration: Optional[float] = None,
                callback: Optional[Callable[[Dict[str, Any]], None]] = None) -> None:
        """实时监测循环；callback 每次刷新后调用，用于 UI 实时反馈。"""
        if not C.MONITOR_INTERVAL_MIN <= interval <= C.MONITOR_INTERVAL_MAX:
            raise ValueError(f"轮询间隔超出 {C.MONITOR_INTERVAL_MIN}..{C.MONITOR_INTERVAL_MAX}s")
        start = time.time()
        self._log("INFO", "*", f"开始实时监测，间隔 {interval}s")
        try:
            while True:
                tele = self.refresh()
                if callback:
                    callback(tele)
                if duration is not None and time.time() - start >= duration:
                    break
                time.sleep(interval)
        except KeyboardInterrupt:
            pass
        finally:
            self._log("INFO", "*", "实时监测已停止")

    def summary(self) -> Dict[str, Any]:
        visible = self.list_devices()
        counts = {c.value: sum(1 for s in visible if s.descriptor.category == c) for c in C.Category}
        return {
            "devices": len(visible),
            "online": sum(1 for s in visible if s.online),
            "by_category": counts,
            "online_by_category": {
                c.value: sum(1 for s in visible if s.descriptor.category == c and s.online)
                for c in C.Category
            },
            "telemetry": dict(self.telemetry),
            "modes": sorted({s.mode for s in visible}),
        }

    def _log(self, level: str, device: str, message: str, category: Optional[str] = None) -> None:
        """分类记录日志；相同(类别,级别,设备,消息)自动合并计数，防止刷屏。"""
        category = category or {
            "OK": "command", "INFO": "system", "WARN": "warning", "ERROR": "error"
        }.get(level, "system")
        now = time.strftime("%H:%M:%S")
        for item in self.logs:
            if (item["category"], item["level"], item["device"], item["message"]) == (
                category, level, device, message
            ):
                item["repeat"] = item.get("repeat", 1) + 1
                item["time"] = now
                return
        self.logs.append({
            "time": now,
            "level": level,
            "category": category,
            "device": device,
            "message": message,
            "repeat": 1,
        })
