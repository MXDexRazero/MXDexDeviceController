"""交互式统一控制台界面（TUI）。"""
from __future__ import annotations

import os
import sys
from typing import Any, Callable, Dict, List, Optional

from .. import constants as C
from ..core import DeviceManager
from .formatting import table

def _enable_windows_vt() -> bool:
    """为当前 Windows 控制台启用 ANSI 转义序列（VT）支持；不支持时返回 False。"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes as W
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetStdHandle.argtypes = [W.DWORD]
        kernel32.GetStdHandle.restype = W.HANDLE
        kernel32.GetConsoleMode.argtypes = [W.HANDLE, ctypes.POINTER(W.DWORD)]
        kernel32.GetConsoleMode.restype = W.BOOL
        kernel32.SetConsoleMode.argtypes = [W.HANDLE, W.DWORD]
        kernel32.SetConsoleMode.restype = W.BOOL
        handle = kernel32.GetStdHandle(0xFFFFFFF5)  # STD_OUTPUT_HANDLE (-11)
        invalid = ctypes.c_void_p(-1).value
        if not handle or handle == invalid:
            return False
        mode = W.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        enable_vt = 0x0004  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        if mode.value & enable_vt:
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | enable_vt))
    except Exception:  # noqa: BLE001
        return False


def _color_supported() -> bool:
    if os.name != "nt" or not sys.stdout.isatty():
        return False
    if os.environ.get("NO_COLOR"):
        return False
    if str(os.environ.get("TERM", "")).strip().lower() == "dumb":
        return False
    return _enable_windows_vt()


USE_COLOR = _color_supported()


def _c(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if USE_COLOR else text


def _title(text: str) -> None:
    print("\n" + "=" * 78)
    print(_c(f"  {text}", "1;36"))
    print("=" * 78)


def _prompt(label: str, default: Any = None, validator: Optional[Callable[[str], Any]] = None) -> Any:
    suffix = f" [{default}]" if default is not None else ""
    while True:
        try:
            raw = input(f"  {label}{suffix}: ").strip()
        except (EOFError, KeyboardInterrupt):
            raise SystemExit(0)
        if not raw:
            if default is not None:
                return default
            print("  " + _c("请输入值", "33"))
            continue
        try:
            return validator(raw) if validator else raw
        except Exception as exc:  # noqa: BLE001
            print("  " + _c(f"输入无效: {exc}", "31"))


def _int(lo: int, hi: int) -> Callable[[str], int]:
    def check(s: str) -> int:
        v = int(s)
        if not lo <= v <= hi:
            raise ValueError(f"范围 {lo}..{hi}")
        return v
    return check


def _choice(values: List[str]) -> Callable[[str], str]:
    def check(s: str) -> str:
        v = s.lower()
        if v not in values:
            raise ValueError(f"可选: {', '.join(values)}")
        return v
    return check


def _rgb_mode_choice(s: str) -> str:
    return C.rgb_mode_value(s)


def _direction_choice(s: str) -> str:
    return C.direction_value(s)


def _curve(s: str) -> List[List[int]]:
    pts = [[int(p.split(":")[0]), int(p.split(":")[1])] for p in s.split(",")]
    if len(pts) < 2:
        raise ValueError("至少 2 个温度:占空比 点")
    return pts


def _rotation(s: str) -> int:
    v = int(s)
    if v not in C.LCD_ROTATIONS:
        raise ValueError(f"旋转角度必须为 {C.LCD_ROTATIONS}")
    return v


def _pick_device(mgr: DeviceManager, category: C.Category) -> Optional[str]:
    items = mgr.list_devices(category)
    if not items:
        print("  " + _c("该类别暂无设备", "33"))
        return None
    rows = [[str(i), st.descriptor.id, st.descriptor.name, st.mode,
             "YES" if st.online else "NO"] for i, st in enumerate(items, 1)]
    for line in table(["#", "ID", "名称", "模式", "在线"], rows):
        print("  " + line)
    print("  0   * 全部设备（整机同步）")
    sel = _prompt("选择设备编号", 0, _int(0, len(items)))
    return None if sel == 0 else items[sel - 1].descriptor.id


def _dashboard(mgr: DeviceManager) -> None:
    _title("整机状态总览")
    tele = mgr.refresh()
    s = mgr.summary()
    print(f"  在线设备: {s['online']}/{s['devices']}  |  "
          f"CPU {tele.get('cpu_temp', '--')}°C  |  风扇 {tele.get('fan_rpm', '--')} RPM  |  "
          f"执行模式: {', '.join(s['modes'])}")
    rows = []
    for st in mgr.statuses.values():
        cat = st.descriptor.category.value
        t = st.target
        if cat == "rgb":
            brief = f"{C.rgb_mode_label(t.get('mode'))} {t.get('color')} {t.get('brightness')}%"
        elif cat == "fan":
            brief = (f"{t.get('strategy')} -> {st.actual.get('computed_duty', '--')}% "
                     f"@{st.actual.get('channel') or st.descriptor.options.get('channel', '')}")
        elif cat == "gpu":
            a = st.actual or {}
            status = ("待确认" if a.get("pending") else ("已应用" if a.get("applied") else "未应用"))
            brief = (f"{status} 核心{t.get('core_offset', 0):+d} 显存{t.get('mem_offset', 0):+d}MHz "
                     f"功耗{t.get('power_limit', 100)}% 温度≤{t.get('temp_limit', '--')}°C 风扇{t.get('fan_mode', 'auto')}")
        else:
            brief = f"{t.get('content')} {t.get('brightness')}% {t.get('fps')}fps"
        rows.append([st.descriptor.id, cat, st.descriptor.name,
                     "YES" if mgr.is_controllable(st.descriptor.id) else "NO",
                     mgr.online_summary(st), st.mode, brief])
    for line in table(["ID", "类别", "名称", "可控制", "在线状态", "模式", "当前配置"], rows):
        print("  " + line)
    print("  最近事件:")
    for item in list(mgr.logs)[-6:]:
        repeat = f" ×{item['repeat']}" if item.get("repeat", 1) > 1 else ""
        print(f"    [{item['time']}] {item['level']:<5} [{item.get('category', 'system'):<7}] "
              f"{item['device']:<20} {item['message']}{repeat}")


def _rgb_menu(mgr: DeviceManager) -> None:
    _title("整机 RGB 灯光控制")
    dev_id = _pick_device(mgr, C.Category.RGB)
    if dev_id is None and not mgr.list_devices(C.Category.RGB):
        return
    cur = mgr.get(dev_id).target if dev_id else mgr.list_devices(C.Category.RGB)[0].target
    params: Dict[str, Any] = {
        "mode": C.rgb_mode_value(_prompt(
            "灯效模式（" + " / ".join(C.RGB_MODE_LABELS.values()) + "，可填中文或英文）",
            C.rgb_mode_label(cur.get("mode", "static")), _rgb_mode_choice)),
        "color": _prompt("颜色 #RRGGBB", cur.get("color", "#FFFFFF")),
        "brightness": _prompt(f"亮度 {C.RGB_BRIGHTNESS_MIN}..{C.RGB_BRIGHTNESS_MAX}%",
                              cur.get("brightness", 100), _int(C.RGB_BRIGHTNESS_MIN, C.RGB_BRIGHTNESS_MAX)),
        "speed": _prompt(f"速度 {C.RGB_SPEED_MIN}..{C.RGB_SPEED_MAX}",
                         cur.get("speed", 5), _int(C.RGB_SPEED_MIN, C.RGB_SPEED_MAX)),
        "direction": C.direction_value(_prompt(
            "方向（正向 / 反向，可填中文或英文）",
            C.direction_label(cur.get("direction", "forward")), _direction_choice)),
        "led_count": _prompt(f"灯珠数 {C.RGB_LED_COUNT_MIN}..{C.RGB_LED_COUNT_MAX}",
                             cur.get("led_count", 1), _int(C.RGB_LED_COUNT_MIN, C.RGB_LED_COUNT_MAX)),
    }
    try:
        if dev_id:
            st = mgr.set_rgb(dev_id, **params)
            print("  " + _c(f"[OK] 已下发到 {st.descriptor.name} ({st.mode})", "32"))
        else:
            ids = mgr.sync_rgb_all(**params)
            print("  " + _c(f"[OK] 整机同步完成，共 {len(ids)} 个设备", "32"))
        print(f"  回读: {mgr.get(dev_id).actual if dev_id else '已同步'}")
    except Exception as exc:  # noqa: BLE001
        print("  " + _c(f"[ERROR] {exc}", "31"))


def _fan_menu(mgr: DeviceManager) -> None:
    _title("风扇控制器控制")
    dev_id = _pick_device(mgr, C.Category.FAN)
    if dev_id is None and not mgr.list_devices(C.Category.FAN):
        return
    cur = mgr.get(dev_id).target if dev_id else mgr.list_devices(C.Category.FAN)[0].target
    default_curve = ",".join(f"{t}:{d}" for t, d in cur.get("curve", C.FAN_CURVES["balanced"]))
    params: Dict[str, Any] = {
        "strategy": _prompt("运行策略 " + str([s.value for s in C.FanStrategy]),
                            cur.get("strategy", "balanced"), _choice([s.value for s in C.FanStrategy])),
        "duty": _prompt(f"手动占空比 {C.FAN_DUTY_MIN}..{C.FAN_DUTY_MAX}%",
                        cur.get("duty", 50), _int(C.FAN_DUTY_MIN, C.FAN_DUTY_MAX)),
        "curve": _prompt("温度:占空比 曲线 (逗号分隔)", default_curve, _curve),
        "stop_temp": _prompt(f"停转温度 {C.FAN_STOP_TEMP_MIN}..{C.FAN_STOP_TEMP_MAX}°C (0=禁用)",
                             cur.get("stop_temp", 0), _int(C.FAN_STOP_TEMP_MIN, C.FAN_STOP_TEMP_MAX)),
        "hysteresis": _prompt(f"停转滞回 {C.FAN_HYSTERESIS_MIN}..{C.FAN_HYSTERESIS_MAX}°C",
                              cur.get("hysteresis", 3), _int(C.FAN_HYSTERESIS_MIN, C.FAN_HYSTERESIS_MAX)),
        "min_duty": _prompt(f"最低占空比 {C.FAN_MIN_DUTY_MIN}..{C.FAN_MIN_DUTY_MAX}%",
                            cur.get("min_duty", 20), _int(C.FAN_MIN_DUTY_MIN, C.FAN_MIN_DUTY_MAX)),
    }
    try:
        targets = [dev_id] if dev_id else mgr.fan_group_ids()
        for tid in targets:
            st = mgr.set_fan(tid, **params)
            print("  " + _c(f"[OK] {st.descriptor.name} [{st.actual.get('channel') or st.actual.get('control_id') or ''}]: "
                            f"策略={st.target['strategy']} "
                            f"当前计算占空比={st.actual.get('computed_duty')}% "
                            f"(温度={st.actual.get('temperature')}°C, 源={st.actual.get('temp_source', 'cpu')})", "32"))
    except Exception as exc:  # noqa: BLE001
        print("  " + _c(f"[ERROR] {exc}", "31"))


def _lcd_menu(mgr: DeviceManager) -> None:
    _title("整机水冷显示屏控制")
    dev_id = _pick_device(mgr, C.Category.LCD)
    if dev_id is None and not mgr.list_devices(C.Category.LCD):
        return
    cur = mgr.get(dev_id).target if dev_id else mgr.list_devices(C.Category.LCD)[0].target
    params: Dict[str, Any] = {
        "content": _prompt("显示内容 " + str([c.value for c in C.LCDContent]),
                           cur.get("content", "clock"), _choice([c.value for c in C.LCDContent])),
        "text": _prompt(f"自定义文本 (≤{C.LCD_TEXT_MAX_LEN} 字符)", cur.get("text", "MXDex")),
        "brightness": _prompt(f"亮度 {C.LCD_BRIGHTNESS_MIN}..{C.LCD_BRIGHTNESS_MAX}%",
                              cur.get("brightness", 60), _int(C.LCD_BRIGHTNESS_MIN, C.LCD_BRIGHTNESS_MAX)),
        "fps": _prompt(f"刷新率 {C.LCD_FPS_MIN}..{C.LCD_FPS_MAX}",
                       cur.get("fps", 10), _int(C.LCD_FPS_MIN, C.LCD_FPS_MAX)),
        "rotation": _prompt(f"旋转 {C.LCD_ROTATIONS}", cur.get("rotation", 0), _rotation),
        "timeout": _prompt(f"自动熄屏 {C.LCD_TIMEOUT_MIN}..{C.LCD_TIMEOUT_MAX} 分钟 (0=常亮)",
                           cur.get("timeout", 0), _int(C.LCD_TIMEOUT_MIN, C.LCD_TIMEOUT_MAX)),
        "theme_color": _prompt("主题色 #RRGGBB", cur.get("theme_color", "#00E5FF")),
        "gauge": _prompt(f"仪表值 {C.LCD_GAUGE_MIN}..{C.LCD_GAUGE_MAX}%",
                         cur.get("gauge", 50), _int(C.LCD_GAUGE_MIN, C.LCD_GAUGE_MAX)),
        "gauge_source": _prompt("仪表数据源 " + str([g.value for g in C.LCDGaugeSource]),
                                cur.get("gauge_source", "manual"),
                                _choice([g.value for g in C.LCDGaugeSource])),
        "media_path": _prompt("素材文件路径 (图片/GIF/视频，留空清除)", cur.get("media_path", "")),
        "resolution": _prompt("分辨率档位 " + str(list(C.LCD_RESOLUTIONS)),
                              cur.get("resolution", "warframe_320"), _choice(list(C.LCD_RESOLUTIONS))),
        "pixel_order": _prompt("RGB565 字节序 rgb565_le/rgb565_be",
                               cur.get("pixel_order", "rgb565_le"),
                               _choice(["rgb565_le", "rgb565_be"])),
        "invert_rgb565": _prompt("反转 RGB565 色序 (y/n)", "y" if cur.get("invert_rgb565") else "n",
                                 lambda s: s.lower() in ("y", "yes", "1", "true")),
    }
    try:
        targets = [dev_id] if dev_id else [s.descriptor.id for s in mgr.list_devices(C.Category.LCD)]
        for tid in targets:
            st = mgr.set_lcd(tid, **params)
            w = st.actual.get("width") or C.LCD_RESOLUTIONS[params["resolution"]][0]
            h = st.actual.get("height") or C.LCD_RESOLUTIONS[params["resolution"]][1]
            print("  " + _c(f"[OK] {st.descriptor.name}: {params['content']} "
                            f"已下发 {w}x{h} 实时帧流 ({st.mode})", "32"))
    except Exception as exc:  # noqa: BLE001
        print("  " + _c(f"[ERROR] {exc}", "31"))


def _gpu_menu(mgr: DeviceManager) -> None:
    _title("GPU 超频调校（核心/显存偏移 · 功耗 · 温度上限 · 风扇）")
    items = mgr.list_devices(C.Category.GPU)
    if not items:
        print("  " + _c("未检测到 GPU 超频设备", "33"))
        return
    st = items[0]
    cur = st.target or {}
    state = (mgr.gpu_state() or {}).get("state") or {}
    print(f"  GPU: {state.get('gpu_name', '--')} · 当前核心 {state.get('core_clock', '--')} MHz / "
          f"显存 {state.get('mem_clock', '--')} MHz / {state.get('temp_c', '--')}°C / "
          f"{state.get('power_w', '--')}W / 风扇 {state.get('fan_speed', '--')}%")
    print("  1. 应用超频设置   2. 确认保留   3. 恢复默认设置   0. 返回")
    sel = _prompt("请选择操作", "1", _choice(["1", "2", "3", "0"]))
    if sel == "0":
        return
    try:
        if sel == "2":
            mgr.confirm_gpu(st.descriptor.id)
            print("  " + _c("[OK] 已确认保留当前超频设置", "32"))
            return
        if sel == "3":
            mgr.reset_gpu(st.descriptor.id)
            print("  " + _c("[OK] 已恢复默认设置（频率偏移归零 / 默认功耗与温度 / 自动风扇）", "32"))
            return
        default_curve = ",".join(f"{t}:{s}" for t, s in (cur.get("fan_curve") or C.GPU_OC_FAN_CURVE_DEFAULT))
        params: Dict[str, Any] = {
            "core_offset": _prompt(
                f"核心频率偏移 {C.GPU_OC_CORE_OFFSET_MIN}..{C.GPU_OC_CORE_OFFSET_MAX} MHz",
                cur.get("core_offset", 0), _int(C.GPU_OC_CORE_OFFSET_MIN, C.GPU_OC_CORE_OFFSET_MAX)),
            "mem_offset": _prompt(
                f"显存频率偏移 {C.GPU_OC_MEM_OFFSET_MIN}..{C.GPU_OC_MEM_OFFSET_MAX} MHz",
                cur.get("mem_offset", 0), _int(C.GPU_OC_MEM_OFFSET_MIN, C.GPU_OC_MEM_OFFSET_MAX)),
            "voltage": _prompt(
                f"电压百分比 {C.GPU_OC_VOLTAGE_MIN}..{C.GPU_OC_VOLTAGE_MAX}% (100=默认)",
                cur.get("voltage", C.GPU_OC_VOLTAGE_DEFAULT),
                _int(C.GPU_OC_VOLTAGE_MIN, C.GPU_OC_VOLTAGE_MAX)),
            "power_limit": _prompt(
                f"功耗上限 {C.GPU_OC_POWER_MIN}..{C.GPU_OC_POWER_MAX}% (相对默认 TDP)",
                cur.get("power_limit", C.GPU_OC_POWER_DEFAULT),
                _int(C.GPU_OC_POWER_MIN, C.GPU_OC_POWER_MAX)),
            "temp_limit": _prompt(
                f"核心温度上限 {C.GPU_OC_TEMP_MIN}..{C.GPU_OC_TEMP_MAX}°C",
                cur.get("temp_limit", C.GPU_OC_TEMP_DEFAULT),
                _int(C.GPU_OC_TEMP_MIN, C.GPU_OC_TEMP_MAX)),
            "safety_seconds": _prompt(
                f"安全时间 {C.GPU_OC_SAFETY_MIN}..{C.GPU_OC_SAFETY_MAX} 秒 (0=关闭自动回滚)",
                cur.get("safety_seconds", C.GPU_OC_SAFETY_DEFAULT),
                _int(C.GPU_OC_SAFETY_MIN, C.GPU_OC_SAFETY_MAX)),
            "fan_mode": _prompt("风扇模式 " + str(list(C.GPU_OC_FAN_MODES)),
                                cur.get("fan_mode", "auto"), _choice(list(C.GPU_OC_FAN_MODES))),
            "fan_speed": _prompt(
                f"手动风扇转速 {C.GPU_OC_FAN_SPEED_MIN}..{C.GPU_OC_FAN_SPEED_MAX}%",
                cur.get("fan_speed", C.GPU_OC_FAN_SPEED_DEFAULT),
                _int(C.GPU_OC_FAN_SPEED_MIN, C.GPU_OC_FAN_SPEED_MAX)),
            "fan_stop": _prompt("风扇停转 (y/n)", "y" if cur.get("fan_stop") else "n",
                                lambda s: s.lower() in ("y", "yes", "1", "true")),
            "fan_curve": _prompt("风扇温控曲线 温度:转速 (逗号分隔)", default_curve, _curve),
        }
        st = mgr.set_gpu(st.descriptor.id, **params)
        a = st.actual or {}
        print("  " + _c(f"[OK] 已应用：核心 {a.get('core_clock', '--')} MHz / "
                        f"显存 {a.get('mem_clock', '--')} MHz / 功耗 {a.get('power_limit_w', '--')}W / "
                        f"温度上限 {a.get('temp_limit', '--')}°C / 风扇 {a.get('fan_speed', '--')}%", "32"))
        if a.get("pending"):
            print(f"  安全时间 {params['safety_seconds']} 秒内请再次进入本菜单选择「确认保留」，"
                  f"否则将自动恢复默认设置")
    except Exception as exc:  # noqa: BLE001
        print("  " + _c(f"[ERROR] {exc}", "31"))


def _preset_menu(mgr: DeviceManager) -> None:
    _title("场景预设")
    for name, p in C.PRESETS.items():
        print(f"  {name:<14} {p['description']}")
    name = _prompt("选择预设", "balanced", _choice(list(C.PRESETS)))
    try:
        changed = mgr.apply_preset(name)
        print("  " + _c(f"[OK] 已应用 [{name}]，影响 {len(changed)} 个设备", "32"))
    except Exception as exc:  # noqa: BLE001
        print("  " + _c(f"[ERROR] {exc}", "31"))


def _monitor_view(mgr: DeviceManager) -> None:
    _title("实时监测 (Ctrl+C 返回菜单)")
    mgr.monitor(1.0, callback=lambda tele: print(
        f"  {time_stamp()} | CPU {tele.get('cpu_temp', '--')}°C | "
        f"风扇 {tele.get('fan_rpm', '--')} RPM | 在线 {mgr.summary()['online']}/{mgr.summary()['devices']}"
    ))


def time_stamp() -> str:
    import time
    return time.strftime("%H:%M:%S")


def _battery_view(mgr: DeviceManager) -> None:
    _title("无线设备电池电量")
    from .. import battery
    from .cli import _battery_rows, _print_battery_details
    snap = battery.snapshot(force=True)
    rows = _battery_rows(snap)
    for line in table(["ID", "设备", "状态", "电量", "充电", "连接方式", "读数时间"], rows):
        print("  " + line)
    _print_battery_details(snap, prefix="  ")


def _device_menu(mgr: DeviceManager) -> None:
    while True:
        _title("设备管理")
        mgr.refresh()
        print("  已注册适配器: " + ", ".join(sorted(__import__("devices.adapters", fromlist=["available"]).available())))
        print(f"  配置清单: {mgr.config_path}")
        print(f"  设备支持列表: {mgr.support_path}")
        print(f"  管理状态文件: {mgr.overrides_path}")
        rows = []
        for i, st in enumerate(mgr.statuses.values(), 1):
            rows.append([
                str(i), st.descriptor.id, st.descriptor.name,
                "YES" if mgr.is_controllable(st.descriptor.id) else "NO",
                mgr.online_summary(st), st.descriptor.category.value,
                "可删除" if not st.online else "在线",
                mgr.default_name(st.descriptor.id),
            ])
        for line in table(["#", "ID", "名称", "可控制", "在线状态", "类别", "删除", "默认名称"], rows):
            print("  " + line)
        print("\n  1. 切换设备可控制状态   2. 修改设备名   3. 重置设备名")
        print("  4. 查看设备支持列表     5. 查看事件日志  6. 删除离线设备  0. 返回上级菜单")
        sel = _prompt("请选择操作", "0", _choice(["1", "2", "3", "4", "5", "6", "0"]))
        if sel == "0":
            return
        if sel == "4":
            print(f"  设备支持列表（独立文件 {mgr.support_path}，共 {len(mgr.supported_devices())} 项）:")
            rows = [[
                item.get("support_id", ""), item.get("name", ""), item.get("category", ""),
                item.get("adapter", ""), item.get("connection", ""),
                "/".join(item.get("capabilities") or []),
            ] for item in mgr.supported_devices()]
            for line in table(["support_id", "名称", "类别", "适配器", "连接方式", "能力"], rows):
                print("  " + line)
            continue
        if sel == "5":
            print("\n  最近 20 条事件:")
            for item in list(mgr.logs)[-20:]:
                repeat = f" ×{item['repeat']}" if item.get("repeat", 1) > 1 else ""
                print(f"    [{item['time']}] {item['level']:<5} [{item.get('category', 'system'):<7}] "
                      f"{item['device']:<20} {item['message']}{repeat}")
            continue
        if sel == "6":
            offline = [st for st in mgr.statuses.values() if not st.online]
            if not offline:
                print("  " + _c("暂无已确认离线的设备（只有完全离线的设备才能删除）", "33"))
                continue
            rows = [[str(i), st.descriptor.id, st.descriptor.name, mgr.online_summary(st)]
                    for i, st in enumerate(offline, 1)]
            for line in table(["#", "ID", "名称", "在线状态"], rows):
                print("  " + line)
            print("  0   取消")
            try:
                pick = _prompt("选择要删除的离线设备编号", 0, _int(0, len(offline)))
                if pick == 0:
                    continue
                st = mgr.delete_device(offline[pick - 1].descriptor.id)
                print("  " + _c(f"[OK] 已删除离线设备: {st.descriptor.name} ({st.descriptor.id})", "32"))
            except Exception as exc:  # noqa: BLE001
                print("  " + _c(f"[ERROR] {exc}", "31"))
            continue
        items = list(mgr.statuses.values())
        if not items:
            print("  " + _c("暂无设备", "33"))
            continue
        try:
            idx = _prompt("选择设备编号", 1, _int(1, len(items)))
            dev_id = items[idx - 1].descriptor.id
            if sel == "1":
                cur = mgr.is_controllable(dev_id)
                raw = _prompt(f"是否允许控制 (y/n)", "y" if cur else "n",
                              lambda s: s.lower() in ("y", "yes", "1", "true", "n", "no", "0", "false"))
                allow = raw in ("y", "yes", "1", "true")
                st = mgr.set_controllable(dev_id, allow)
                print("  " + _c(f"[OK] {st.descriptor.name}: {'允许控制' if allow else '禁止控制'}", "32"))
            elif sel == "2":
                name = _prompt("新设备名", items[idx - 1].descriptor.name)
                st = mgr.rename_device(dev_id, name)
                print("  " + _c(f"[OK] 设备名已修改为: {st.descriptor.name}", "32"))
            elif sel == "3":
                st = mgr.reset_device_name(dev_id)
                print("  " + _c(f"[OK] 设备名已重置为: {st.descriptor.name}", "32"))
        except Exception as exc:  # noqa: BLE001
            print("  " + _c(f"[ERROR] {exc}", "31"))


def run_console(mgr: DeviceManager) -> int:
    print(_c(f"  {C.APP_NAME} v{C.APP_VERSION}  |  整机灯光 · 风扇 · 水冷显示屏统一控制", "1;36"))
    print("  目标平台: Windows 10/11 x64   交互形式: 控制台交互菜单 / CLI 子命令")
    menu = [
        ("1", "整机状态总览", lambda: _dashboard(mgr)),
        ("2", "RGB 灯光控制（单设备 / 整机同步）", lambda: _rgb_menu(mgr)),
        ("3", "风扇控制（策略 / 曲线 / 占空比）", lambda: _fan_menu(mgr)),
        ("4", "水冷显示屏控制（内容 / 亮度 / 参数）", lambda: _lcd_menu(mgr)),
        ("g", "GPU 超频调校（核心/显存/功耗/温度/风扇）", lambda: _gpu_menu(mgr)),
        ("5", "场景预设一键切换", lambda: _preset_menu(mgr)),
        ("6", "实时监测与状态反馈", lambda: _monitor_view(mgr)),
        ("7", "设备管理与事件日志", lambda: _device_menu(mgr)),
        ("8", "查看参数范围", lambda: from_cli_ranges()),
        ("9", "无线设备电池电量", lambda: _battery_view(mgr)),
    ]
    while True:
        print("\n" + "-" * 78)
        for key, label, _ in menu:
            print(f"  {key}. {label}")
        print("  0. 退出")
        print("-" * 78)
        sel = _prompt("请选择功能", "1", _choice([k for k, _, _ in menu] + ["0"]))
        if sel == "0":
            print("  已退出 MXDexDeviceController。")
            return 0
        for key, _, action in menu:
            if key == sel:
                try:
                    action()
                except Exception as exc:  # noqa: BLE001
                    print("  " + _c(f"[ERROR] {exc}", "31"))
                break


def from_cli_ranges() -> None:
    from .cli import _print_ranges
    _print_ranges()
