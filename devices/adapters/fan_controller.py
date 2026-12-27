"""风扇控制器适配器：FanControl 配置桥 + 逐控制器独立策略计算。

不直接操作主板 EC/SMBus 或 NVAPI 调扇（避免与 FanControl 抢占硬件总线），
而是让每个设备对应 FanControl 里的一个 Control（control_id），独立计算/持久化
目标占空比，写入 runtime/fan_targets.json 的 controls[control_id] 与 channels；
同时可读取 FanControl 的 userConfig.json 自动发现物理控制器
（CPU 风扇、各机箱风扇组、水泵、显卡风扇等）。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import constants as C, fan_hw, hardware
from ..models import compute_fan_duty, is_pump_name
from .base import DeviceAdapter, PROJECT_ROOT

FANCONTROL_CONFIG_CANDIDATES = (
    r"C:\Program Files (x86)\FanControl\Configurations\userConfig.json",
    r"C:\Program Files\FanControl\Configurations\userConfig.json",
)
_BRIDGE_LOCK = threading.RLock()
_SIM_TEMP_LOCK = threading.Lock()
_SIM_TEMP = {"value": 42.0, "updated": 0.0}


def _shared_cpu_temp() -> float:
    """共享的模拟 CPU 温度（所有风扇适配器读数一致，避免互相覆盖抖动）。"""
    now = time.time()
    with _SIM_TEMP_LOCK:
        if now - _SIM_TEMP["updated"] >= 1.0:
            jitter = (time.time() * 9301 + 49297) % 233280 / 233280.0 - 0.5
            _SIM_TEMP["value"] = max(25.0, min(95.0, _SIM_TEMP["value"] + jitter * 0.8))
            _SIM_TEMP["updated"] = now
        return round(_SIM_TEMP["value"], 1)


def _resolve_fancontrol_config(options: Optional[Dict[str, Any]] = None) -> Optional[Path]:
    """定位 FanControl 的 userConfig.json；options.fancontrol_config 可显式覆盖（none=禁用）。"""
    options = options or {}
    explicit = options.get("fancontrol_config")
    if explicit is not None:
        text = str(explicit).strip()
        if text.lower() in ("none", "off", "false", "0"):
            return None
        path = Path(text)
        return path if path.is_file() else None
    env = os.environ.get("MXDEX_FANCONTROL_CONFIG") or os.environ.get("FANCONTROL_CONFIG")
    if env:
        path = Path(env)
        if path.is_file():
            return path
    candidates = list(FANCONTROL_CONFIG_CANDIDATES)
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if base:
            candidates.append(os.path.join(base, "FanControl", "Configurations", "userConfig.json"))
    candidates.append(str(PROJECT_ROOT / "runtime" / "fancontrol_config.json"))
    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return path
    return None


def read_fancontrol_controls(path: str | Path) -> List[Dict[str, Any]]:
    """读取 FanControl 配置中的控制项（兼容 userConfig.json 与简化的 bridge 快照）。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    controls = (data.get("FanControl") or {}).get("Controls")
    if not isinstance(controls, list):
        controls = data.get("Controls") if isinstance(data.get("Controls"), list) else None
    if not isinstance(controls, list) and isinstance(data.get("controls"), (list, dict)):
        raw = data["controls"]
        controls = list(raw.values()) if isinstance(raw, dict) else raw
    if not isinstance(controls, list):
        return []
    sensors = {}
    for item in ((data.get("FanControl") or {}).get("FanSensors") or []):
        if isinstance(item, dict) and item.get("Identifier"):
            sensors[item["Identifier"]] = item.get("NickName", "")
    result: List[Dict[str, Any]] = []
    for item in controls:
        if not isinstance(item, dict):
            continue
        identifier = str(item.get("Identifier") or item.get("control_id") or "").strip()
        if not identifier:
            continue
        sensor_id = ""
        paired = item.get("PairedFanSensor")
        if isinstance(paired, dict):
            sensor_id = str(paired.get("Identifier") or "")
        calibration = []
        for point in item.get("Calibration") or []:
            if isinstance(point, (list, tuple)) and len(point) >= 2:
                try:
                    calibration.append([int(point[0]), int(point[1])])
                except (TypeError, ValueError):
                    continue
        result.append({
            "control_id": identifier,
            "name": str(item.get("NickName") or item.get("name") or identifier),
            "sensor_id": sensor_id,
            "sensor_name": sensors.get(sensor_id, ""),
            "enabled": bool(item.get("Enable", item.get("enabled", True))),
            "hidden": bool(item.get("IsHidden", False)),
            "calibration": calibration,
        })
    return result


def _control_slug(identifier: str, gpu_index: int) -> str:
    m = re.search(r"/lpc/([^/]+)/control/(\d+)", identifier, re.I)
    if m:
        return f"{m.group(1).lower()}_c{m.group(2)}"
    if "nvapiwrapper" in identifier.lower():
        return f"gpu{gpu_index}"
    slug = re.sub(r"[^0-9a-zA-Z]+", "_", identifier).strip("_").lower()
    return slug or "control"


def discover_fancontrol_devices(options: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """从 FanControl 配置生成每个物理控制器独立的设备清单项；无配置时返回空列表。"""
    options = options or {}
    config_path = _resolve_fancontrol_config(options)
    if config_path is None:
        return []
    controls = read_fancontrol_controls(config_path)
    if not controls:
        return []
    devices: List[Dict[str, Any]] = []
    seen: set = set()
    gpu_index = 0
    for item in controls:
        identifier = item["control_id"]
        if not item["enabled"] or identifier in seen:
            continue
        seen.add(identifier)
        is_gpu = "nvapiwrapper" in identifier.lower()
        slug = _control_slug(identifier, gpu_index)
        if is_gpu:
            gpu_index += 1
        channel = slug.split("_")[-1] if "_c" in slug else slug
        if is_gpu:
            channel = f"GPU_FAN{gpu_index}"
        elif "_c" in slug:
            channel = f"control/{slug.split('_c')[-1]}"
        temp_source = "gpu" if is_gpu else "cpu"
        sensor_name = item.get("sensor_name") or ""
        connection = identifier if not sensor_name else f"{identifier} ({sensor_name})"
        vendor = "NVIDIA" if is_gpu else "Nuvoton / ASRock"
        device_options: Dict[str, Any] = {
            "control_id": identifier,
            "sensor_id": item.get("sensor_id", ""),
            "channel": channel,
            "temp_source": temp_source,
            "calibration": item.get("calibration") or [],
            "fancontrol_config": str(config_path),
            "fancontrol_sensor_name": sensor_name,
            "fancontrol_nickname": item["name"],
        }
        if options.get("bridge_dir"):
            device_options["bridge_dir"] = options["bridge_dir"]
        if "hardware_control" in options:
            device_options["hardware_control"] = options["hardware_control"]
        else:
            device_options["hardware_control"] = True
        devices.append({
            "id": f"fan.fc.{slug}",
            "name": item["name"],
            "category": "fan",
            "vendor": vendor,
            "adapter": "fan_pwm",
            "connection": connection,
            "hardware_id": identifier,
            "options": device_options,
        })
    return devices


class FanControllerAdapter(DeviceAdapter):
    name = "fan_pwm"
    capabilities = ("fan",)

    def __init__(self, descriptor, options=None):
        super().__init__(descriptor, options)
        self.control_id = str(self.options.get("control_id") or "").strip()
        self.sensor_id = str(self.options.get("sensor_id") or "").strip()
        self.channels = list(self.options.get("channels", []))
        if not self.control_id:
            if len(self.channels) == 1:
                self.control_id = self.channels[0]
            elif not self.channels:
                self.channels = ["CPU_FAN", "CHA_FAN1", "CHA_FAN2", "AIO_PUMP"]
                self.control_id = f"legacy/{self.descriptor.id}"
            else:
                self.control_id = f"legacy/{self.descriptor.id}"
        self.channel = str(self.options.get("channel") or (
            self.control_id if "/" not in self.control_id else self.control_id.rsplit("/", 1)[-1]
        ))
        self.temp_source = str(self.options.get("temp_source", "cpu")).lower()
        self.calibration = self.options.get("calibration") or []
        self._temp = _shared_cpu_temp()
        self._last_duty = 40
        self._nct = None
        self._hw_index: Optional[int] = None
        self._hw_chip = ""
        self._is_gpu_control = ("nvapiwrapper" in self.control_id.lower()
                                or self.temp_source == "gpu")
        self._gpu_backend = None
        self._gpu_client = None
        self._gpu_direct = False
        self._gpu_touched = False
        self._last_ack = False
        self.hardware_controlled = False
        self._hw_retry_at = 0.0
        hw_enabled = str(self.options.get("hardware_control", False)).lower() in (
            "1", "true", "yes", "on", "auto")
        self._hw_enabled = bool(hw_enabled and not os.environ.get("MXDEX_DISABLE_FAN_HW"))
        if self._hw_enabled:
            self._init_hardware()
        self._fc_config = _resolve_fancontrol_config(self.options)
        self._fc_controls: List[Dict[str, Any]] = (
            read_fancontrol_controls(self._fc_config) if self._fc_config else []
        )

    def _init_hardware(self) -> bool:
        """识别 control_id 对应的真实硬件控制器（Nuvoton HWM 或 NVIDIA NVML）。"""
        if self._is_gpu_control:
            return self._ensure_gpu_control()
        match = re.search(r"/lpc/(nct\d+[a-z0-9]*)/control/(\d+)", self.control_id, re.I)
        if not match:
            return False
        chip = match.group(1).lower()
        index = int(match.group(2))
        if chip not in ("nct6798d", "nct6799d") or not (0 <= index < len(fan_hw.MODE_REGISTERS)):
            return False
        ctl = fan_hw.get_nuvoton()
        if ctl is not None and ctl.available() and ctl.alive():
            self._nct = ctl
            self._hw_index = index
            self._hw_chip = ctl.chip_name or chip.upper()
            self.hardware_controlled = True
            if self.connected:
                self._mode = "real"
            return True
        return False

    def _ensure_hw_control(self, retry_interval: float = 5.0) -> bool:
        """Nuvoton 通道未接管时定期重试（启动瞬间端口争用导致识别失败可自动恢复 real）。"""
        if not self._hw_enabled:
            return False
        if self._is_gpu_control:
            return self._ensure_gpu_control()
        if self._nct is not None and self._hw_index is not None:
            self.hardware_controlled = True
            if self.connected:
                self._mode = "real"
            return True
        now = time.time()
        if now < self._hw_retry_at:
            return False
        self._hw_retry_at = now + max(0.5, retry_interval)
        if self._init_hardware() and self._nct is not None:
            self._hw_retry_at = 0.0
            return True
        return False

    def _ensure_gpu_control(self) -> bool:
        """检测显卡风扇写权限：管理员直写 NVML，或已有 gpu_oc 提权助手可用。"""
        if not self._is_gpu_control:
            return False
        if self._gpu_direct or self._gpu_client:
            self.hardware_controlled = True
            if self.connected:
                self._mode = "real"
            return True
        try:
            from .. import gpu_oc
            if gpu_oc.is_elevated():
                try:
                    self._gpu_backend = gpu_oc.NvmlBackend(int(self.options.get("gpu_index", 0)))
                    self._gpu_direct = True
                    self.hardware_controlled = True
                    if self.connected:
                        self._mode = "real"
                    return True
                except Exception:  # noqa: BLE001
                    self._gpu_backend = None
            info = gpu_oc.helper_alive(0.15)
            if info:
                self._gpu_client = gpu_oc.GpuHelperClient(info)
                self.hardware_controlled = True
                if self.connected:
                    self._mode = "real"
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _control_ids(self) -> List[str]:
        return [c["control_id"] for c in self._fc_controls]

    def _control_entry(self) -> Optional[Dict[str, Any]]:
        for item in self._fc_controls:
            if item["control_id"] == self.control_id:
                return item
        return None

    def _estimate_rpm(self, duty: int) -> int:
        points = sorted((int(p[0]), int(p[1])) for p in self.calibration if len(p) >= 2)
        if points:
            if duty <= points[0][0]:
                return points[0][1]
            if duty >= points[-1][0]:
                return points[-1][1]
            for (p0, r0), (p1, r1) in zip(points, points[1:]):
                if p0 <= duty <= p1 and p1 > p0:
                    return int(round(r0 + (r1 - r0) * (duty - p0) / (p1 - p0)))
        return int(duty / 100 * C.FAN_RPM_MAX)

    def _resolve_temp(self, telemetry: Optional[Dict[str, Any]] = None) -> float:
        telemetry = telemetry or {}
        if self.temp_source in ("gpu", "gpu_hotspot"):
            if telemetry.get("gpu_temp") is not None:
                return float(telemetry["gpu_temp"])
        if telemetry.get("cpu_temp") is not None:
            return float(telemetry["cpu_temp"])
        return self._temp

    def connect(self) -> bool:
        if self.hardware_controlled and (self._nct is not None or self._gpu_direct or self._gpu_client):
            self._mode = "real"
        else:
            self._mode = "bridge"
        self.connected = True
        return True

    def disconnect(self) -> None:
        try:
            if self._nct is not None and self._hw_index is not None:
                self._nct.restore(self._hw_index)
            elif self._is_gpu_control and self._gpu_touched:
                self._restore_gpu_fan()
        except Exception:  # noqa: BLE001
            pass
        super().disconnect()

    def probe(self) -> Dict[str, Any]:
        if self._nct is None and not self._is_gpu_control:
            self._ensure_hw_control()
        cpu_temp = fan_hw.read_cpu_temp()
        if cpu_temp is not None:
            self._temp = cpu_temp
        gpu_temp = hardware.read_gpu_temp() if self.temp_source == "gpu" else None
        rpm = self._estimate_rpm(self._last_duty)
        extra: Dict[str, Any] = {}
        online = self.connected
        source = "FanControl config" if self._fc_controls else (
            "FanControl bridge" if self.read_bridge_json("fancontrol_config.json") else "simulated telemetry"
        )
        if self._nct is not None and self._hw_index is not None:
            try:
                online = self._nct.alive()
                hw_rpm = self._nct.read_rpm(self._hw_index)
                hw_pwm = self._nct.read_pwm(self._hw_index)
                if hw_rpm is not None:
                    rpm = hw_rpm
                extra["hardware_duty"] = hw_pwm
                extra["hardware_mode"] = self._nct.read_mode(self._hw_index)
                source = f"{self._hw_chip} hardware"
            except Exception as exc:  # noqa: BLE001
                online = False
                extra["error"] = str(exc)
        elif self._is_gpu_control:
            if self._ensure_gpu_control():
                source = "NVML hardware" if self._gpu_direct else "NVML helper"
                rpms = hardware.read_gpu_stats()
                fan_pct = rpms.get("gpu_fan")
                if fan_pct is not None:
                    extra["hardware_duty"] = round(float(fan_pct), 1)
                    pct = max(0, min(100, int(round(float(fan_pct)))))
                    rpm = self._estimate_rpm(pct)
            else:
                source = "FanControl bridge (GPU 手动调速需管理员授权)"
        elif self.control_id and self.options.get("control_id") and self._fc_controls:
            online = self.control_id in self._control_ids()
        result: Dict[str, Any] = {
            "online": online,
            "adapter": self.name,
            "mode": self.mode,
            "source": source,
            "control_id": self.control_id,
            "channel": self.channel,
            "sensor_id": self.sensor_id,
            "temp_source": self.temp_source,
            "gpu_temp": gpu_temp,
            "fan_rpm": rpm,
        }
        result.update(extra)
        if cpu_temp is not None:
            result["cpu_temp"] = cpu_temp
        if gpu_temp is None:
            result.pop("gpu_temp", None)
        return result

    def _bridge_path(self) -> Path:
        return self.bridge_dir / "fan_targets.json"

    def _read_bridge(self) -> Dict[str, Any]:
        with _BRIDGE_LOCK:
            path = self._bridge_path()
            if not path.exists():
                return {}
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
            return data if isinstance(data, dict) else {}

    def _update_bridge(self, entry: Dict[str, Any]) -> None:
        with _BRIDGE_LOCK:
            data: Dict[str, Any] = {}
            if self._bridge_path().exists():
                try:
                    loaded = json.loads(self._bridge_path().read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        data = loaded
                except (OSError, ValueError):
                    data = {}
            data["schema_version"] = 2
            controls = data.get("controls")
            if not isinstance(controls, dict):
                controls = {}
            controls[self.control_id] = entry
            channels: Dict[str, Any] = {}
            for key, item in controls.items():
                if not isinstance(item, dict):
                    continue
                nested = item.get("channels")
                if isinstance(nested, dict):
                    channels.update(nested)
                else:
                    channels[item.get("channel") or key] = item.get("target_duty")
            data["controls"] = controls
            data["channels"] = channels
            data["updated"] = entry["updated"]
            self.bridge_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._bridge_path().with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._bridge_path())

    def _apply_gpu_duty(self, duty: int) -> Optional[Dict[str, Any]]:
        self._ensure_gpu_control()
        try:
            if self._gpu_direct and self._gpu_backend is not None:
                self._gpu_backend.set_fan_manual(int(duty))
                state = self._gpu_backend.read_state()
                self._gpu_touched = True
                self._last_ack = True
                return {"duty": state.get("fan_speed", duty), "ack": True}
            if self._gpu_client is not None:
                resp = self._gpu_client.rpc("fan_speed", speed=int(duty))
                state = resp.get("state") or {}
                self._gpu_touched = True
                self._last_ack = True
                return {"duty": state.get("fan_speed", duty), "ack": True}
        except Exception:  # noqa: BLE001 - 助手失效时退回桥接输出
            self._gpu_client = None
            self._gpu_direct = False
            self._gpu_backend = None
            self.hardware_controlled = False
            self._mode = "bridge"
        return None

    def _restore_gpu_fan(self) -> None:
        if not self._gpu_touched:
            return
        try:
            if self._gpu_direct and self._gpu_backend is not None:
                self._gpu_backend.set_fan_auto()
            elif self._gpu_client is not None:
                self._gpu_client.rpc("fan_auto", timeout=5.0)
        except Exception:  # noqa: BLE001
            pass
        self._gpu_touched = False

    def apply_fan(self, target: Dict[str, Any], telemetry: Dict[str, Any] | None = None) -> Dict[str, Any]:
        if self._nct is None and not self._is_gpu_control:
            self._ensure_hw_control()
        temp = self._resolve_temp(telemetry)
        critical = temp >= C.FAN_CRITICAL_TEMP
        pump_floor = C.FAN_PUMP_MIN_DUTY if is_pump_name(self.descriptor.name) else 0
        duty = compute_fan_duty(target, float(temp), is_critical=critical, min_floor=pump_floor)
        self._last_duty = duty
        rpm = self._estimate_rpm(duty)
        hw_info: Optional[Dict[str, Any]] = None
        hardware_ack = False
        if self._nct is not None and self._hw_index is not None:
            hw_info = self._nct.set_manual_duty(self._hw_index, duty)
            actual_duty = hw_info.get("duty", duty)
            hardware_ack = bool(hw_info.get("ack"))
            if hw_info.get("rpm") is not None:
                rpm = int(hw_info["rpm"])
        elif self._is_gpu_control:
            hw_info = self._apply_gpu_duty(duty)
            if hw_info is not None:
                actual_duty = float(hw_info.get("duty", duty))
                hardware_ack = bool(hw_info.get("ack"))
            else:
                actual_duty = duty
        else:
            actual_duty = duty
        entry: Dict[str, Any] = {
            "device": self.descriptor.id,
            "name": self.descriptor.name,
            "control_id": self.control_id,
            "sensor_id": self.sensor_id,
            "channel": self.channel,
            "updated": time.time(),
            "strategy": target["strategy"],
            "temperature": temp,
            "temp_source": self.temp_source,
            "target_duty": duty,
            "hardware_duty": actual_duty,
            "hardware_controlled": self.hardware_controlled,
            "mode": self.mode,
            "rpm": rpm,
            "critical": critical,
            "curve": target["curve"],
            "stop_temp": target["stop_temp"],
            "hysteresis": target["hysteresis"],
            "min_duty": target["min_duty"],
        }
        if len(self.channels) > 1:
            entry["channels"] = {ch: duty for ch in self.channels}
        self._update_bridge(entry)
        return {
            **target,
            "computed_duty": duty,
            "hardware_duty": actual_duty,
            "hardware_controlled": self.hardware_controlled,
            "hardware_ack": hardware_ack,
            "temperature": temp,
            "temp_source": self.temp_source,
            "control_id": self.control_id,
            "channel": self.channel,
            "rpm": rpm,
        }

    def readback(self, category, target: Dict[str, Any]) -> Dict[str, Any]:
        if self._nct is not None and self._hw_index is not None:
            try:
                mode = self._nct.read_mode(self._hw_index)
                pwm = self._nct.read_pwm(self._hw_index)
                ack = (mode == 0 and pwm is not None
                       and abs(float(pwm) - float(self._last_duty)) <= 3.0)
            except Exception:  # noqa: BLE001
                mode, pwm, ack = None, None, False
            return {
                **target,
                "bridge_ack": ack,
                "hardware_ack": ack,
                "hardware_duty": pwm,
                "hardware_mode": mode,
                "computed_duty": self._last_duty,
                "control_id": self.control_id,
                "channel": self.channel,
            }
        if self._is_gpu_control and self.hardware_controlled:
            ack = bool(self._last_ack)
            return {
                **target,
                "bridge_ack": ack,
                "hardware_ack": ack,
                "computed_duty": self._last_duty,
                "control_id": self.control_id,
                "channel": self.channel,
            }
        saved = self._read_bridge()
        controls = saved.get("controls") if isinstance(saved.get("controls"), dict) else {}
        entry = controls.get(self.control_id) if isinstance(controls, dict) else None
        if not isinstance(entry, dict):
            # 兼容旧版单设备顶层结构
            if saved.get("device") == self.descriptor.id:
                entry = saved
            else:
                entry = {}
        return {
            **target,
            "bridge_ack": entry.get("device") == self.descriptor.id,
            "computed_duty": entry.get("target_duty"),
            "control_id": self.control_id,
            "channel": self.channel,
        }


ADAPTER_CLASS = FanControllerAdapter
