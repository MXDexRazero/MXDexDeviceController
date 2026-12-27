"""主板 Nuvoton NCT6799D 风扇 PWM 硬件控制（inpoutx64 端口 I/O）。

FanControl 关闭后桥接文件不会被任何程序消费，因此这里直接访问 SuperIO
HWM 寄存器实现真实调速：
- SuperIO 配置口 0x2E/0x4E 探测 LDN 0x0B 的 HWM I/O 基址（本机 0x290）；
- HWM 寄存器通过 base+5（索引）/ base+6（数据）按 16 位 bank 地址读写；
- 对 NCT6798D/NCT6799D：模式寄存器写 0x00 进入手动，PWM 命令寄存器写入
  0..255（占空比 0..100%），并可从 PWM 输出寄存器与 13-bit 计数寄存器回读
  实际占空比与转速；
- 首次控制某通道前记录 BIOS 原始模式/命令字节并持久化到
  runtime/fan_hw_defaults.json，退出或断开时恢复，避免把风扇永久留在手动模式。

GPU 风扇写入需要管理员权限，由 gpu_oc 提权助手承担（非提权时保持桥接输出）。
"""
from __future__ import annotations

import atexit
import ctypes
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

IS_WIN = sys.platform == "win32"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULTS_FILE = PROJECT_ROOT / "runtime" / "fan_hw_defaults.json"

INPOUT_CANDIDATES = (
    PROJECT_ROOT / "inpoutx64.dll",
    Path(r"C:\Program Files\iGameCenter\inpoutx64.dll"),
    Path(r"C:\Program Files (x86)\iGameCenter\inpoutx64.dll"),
    Path(r"C:\Windows\System32\inpoutx64.dll"),
    Path(r"C:\Windows\inpoutx64.dll"),
)

NUVOTON_VENDOR_ID = 0x5CA3
SUPPORTED_CHIPS = {0xD802: "NCT6799D"}
BANK_SELECT_REGISTER = 0x4E
ADDRESS_REGISTER_OFFSET = 5
DATA_REGISTER_OFFSET = 6

MODE_REGISTERS = (0x102, 0x202, 0x302, 0x802, 0x902, 0xA02, 0xB02)
CMD_REGISTERS = (0x109, 0x209, 0x309, 0x809, 0x909, 0xA09, 0xB09)
OUT_REGISTERS = (0x001, 0x003, 0x011, 0x013, 0x015, 0xA09, 0xB09)
FAN_COUNT_REGISTERS = (0x4B0, 0x4B2, 0x4B4, 0x4B6, 0x4B8, 0x4BA, 0x4CC)


class InpoutIO:
    """通过已安装的 inpoutx64.dll 做端口读写（无需提权，驱动已由 iGameCenter 安装运行）。"""

    def __init__(self, dll_path: Optional[str | Path] = None):
        if not IS_WIN:
            raise OSError("端口 I/O 仅支持 Windows")
        candidates = [Path(dll_path)] if dll_path else []
        if not dll_path:
            try:
                from . import preferences
                configured = preferences.dependency_path("inpoutx64")
                if configured:
                    candidates.append(Path(configured))
            except Exception:  # noqa: BLE001
                pass
        candidates.extend(INPOUT_CANDIDATES)
        last_exc: Optional[Exception] = None
        lib = None
        for path in candidates:
            if not path or not Path(path).is_file():
                continue
            try:
                lib = ctypes.WinDLL(str(path))
                break
            except OSError as exc:  # noqa: PERF203
                last_exc = exc
        if lib is None:
            raise OSError(f"未找到可用的 inpoutx64.dll（{last_exc or '未安装'}）")
        self._lib = lib
        self._lib.Inp32.argtypes = [ctypes.c_short]
        self._lib.Inp32.restype = ctypes.c_ubyte
        self._lib.Out32.argtypes = [ctypes.c_short, ctypes.c_ubyte]
        self._lib.Out32.restype = ctypes.c_ubyte

    def inp(self, port: int) -> int:
        return int(self._lib.Inp32(int(port) & 0xFFFF))

    def out(self, port: int, value: int) -> None:
        self._lib.Out32(int(port) & 0xFFFF, int(value) & 0xFF)


class NuvotonFanControl:
    """Nuvoton NCT6798D/NCT6799D 硬件监控通道控制。"""

    def __init__(self, io: Optional[Any] = None, defaults_file: Optional[str | Path] = None):
        self._io = io
        self._defaults_file = Path(defaults_file) if defaults_file else DEFAULTS_FILE
        self._lock = threading.RLock()
        self._temp_lock = threading.Lock()
        self._temp_cache = {"at": 0.0, "value": None}
        self.base: Optional[int] = None
        self.chip_id: Optional[int] = None
        self.chip_name = ""
        self._saved: Dict[int, tuple] = {}
        self._persisted: Dict[str, tuple] = {}
        self._load_persisted()
        if self._io is not None:
            self._detect()
        else:
            try:
                self._io = InpoutIO()
                self._detect()
            except Exception:  # noqa: BLE001
                self._io = None

    # ---- 持久化原始 BIOS 模式 ----
    def _load_persisted(self) -> None:
        try:
            data = json.loads(self._defaults_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for key, value in data.items():
            if isinstance(value, dict) and value.get("mode") is not None and value.get("cmd") is not None:
                self._persisted[str(key)] = (int(value["mode"]), int(value["cmd"]))

    def _save_persisted(self) -> None:
        try:
            # 只持久化当前芯片基址对应的通道，避免不同主板混用
            if not self.base:
                return
            prefix = f"{self.base:04x}:"
            payload = {
                k: {"mode": v[0], "cmd": v[1]}
                for k, v in self._persisted.items()
                if k.startswith(prefix)
            }
            if not payload:
                try:
                    self._defaults_file.unlink()
                except OSError:
                    pass
                return
            self._defaults_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._defaults_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._defaults_file)
        except OSError:
            pass

    def _default_key(self, index: int) -> str:
        return f"{self.base or 0:04x}:{index}"

    # ---- SuperIO / HWM 寄存器访问 ----
    def _sio_read(self, cfg: int, reg: int) -> int:
        self._io.out(cfg, reg)
        return self._io.inp(cfg + 1)

    def _sio_write(self, cfg: int, reg: int, value: int) -> None:
        self._io.out(cfg, reg)
        self._io.out(cfg + 1, value & 0xFF)

    @staticmethod
    def _hwm_read_raw(io: Any, base: int, address: int) -> int:
        io.out(base + ADDRESS_REGISTER_OFFSET, BANK_SELECT_REGISTER)
        io.out(base + DATA_REGISTER_OFFSET, (address >> 8) & 0xFF)
        io.out(base + ADDRESS_REGISTER_OFFSET, address & 0xFF)
        return io.inp(base + DATA_REGISTER_OFFSET)

    def _detect(self) -> bool:
        if self._io is None:
            return False
        for cfg in (0x2E, 0x4E):
            base = 0
            chip_id = 0
            active = 0
            try:
                self._io.out(cfg, 0x87)
                self._io.out(cfg, 0x87)
                hi = self._sio_read(cfg, 0x20)
                lo = self._sio_read(cfg, 0x21)
                chip_id = (hi << 8) | lo
                self._sio_write(cfg, 0x07, 0x0B)
                active = self._sio_read(cfg, 0x30)
                b0 = self._sio_read(cfg, 0x60)
                b1 = self._sio_read(cfg, 0x61)
                base = (b0 << 8) | b1
            except Exception:  # noqa: BLE001
                base = 0
            finally:
                try:
                    self._io.out(cfg, 0xAA)
                except Exception:  # noqa: BLE001
                    pass
            if chip_id not in SUPPORTED_CHIPS or not (active & 0x01):
                continue
            if not (0x100 <= base <= 0xFFE):
                continue
            try:
                vendor = ((self._hwm_read_raw(self._io, base, 0x804F) << 8)
                          | self._hwm_read_raw(self._io, base, 0x004F))
            except Exception:  # noqa: BLE001
                continue
            if vendor != NUVOTON_VENDOR_ID:
                continue
            self.base = base
            self.chip_id = chip_id
            self.chip_name = SUPPORTED_CHIPS[chip_id]
            return True
        self.base = None
        self.chip_id = None
        self.chip_name = ""
        return False

    def available(self) -> bool:
        return bool(self._io is not None and self.base)

    def alive(self) -> bool:
        if not self.available():
            return False
        for _ in range(3):
            try:
                with self._lock:
                    vendor = ((self._read_byte(0x804F) << 8) | self._read_byte(0x004F))
                if vendor == NUVOTON_VENDOR_ID:
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _read_byte(self, address: int) -> int:
        with self._lock:
            return self._hwm_read_raw(self._io, self.base, address)

    def _write_byte(self, address: int, value: int) -> None:
        with self._lock:
            io = self._io
            base = self.base
            io.out(base + ADDRESS_REGISTER_OFFSET, BANK_SELECT_REGISTER)
            io.out(base + DATA_REGISTER_OFFSET, (address >> 8) & 0xFF)
            io.out(base + ADDRESS_REGISTER_OFFSET, address & 0xFF)
            io.out(base + DATA_REGISTER_OFFSET, value & 0xFF)

    # ---- 只读遥测 ----
    def _read_rpm_unlocked(self, index: int) -> Optional[int]:
        if not (0 <= index < len(FAN_COUNT_REGISTERS)):
            return None
        addr = FAN_COUNT_REGISTERS[index]
        high = self._read_byte(addr)
        low = self._read_byte(addr + 1)
        count = (high << 5) | (low & 0x1F)
        if count >= 0x1FFF:
            return 0
        if count < 0x15:
            return None
        return int(round(1.35e6 / count))

    def read_rpm(self, index: int) -> Optional[int]:
        if not self.available():
            return None
        with self._lock:
            try:
                return self._read_rpm_unlocked(index)
            except Exception:  # noqa: BLE001
                return None

    def read_pwm(self, index: int) -> Optional[float]:
        if not self.available() or not (0 <= index < len(OUT_REGISTERS)):
            return None
        with self._lock:
            try:
                value = self._read_byte(OUT_REGISTERS[index])
                return round(value / 2.55, 1)
            except Exception:  # noqa: BLE001
                return None

    def read_mode(self, index: int) -> Optional[int]:
        if not self.available() or not (0 <= index < len(MODE_REGISTERS)):
            return None
        with self._lock:
            try:
                return self._read_byte(MODE_REGISTERS[index])
            except Exception:  # noqa: BLE001
                return None

    def read_cpu_temp(self) -> Optional[float]:
        """读取 Nuvoton CPUTIN。

        NCT6799D 的 CPUTIN 主寄存器 0x075/0x076 在部分主板上悬空/漂移（会读到 2~6°C
        或 0xFF 负数），因此优先使用替代寄存器 0x491（有符号整数度，与
        LibreHardwareMonitor 的 CPUTIN 替代寄存器一致）；0x491 不可用时才退回
        0x075/0x076，并丢弃明显不合理的读数。
        """
        if not self.available():
            return None
        now = time.time()
        with self._temp_lock:
            if now - self._temp_cache["at"] < 0.6:
                return self._temp_cache["value"]
        value = None
        try:
            with self._lock:
                alt_raw = self._read_byte(0x491)
                raw = self._read_byte(0x075)
                half = (self._read_byte(0x076) >> 7) & 0x1
            alt = alt_raw - 256 if alt_raw > 127 else alt_raw
            if -40 <= alt <= 125 and alt != 0:
                value = round(float(alt), 1)
            else:
                primary = raw - 256 if raw > 127 else raw
                temp = primary + 0.5 * half
                # 悬空的主传感器常落在 0~6°C 之间，低于 10°C 视为无效
                if 10.0 <= temp <= 125.0:
                    value = round(float(temp), 1)
        except Exception:  # noqa: BLE001
            value = None
        with self._temp_lock:
            self._temp_cache.update({"at": now, "value": value})
        return value

    # ---- 手动 PWM 控制 ----
    def _save_default(self, index: int) -> None:
        if index in self._saved:
            return
        key = self._default_key(index)
        if key in self._persisted:
            self._saved[index] = self._persisted[key]
            return
        mode = self._read_byte(MODE_REGISTERS[index])
        cmd = self._read_byte(CMD_REGISTERS[index])
        self._saved[index] = (mode, cmd)
        self._persisted[key] = (mode, cmd)
        self._save_persisted()

    def set_manual_duty(self, index: int, duty: float) -> Dict[str, Any]:
        if not self.available():
            raise RuntimeError("Nuvoton 硬件监控不可用")
        if not (0 <= index < len(MODE_REGISTERS)):
            raise ValueError(f"风扇通道索引超出范围: {index}")
        duty = max(0.0, min(100.0, float(duty)))
        pwm = int(round(duty * 255.0 / 100.0))
        with self._lock:
            self._save_default(index)
            self._write_byte(MODE_REGISTERS[index], 0x00)
            self._write_byte(CMD_REGISTERS[index], pwm)
            mode_back = self._read_byte(MODE_REGISTERS[index])
            out_val = self._read_byte(OUT_REGISTERS[index])
            rpm = self._read_rpm_unlocked(index)
        return {
            "index": index,
            "mode": mode_back,
            "pwm_byte": out_val,
            "duty": round(out_val / 2.55, 1),
            "ack": mode_back == 0 and abs(out_val - pwm) <= 1,
            "rpm": rpm,
        }

    def restore(self, index: int) -> bool:
        """恢复该通道 BIOS 原始控制模式与命令值（仅恢复本进程接管过的通道）。"""
        if not self.available():
            return False
        with self._lock:
            saved = self._saved.pop(index, None)
            if saved is None:
                return False
            try:
                self._write_byte(MODE_REGISTERS[index], saved[0])
                self._write_byte(CMD_REGISTERS[index], saved[1])
            except Exception:  # noqa: BLE001
                return False
            self._persisted.pop(self._default_key(index), None)
            self._save_persisted()
            return True

    def restore_all(self) -> None:
        if not self.available():
            return
        with self._lock:
            for index in sorted(set(self._saved)):
                self.restore(index)


_NUVOTON_LOCK = threading.Lock()
_NUVOTON: Optional[NuvotonFanControl] = None
_NUVOTON_TRIED = False


def get_nuvoton() -> Optional[NuvotonFanControl]:
    """全局单例：探测一次 Nuvoton 芯片；不可用时返回 None。"""
    global _NUVOTON, _NUVOTON_TRIED
    with _NUVOTON_LOCK:
        if not _NUVOTON_TRIED:
            _NUVOTON_TRIED = True
            try:
                ctl = NuvotonFanControl()
                _NUVOTON = ctl if ctl.available() else None
            except Exception:  # noqa: BLE001
                _NUVOTON = None
        return _NUVOTON


def reset_nuvoton_cache() -> None:
    """测试用：清空单例缓存。"""
    global _NUVOTON, _NUVOTON_TRIED
    with _NUVOTON_LOCK:
        _NUVOTON = None
        _NUVOTON_TRIED = False


def read_cpu_temp() -> Optional[float]:
    ctl = get_nuvoton()
    if ctl is None:
        return None
    return ctl.read_cpu_temp()


def restore_all() -> None:
    """恢复所有已接管通道到 BIOS 默认控制。"""
    ctl = get_nuvoton()
    if ctl is not None:
        try:
            ctl.restore_all()
        except Exception:  # noqa: BLE001
            pass


atexit.register(restore_all)
