"""一次性子命令 CLI（便于脚本自动化与批处理）。"""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any, Dict, List

from .. import autostart, constants as C, elevation
from ..core import DeviceManager
from .formatting import table


def _parse_curve(text: str) -> List[List[int]]:
    try:
        return [[int(p.split(":")[0]), int(p.split(":")[1])] for p in text.split(",")]
    except Exception as exc:  # noqa: BLE001
        raise argparse.ArgumentTypeError(f"曲线格式应为 30:20,45:35,... : {exc}")


def _print_status(mgr: DeviceManager, as_json: bool = False) -> None:
    if as_json:
        out = {
            "summary": mgr.summary(),
            "overrides_file": str(mgr.overrides_path),
            "support_file": str(mgr.support_path),
            "devices": [
                {
                    "id": s.descriptor.id,
                    "name": s.descriptor.name,
                    "default_name": mgr.default_name(s.descriptor.id),
                    "custom_name": mgr.custom_name(s.descriptor.id),
                    "controllable": mgr.is_controllable(s.descriptor.id),
                    "category": s.descriptor.category.value,
                    "adapter": s.descriptor.adapter,
                    "online": s.online,
                    "online_summary": mgr.online_summary(s),
                    **mgr.device_detail(s),
                    "mode": s.mode,
                    "target": s.target,
                    "actual": s.actual,
                    "telemetry": s.telemetry,
                    "error": s.last_error,
                }
                for s in mgr.statuses.values()
            ],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return
    s = mgr.summary()
    oc = s.get("online_by_category", s["by_category"])
    print(f"设备总数: {s['devices']} | 在线: {s['online']} | "
          f"RGB {oc['rgb']}/{s['by_category']['rgb']} / "
          f"风扇 {oc['fan']}/{s['by_category']['fan']} / "
          f"LCD {oc['lcd']}/{s['by_category']['lcd']} / "
          f"GPU {oc.get('gpu', 0)}/{s['by_category'].get('gpu', 0)}")
    print(f"遥测: CPU {s['telemetry'].get('cpu_temp', '--')}°C | "
          f"风扇 {s['telemetry'].get('fan_rpm', '--')} RPM | 执行模式 {', '.join(s['modes'])}")
    rows = []
    for st in mgr.statuses.values():
        cat = st.descriptor.category.value
        t = st.target
        if cat == "rgb":
            brief = f"{C.rgb_mode_label(t.get('mode'))} {t.get('color')} {t.get('brightness')}%"
        elif cat == "fan":
            brief = f"{t.get('strategy')} duty={t.get('duty')}% -> {st.actual.get('computed_duty', '--')}%"
        elif cat == "gpu":
            a = st.actual or {}
            status = ("待确认" if a.get("pending") else ("已应用" if a.get("applied") else "未应用"))
            brief = (f"{status} 核心{t.get('core_offset', 0):+d} 显存{t.get('mem_offset', 0):+d}MHz "
                     f"功耗{t.get('power_limit', 100)}% 温度≤{t.get('temp_limit', '--')}°C 风扇{t.get('fan_mode', 'auto')}")
        else:
            brief = f"{t.get('content')} {t.get('brightness')}% {t.get('fps')}fps"
        rows.append([st.descriptor.id, cat, st.descriptor.name,
                     "YES" if mgr.is_controllable(st.descriptor.id) else "NO",
                     st.mode, mgr.online_summary(st), brief])
    for line in table(["ID", "类别", "名称", "可控制", "模式", "在线状态", "当前目标"], rows):
        print(line)
    if mgr.logs:
        print("最近事件:")
        for item in list(mgr.logs)[-5:]:
            repeat = f" ×{item['repeat']}" if item.get("repeat", 1) > 1 else ""
            print(f"  [{item['time']}] {item['level']:<5} [{item.get('category', 'system'):<7}] "
                  f"{item['device']:<20} {item['message']}{repeat}")


def _print_devices(mgr: DeviceManager, args) -> None:
    action = args.device_action
    if action == "list":
        if args.json:
            out = {
                "overrides_file": str(mgr.overrides_path),
                "support_file": str(mgr.support_path),
                "devices": [
                    {
                        "id": st.descriptor.id,
                        "name": st.descriptor.name,
                        "default_name": mgr.default_name(st.descriptor.id),
                        "custom_name": mgr.custom_name(st.descriptor.id),
                        "controllable": mgr.is_controllable(st.descriptor.id),
                        "category": st.descriptor.category.value,
                        "online": st.online,
                        "online_summary": mgr.online_summary(st),
                        **mgr.device_detail(st),
                    }
                    for st in mgr.statuses.values()
                    if not args.category or st.descriptor.category.value == args.category
                ],
            }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return
        rows = []
        for st in mgr.statuses.values():
            if args.category and st.descriptor.category.value != args.category:
                continue
            rows.append([
                st.descriptor.id,
                st.descriptor.name,
                "YES" if mgr.is_controllable(st.descriptor.id) else "NO",
                mgr.online_summary(st),
                "可删除" if not st.online else "在线",
                st.descriptor.category.value,
                mgr.default_name(st.descriptor.id),
            ])
        print(f"设备管理状态文件: {mgr.overrides_path}")
        for line in table(["ID", "名称", "可控制", "在线状态", "删除", "类别", "默认名称"], rows):
            print(line)
        return
    if action in ("enable", "disable"):
        if not args.device_id:
            raise ValueError(f"用法: devices {action} <设备ID>")
        st = mgr.set_controllable(args.device_id, action == "enable")
        print(f"[OK] {st.descriptor.name} ({st.descriptor.id}) 已{'允许' if action == 'enable' else '禁止'}控制")
        return
    if action == "rename":
        if not args.device_id or args.name is None:
            raise ValueError("用法: devices rename <设备ID> <新名称>")
        st = mgr.rename_device(args.device_id, args.name)
        print(f"[OK] 设备名已修改为: {st.descriptor.name} ({st.descriptor.id})")
        return
    if action == "reset-name":
        if not args.device_id:
            raise ValueError("用法: devices reset-name <设备ID>")
        st = mgr.reset_device_name(args.device_id)
        print(f"[OK] 设备名已重置为: {st.descriptor.name} ({st.descriptor.id})")
        return
    if action == "delete":
        if not args.device_id:
            raise ValueError("用法: devices delete <设备ID>")
        mgr.refresh()
        st = mgr.delete_device(args.device_id)
        print(f"[OK] 已删除离线设备: {st.descriptor.name} ({st.descriptor.id})")
        return
    raise ValueError(f"未知设备管理操作: {action}")


def _print_support(as_json: bool = False, support_file: str | None = None) -> int:
    from .. import support
    try:
        doc = support.load_support_document(support_file)
    except (OSError, ValueError) as exc:
        print(f"[ERROR] 读取设备支持列表失败: {exc}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
        return 0
    items = doc.get("devices", [])
    print(f"设备支持列表: {support.resolve_support_path(support_file)} (共 {len(items)} 项)")
    rows = [[
        item.get("support_id", ""),
        item.get("name", ""),
        item.get("category", ""),
        item.get("vendor", ""),
        item.get("adapter", ""),
        item.get("connection", ""),
        "/".join(item.get("capabilities") or []),
    ] for item in items]
    for line in table(["support_id", "名称", "类别", "厂商", "适配器", "连接方式", "能力"], rows):
        print(line)
    return 0


def _battery_rows(snap: Dict[str, Any]) -> List[List[str]]:
    rows: List[List[str]] = []
    for d in snap.get("devices", []):
        pct = "--" if d.get("percent") is None else f"{d['percent']}%"
        charging = "是" if d.get("charging") is True else ("--" if d.get("charging") is None else "否")
        ts = d.get("updated_at")
        rows.append([
            str(d.get("id", "")),
            str(d.get("name", "")),
            str(d.get("status_text", "")),
            pct,
            charging,
            str(d.get("connection", "")),
            time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "--",
        ])
    return rows


def _print_battery_details(snap: Dict[str, Any], prefix: str = "") -> None:
    for d in snap.get("devices", []):
        parts = d.get("parts") or []
        if parts:
            detail = " / ".join(
                f"{p.get('label', '')}: " + (
                    f"{p.get('percent')}%" if p.get("percent") is not None
                    else str(p.get("state_text") or "--")
                )
                for p in parts
            )
            print(f"{prefix}{d.get('name', '')}：{detail}")
        case = d.get("case")
        if isinstance(case, dict):
            case_label = str(case.get("label") or "充电盒")
            if case.get("percent") is not None:
                case_text = f"{case_label} {case['percent']}%"
                case_status = str(case.get("status_text") or "")
                if case_status:
                    case_text += f" · {case_status}"
                if case.get("stale"):
                    case_text += "（上次读数）"
            else:
                case_text = f"{case_label} {case.get('status_text') or '未接入'}"
            print(f"{prefix}{d.get('name', '')}：{case_text}")
        extra = []
        if d.get("voltage_mv") is not None:
            extra.append(f"电压 {d.get('voltage') or ''}".strip())
        if d.get("model"):
            extra.append(f"型号码 {d['model']}")
        if d.get("anc_text"):
            extra.append(f"降噪 {d['anc_text']}")
        if d.get("error"):
            extra.append(str(d["error"]))
        if extra:
            print(f"{prefix}{d.get('name', '')}：{' · '.join(extra)}")
        if d.get("alert_text"):
            print(f"{prefix}[低电量提醒] {d['alert_text']}")
    alerts = snap.get("alerts") or []
    if alerts:
        print(f"{prefix}低电量提醒：")
        for alert in alerts:
            print(f"{prefix}  - {alert.get('message', '')}")


def _print_battery(as_json: bool = False) -> int:
    from .. import battery
    snap = battery.snapshot(force=True)
    if as_json:
        print(json.dumps(snap, ensure_ascii=False, indent=2))
        return 0
    updated = snap.get("updated_at")
    stamp = time.strftime("%H:%M:%S", time.localtime(updated)) if updated else "--"
    print(f"无线设备电池电量（更新于 {stamp}）")
    rows = _battery_rows(snap)
    for line in table(["ID", "设备", "状态", "电量", "充电", "连接方式", "读数时间"], rows):
        print(line)
    _print_battery_details(snap, prefix="  ")
    return 0


def _print_ranges() -> None:
    print("MXDexDeviceController 可调参数范围")
    print("=" * 60)
    print(f"[RGB] 模式: {' / '.join(f'{label}({value})' for value, label in C.RGB_MODE_LABELS.items())}")
    print(f"      颜色: #000000..#FFFFFF | 亮度: {C.RGB_BRIGHTNESS_MIN}..{C.RGB_BRIGHTNESS_MAX}%")
    print(f"      速度: {C.RGB_SPEED_MIN}..{C.RGB_SPEED_MAX} | 方向: "
          f"{' / '.join(f'{label}({value})' for value, label in C.DIRECTION_LABELS.items())}")
    print(f"      灯珠数: {C.RGB_LED_COUNT_MIN}..{C.RGB_LED_COUNT_MAX} (5V ARGB 单针脚 ≤80 颗/3A)")
    print(f"[FAN] 策略: {', '.join(m.value for m in C.FanStrategy)}")
    print(f"      占空比: {C.FAN_DUTY_MIN}..{C.FAN_DUTY_MAX}% | 转速: {C.FAN_RPM_MIN}..{C.FAN_RPM_MAX} RPM")
    print(f"      曲线: {C.FAN_CURVE_POINTS_MIN}..{C.FAN_CURVE_POINTS_MAX} 点, "
          f"{C.FAN_CURVE_TEMP_MIN}..{C.FAN_CURVE_TEMP_MAX}°C -> 0..100%")
    print(f"      停转温度: {C.FAN_STOP_TEMP_MIN}..{C.FAN_STOP_TEMP_MAX}°C (0=禁用) | "
          f"滞回: {C.FAN_HYSTERESIS_MIN}..{C.FAN_HYSTERESIS_MAX}°C | "
          f"最低占空比: {C.FAN_MIN_DUTY_MIN}..{C.FAN_MIN_DUTY_MAX}%")
    print(f"[LCD] 内容: {', '.join(m.value for m in C.LCDContent)}")
    print(f"      分辨率: {', '.join(f'{k}={v[0]}x{v[1]}' for k, v in C.LCD_RESOLUTIONS.items())}")
    print(f"      亮度: {C.LCD_BRIGHTNESS_MIN}..{C.LCD_BRIGHTNESS_MAX}% | "
          f"刷新率: {C.LCD_FPS_MIN}..{C.LCD_FPS_MAX}fps | 旋转: {C.LCD_ROTATIONS}")
    print(f"      熄屏: {C.LCD_TIMEOUT_MIN}..{C.LCD_TIMEOUT_MAX}min | "
          f"文本 ≤{C.LCD_TEXT_MAX_LEN} 字符 | 仪表: {C.LCD_GAUGE_MIN}..{C.LCD_GAUGE_MAX}%")
    print(f"      像素: {C.LCD_PX_FORMAT} (rgb565_le/rgb565_be, 可选字节序反转)")
    print(f"[GPU] 核心频率偏移: {C.GPU_OC_CORE_OFFSET_MIN:+d}..{C.GPU_OC_CORE_OFFSET_MAX:+d} MHz | "
          f"显存频率偏移: {C.GPU_OC_MEM_OFFSET_MIN:+d}..{C.GPU_OC_MEM_OFFSET_MAX:+d} MHz")
    print(f"      电压百分比: {C.GPU_OC_VOLTAGE_MIN}..{C.GPU_OC_VOLTAGE_MAX}% (100=默认；驱动未暴露电压域时仅允许 100)")
    print(f"      功耗上限: {C.GPU_OC_POWER_MIN}..{C.GPU_OC_POWER_MAX}% (相对默认 TDP，实际范围由驱动约束收紧)")
    print(f"      温度上限: {C.GPU_OC_TEMP_MIN}..{C.GPU_OC_TEMP_MAX}°C (默认 {C.GPU_OC_TEMP_DEFAULT}°C；"
          f"实际范围 {C.GPU_OC_TEMP_DEFAULT - 20}..{C.GPU_OC_TEMP_DEFAULT + 5}°C 左右由驱动上报)")
    print(f"      安全时间: {C.GPU_OC_SAFETY_MIN}..{C.GPU_OC_SAFETY_MAX}s (0=关闭自动回滚，默认 {C.GPU_OC_SAFETY_DEFAULT}s)")
    print(f"      风扇模式: {', '.join(C.GPU_OC_FAN_MODES)} | 转速 {C.GPU_OC_FAN_SPEED_MIN}..{C.GPU_OC_FAN_SPEED_MAX}% | "
          f"未开启停转最低 {C.GPU_OC_FAN_MIN_SPIN}%")
    print(f"      风扇曲线: {C.GPU_OC_FAN_CURVE_POINTS_MIN}..{C.GPU_OC_FAN_CURVE_POINTS_MAX} 点, "
          f"{C.GPU_OC_FAN_CURVE_TEMP_MIN}..{C.GPU_OC_FAN_CURVE_TEMP_MAX}°C -> 0..100%")
    print(f"[其他] 轮询间隔: {C.MONITOR_INTERVAL_MIN}..{C.MONITOR_INTERVAL_MAX}s")
    print(f"[预设] {', '.join(C.PRESETS)}")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="MXDexDeviceController",
        description="整机 RGB 灯光 / 风扇 / 水冷显示屏统一控制台（不带参数进入交互式界面）",
    )
    ap.add_argument("--config", help="指定设备清单 JSON 路径")
    ap.add_argument("--background", action="store_true", dest="bg_flag",
                    help="后台常驻托盘模式（等价于 background 子命令）")
    ap.add_argument("--panel", action="store_true", dest="panel_flag",
                    help="打开可视化面板（等价于 panel 子命令）")
    ap.add_argument("--no-auto-elevate", action="store_true", dest="no_auto_elevate",
                    help=argparse.SUPPRESS)
    ap.add_argument("--elevate-wait-pid", type=int, default=None, dest="elevate_wait_pid",
                    help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("status", help="查看设备状态与遥测")
    p.add_argument("--category", choices=[c.value for c in C.Category])
    p.add_argument("--json", action="store_true")

    sub.add_parser("ranges", help="列出各模块参数范围")
    sub.add_parser("presets", help="列出场景预设")

    p = sub.add_parser("rgb", help="设置 RGB 灯光（目标填 all 表示整机同步）")
    p.add_argument("target")
    p.add_argument("--mode", type=C.rgb_mode_value, choices=[m.value for m in C.RGBMode],
                   help="灯效模式（" + " / ".join(C.RGB_MODE_LABELS.values()) + "，中英文均可）")
    p.add_argument("--color", default="#FFFFFF")
    p.add_argument("--brightness", type=int, default=100)
    p.add_argument("--speed", type=int, default=5)
    p.add_argument("--direction", type=C.direction_value, choices=[d.value for d in C.Direction],
                   default="forward", help="方向（正向 / 反向，中英文均可）")
    p.add_argument("--led-count", type=int, default=1)
    p.add_argument("--wave-colors", default=None,
                   help="波浪模式颜色顺序（逗号分隔 #RRGGBB，最多 8 个，按给定顺序排列）")
    p.add_argument("--led-colors", default=None,
                   help="逐灯自定义每颗灯珠颜色（逗号分隔 #RRGGBB，最多 80 个，按灯珠顺序排列）")

    p = sub.add_parser("fan", help="设置风扇策略与转速")
    p.add_argument("target")
    p.add_argument("--strategy", choices=[s.value for s in C.FanStrategy])
    p.add_argument("--duty", type=int, default=50)
    p.add_argument("--curve", type=_parse_curve)
    p.add_argument("--stop-temp", type=int, default=0)
    p.add_argument("--hysteresis", type=int, default=3)
    p.add_argument("--min-duty", type=int, default=20)

    p = sub.add_parser("lcd", help="设置水冷显示屏内容与参数")
    p.add_argument("target")
    p.add_argument("--content", choices=[c.value for c in C.LCDContent])
    p.add_argument("--text", default="MXDex")
    p.add_argument("--brightness", type=int, default=60)
    p.add_argument("--fps", type=int, default=10)
    p.add_argument("--rotation", type=int, choices=C.LCD_ROTATIONS, default=0)
    p.add_argument("--timeout", type=int, default=0)
    p.add_argument("--theme-color", default="#00E5FF")
    p.add_argument("--gauge", type=int, default=50)
    p.add_argument("--gauge-source", choices=[g.value for g in C.LCDGaugeSource], default="manual")
    p.add_argument("--media-path", default="")
    p.add_argument("--text-align", choices=list(C.LCD_TEXT_ALIGNS), default=None)
    p.add_argument("--font-scale", type=int, default=None,
                   help=f"字体大小百分比 {C.LCD_FONT_SCALE_MIN}..{C.LCD_FONT_SCALE_MAX}")
    p.add_argument("--font-family", default=None,
                   help="「文本」字体：" + " / ".join(f for f in C.LCD_FONT_FAMILIES if f) + "（留空/默认=Consolas+微软雅黑）")
    p.add_argument("--font-bold", action=argparse.BooleanOptionalAction, default=None,
                   help="「文本」是否加粗（--font-bold / --no-font-bold）")
    p.add_argument("--font-italic", action=argparse.BooleanOptionalAction, default=None,
                   help="「文本」是否斜体（--font-italic / --no-font-italic）")
    p.add_argument("--font-items", default=None,
                   help="各行字体覆盖 JSON，如 '{\"clock_time\":{\"font_family\":\"Arial\",\"font_size\":150}}'")
    p.add_argument("--info-sources", default=None,
                   help="系统信息监控项采集源 JSON，如 '{\"cpu\":\"gpu_temp\",\"fan\":\"cpu_usage\"}'")
    p.add_argument("--monitor-sources", default=None,
                   help="系统监控监控项采集源 JSON，如 '{\"cpu\":\"gpu\",\"gpu\":\"cpu_temp\"}'")
    p.add_argument("--info-devices", default=None,
                   help="系统信息采集设备 JSON，如 '{\"gpu\":\"gpu:1\",\"ram\":\"mem:0\",\"fan\":\"fan.fc.nct6799d_c0\"}'")
    p.add_argument("--monitor-devices", default=None,
                   help="系统监控采集设备 JSON（GPU 选择 gpu:N、内存选择 mem:N、风扇填风扇控制器设备ID）")
    p.add_argument("--gauge-devices", default=None,
                   help="各仪表采集设备列表（逗号分隔，与 gauge_sources 对齐；留空为默认设备）")
    p.add_argument("--info-title", default=None)
    p.add_argument("--info-items", default=None,
                   help="系统信息显示项（逗号分隔：title,cpu,gpu,ram,fan,custom）")
    p.add_argument("--clock-items", default=None,
                   help="时钟显示项（逗号分隔：time,date,weekday,custom）")
    p.add_argument("--monitor-title", default=None)
    p.add_argument("--monitor-items", default=None,
                   help="系统监控显示项（逗号分隔：title,time,cpu,gpu,ram,fan,custom）")
    p.add_argument("--gauge-count", type=int, default=None, help="同时显示的仪表数量 1..4")
    p.add_argument("--gauge-sources", default=None, help="各仪表数据源（逗号分隔）")
    p.add_argument("--gauge-values", default=None, help="各仪表手动值（逗号分隔 0..100）")
    p.add_argument("--gauge-fan-ids", default=None,
                   help="风扇转速仪表的数据来源设备ID（逗号分隔，空=默认风扇转速）")
    p.add_argument("--media-fit", choices=list(C.LCD_MEDIA_FITS), default=None)
    p.add_argument("--media-items", default=None, help="素材显示项（如 overlay）")
    p.add_argument("--resolution", choices=list(C.LCD_RESOLUTIONS), default=None)
    p.add_argument("--pixel-order", choices=["rgb565_le", "rgb565_be"], default=None)
    p.add_argument("--invert-rgb565", action="store_true")

    p = sub.add_parser("gpu", help="GPU 超频调校（核心/显存偏移、功耗、温度上限、安全时间、风扇）")
    p.add_argument("target")
    p.add_argument("--core", type=int, default=0, help="核心频率偏移 MHz")
    p.add_argument("--mem", type=int, default=0, help="显存频率偏移 MHz")
    p.add_argument("--voltage", type=int, default=C.GPU_OC_VOLTAGE_DEFAULT, help="电压百分比（100=默认）")
    p.add_argument("--power", type=int, default=C.GPU_OC_POWER_DEFAULT, help="功耗上限 %% of 默认 TDP")
    p.add_argument("--temp", type=int, default=C.GPU_OC_TEMP_DEFAULT, help="核心温度上限 °C")
    p.add_argument("--safety", type=int, default=C.GPU_OC_SAFETY_DEFAULT,
                   help="安全时间秒（0=关闭自动回滚，超时未确认自动恢复默认）")
    p.add_argument("--fan-mode", choices=list(C.GPU_OC_FAN_MODES), default="auto")
    p.add_argument("--fan-speed", type=int, default=C.GPU_OC_FAN_SPEED_DEFAULT)
    p.add_argument("--fan-stop", action="store_true", help="开启风扇停转（允许 0%% 转速）")
    p.add_argument("--fan-curve", type=_parse_curve, default=None,
                   help="自定义风扇曲线 45:30,60:45,75:70,85:100")
    p.add_argument("--confirm", action="store_true", help="确认保留当前待确认的超频设置")
    p.add_argument("--reset", action="store_true", help="立即恢复默认设置")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("preset", help="一键应用场景预设")
    p.add_argument("name", choices=list(C.PRESETS))

    p = sub.add_parser("monitor", help="实时监测并定期刷新")
    p.add_argument("--interval", type=float, default=1.0)
    p.add_argument("--duration", type=float)

    p = sub.add_parser("devices", help="设备管理：可控制开关 / 改名 / 重置名称 / 删除离线设备 / 在线状态")
    p.add_argument("device_action", nargs="?", default="list",
                   choices=["list", "enable", "disable", "rename", "reset-name", "delete"])
    p.add_argument("device_id", nargs="?")
    p.add_argument("name", nargs="?")
    p.add_argument("--json", action="store_true")
    p.add_argument("--category", choices=[c.value for c in C.Category])

    p = sub.add_parser("support", help="查看设备支持列表（独立文件，可导入数据库）")
    p.add_argument("--json", action="store_true")
    p.add_argument("--file", help="指定 device_support.json 路径")

    p = sub.add_parser("battery", help="查看无线设备电池电量（Monka K100 / 罗技 G502 / 赛睿寒冰豆）")
    p.add_argument("--json", action="store_true")

    sub.add_parser("probe", help="只读探测硬件与适配器状态")
    sub.add_parser("panel", help="打开可视化控制面板")
    sub.add_parser("background", help="开机自启/后台常驻模式（无窗口，仅系统托盘）")
    sub.add_parser("stop", help="退出正在运行的后台面板/后台进程")
    p = sub.add_parser("relaunch", help=argparse.SUPPRESS)
    p.add_argument("--pid", type=int, required=True)
    p.add_argument("--background", action="store_true")
    p.add_argument("--config", dest="relaunch_config", default=None)
    sub.add_parser("stop-trcc", help=argparse.SUPPRESS)
    sub.add_parser("stop-rgb-conflicts", help=argparse.SUPPRESS)
    p = sub.add_parser("lcd-scsi-helper", help=argparse.SUPPRESS)
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--token", required=True)
    p = sub.add_parser("gpu-oc-helper", help=argparse.SUPPRESS)
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--token", required=True)

    p = sub.add_parser("autostart", help="管理 Windows 开机自启动")
    p.add_argument("action", choices=["enable", "disable", "status"], nargs="?", default="status")
    return ap


def _report_elevation_failure(result: Dict[str, Any]) -> None:
    """自动提权未成功时输出提示（原进程继续以普通权限运行）。"""
    if not result.get("needed") or result.get("launched"):
        return
    if result.get("cancelled"):
        print("已取消管理员授权，将以普通权限继续运行。")
    elif result.get("error"):
        print(f"自动获取管理员权限失败（{result['error']}），将以普通权限继续运行。")


def _maybe_auto_elevate(raw_argv: List[str], background: bool,
                        console: bool = False) -> int | None:
    """按设置自动请求管理员权限；成功启动提权实例时返回 0 表示原进程退出。"""
    result = elevation.maybe_elevate_on_startup(
        raw_argv, background=background, console=console)
    if result.get("launched"):
        return 0
    _report_elevation_failure(result)
    return None


def _run_panel_command(args, background: bool, raw_argv: List[str] | None = None) -> int:
    """面板/后台模式统一入口：单实例检查，已有实例则直接唤起并退出。"""
    from ..instance import SingleInstance, existing_instance_running, focus_existing_instance
    raw_argv = list(raw_argv or [])
    if existing_instance_running():
        print("检测到 MXDexDeviceController 已在运行，正在打开已运行实例的面板...")
        if not focus_existing_instance():
            print("已运行实例尚未响应，请稍后重试；如需强制退出可执行 stop 命令。")
        return 0
    elevated_rc = _maybe_auto_elevate(raw_argv, background=background)
    if elevated_rc is not None:
        return elevated_rc
    guard = SingleInstance()
    if guard.already_running or existing_instance_running():
        print("检测到 MXDexDeviceController 已在运行，正在打开已运行实例的面板...")
        if not focus_existing_instance():
            print("已运行实例尚未响应，请稍后重试；如需强制退出可执行 stop 命令。")
        guard.close()
        return 0
    from .web_panel import run_web_panel
    return run_web_panel(DeviceManager(args.config), background=background, guard=guard)


def _run_relaunch(args, raw_argv: List[str] | None = None) -> int:
    """重启延迟入口：等待旧实例退出并释放单实例锁后，按相同模式重新启动。"""
    from ..instance import SingleInstance, existing_instance_running, wait_for_pid_exit
    wait_for_pid_exit(args.pid)
    elevated_rc = _maybe_auto_elevate(list(raw_argv or []), background=bool(args.background))
    if elevated_rc is not None:
        return elevated_rc
    guard = SingleInstance()
    if guard.already_running or existing_instance_running():
        # 旧实例仍未退出：不启动第二个实例，避免双托盘/双服务
        guard.close()
        return 0
    from .web_panel import run_web_panel
    config = args.relaunch_config or args.config
    return run_web_panel(DeviceManager(config), background=bool(args.background), guard=guard)


def run(argv: List[str] | None = None) -> int:
    raw_argv = list(argv) if argv is not None else list(sys.argv[1:])
    ap = build_parser()
    args = ap.parse_args(argv)
    if getattr(args, "elevate_wait_pid", None):
        try:
            from ..instance import wait_for_pid_exit
            wait_for_pid_exit(int(args.elevate_wait_pid))
        except Exception:  # noqa: BLE001
            pass
    if args.cmd is None:
        if args.bg_flag or args.panel_flag:
            return _run_panel_command(args, background=args.bg_flag, raw_argv=raw_argv)
        elevated_rc = _maybe_auto_elevate(raw_argv, background=False, console=True)
        if elevated_rc is not None:
            return elevated_rc
        from .console import run_console
        return run_console(DeviceManager(args.config))

    if args.cmd == "ranges":
        _print_ranges()
        return 0
    if args.cmd == "presets":
        for name, p in C.PRESETS.items():
            print(f"{name:<14} {p['description']}")
        return 0

    if args.cmd == "stop":
        from .web_panel import stop_background_process
        print(stop_background_process())
        return 0
    if args.cmd == "relaunch":
        return _run_relaunch(args, raw_argv)
    if args.cmd == "stop-trcc":
        from .. import lcd_transport
        ok, remain = lcd_transport.kill_trcc_processes()
        return 0 if ok else 1
    if args.cmd == "stop-rgb-conflicts":
        from .. import rgb_takeover
        return 0 if rgb_takeover.kill_all_conflicting_processes() else 1
    if args.cmd == "lcd-scsi-helper":
        from .. import lcd_transport
        with lcd_transport.elevation_allowed(False):
            return lcd_transport.run_scsi_helper(args.port, args.token)
    if args.cmd == "gpu-oc-helper":
        from .. import gpu_oc
        return gpu_oc.run_gpu_helper(args.port, args.token)
    if args.cmd == "autostart":
        if args.action == "enable":
            print("已启用开机自启动:\n  " + autostart.enable())
        elif args.action == "disable":
            autostart.disable()
            print("已关闭开机自启动")
        else:
            print(autostart.status_text())
        return 0
    if args.cmd in ("panel", "background"):
        return _run_panel_command(args, background=(args.cmd == "background"), raw_argv=raw_argv)
    if args.cmd == "support":
        return _print_support(args.json, args.file)
    if args.cmd == "battery":
        return _print_battery(args.json)

    mgr = DeviceManager(args.config)
    try:
        if args.cmd == "status":
            _print_status(mgr, args.json)
        elif args.cmd == "devices":
            _print_devices(mgr, args)
        elif args.cmd == "probe":
            for dev_id, st in mgr.statuses.items():
                adapter = mgr.adapter_map.get(dev_id)
                print(f"{dev_id:<22} {st.descriptor.name:<26} "
                      f"{json.dumps(adapter.probe() if adapter else {'error': st.last_error}, ensure_ascii=False)}")
        elif args.cmd == "rgb":
            params: Dict[str, Any] = {
                "mode": args.mode or "static",
                "color": args.color,
                "brightness": args.brightness,
                "speed": args.speed,
                "direction": args.direction,
                "led_count": args.led_count,
            }
            if args.wave_colors:
                params["wave_colors"] = [
                    part for part in args.wave_colors.replace(";", ",").replace(" ", ",").split(",")
                    if part.strip()
                ]
            if args.led_colors:
                params["led_colors"] = [
                    part for part in args.led_colors.replace(";", ",").replace(" ", ",").split(",")
                    if part.strip()
                ]
            targets = [s.descriptor.id for s in mgr.list_devices(C.Category.RGB)] if args.target == "all" else [args.target]
            for tid in targets:
                mm = mgr.set_rgb(tid, **params)
                palette = mm.target.get("wave_colors") or []
                extra = f" · 颜色顺序 {' → '.join(palette)}" if params["mode"] == "wave" and palette else ""
                print(f"[OK] RGB {tid}: {C.rgb_mode_label(params['mode'])} {params['color']} {params['brightness']}%{extra}")
        elif args.cmd == "fan":
            params = {
                "strategy": args.strategy or "balanced",
                "duty": args.duty,
                "stop_temp": args.stop_temp,
                "hysteresis": args.hysteresis,
                "min_duty": args.min_duty,
            }
            if args.curve is not None:
                params["curve"] = args.curve
            targets = mgr.fan_group_ids() if args.target == "all" else [args.target]
            for tid in targets:
                st = mgr.set_fan(tid, **params)
                print(f"[OK] FAN {tid} [{st.actual.get('channel') or st.actual.get('control_id', '')}]: "
                      f"{st.target['strategy']} "
                      f"-> 当前计算占空比 {st.actual.get('computed_duty', '--')}% "
                      f"(温度 {st.actual.get('temperature', '--')}°C)")
        elif args.cmd == "lcd":
            params = {
                "content": args.content or "clock",
                "text": args.text,
                "brightness": args.brightness,
                "fps": args.fps,
                "rotation": args.rotation,
                "timeout": args.timeout,
                "theme_color": args.theme_color,
                "gauge": args.gauge,
                "gauge_source": args.gauge_source,
                "media_path": args.media_path,
                "invert_rgb565": args.invert_rgb565,
            }
            if args.text_align is not None:
                params["text_align"] = args.text_align
            if args.info_title is not None:
                params["info_title"] = args.info_title
            if args.info_items is not None:
                params["info_items"] = args.info_items
            if args.font_scale is not None:
                params["font_scale"] = args.font_scale
            for key, val in (("clock_items", args.clock_items),
                             ("monitor_title", args.monitor_title),
                             ("monitor_items", args.monitor_items),
                             ("gauge_count", args.gauge_count),
                             ("gauge_sources", args.gauge_sources),
                             ("gauge_values", args.gauge_values),
                             ("gauge_fan_ids", args.gauge_fan_ids),
                             ("media_fit", args.media_fit),
                             ("media_items", args.media_items),
                             ("font_family", args.font_family),
                             ("font_bold", args.font_bold),
                             ("font_italic", args.font_italic),
                             ("font_items", args.font_items),
                             ("info_sources", args.info_sources),
                             ("monitor_sources", args.monitor_sources),
                             ("info_devices", args.info_devices),
                             ("monitor_devices", args.monitor_devices),
                             ("gauge_devices", args.gauge_devices)):
                if val is not None:
                    params[key] = val
            targets = [s.descriptor.id for s in mgr.list_devices(C.Category.LCD)] if args.target == "all" else [args.target]
            for tid in targets:
                st = mgr.get(tid)
                p = dict(params)
                cur = st.target or {}
                p.setdefault("text_align", cur.get("text_align", "center"))
                p.setdefault("info_title", cur.get("info_title", "MXDEX SYSTEM"))
                p.setdefault("info_items", cur.get("info_items", list(C.LCD_INFO_DEFAULT_ITEMS)))
                p.setdefault("clock_items", cur.get("clock_items", list(C.LCD_CLOCK_DEFAULT_ITEMS)))
                p.setdefault("monitor_title", cur.get("monitor_title", "SYSTEM MONITOR"))
                p.setdefault("monitor_items", cur.get("monitor_items", list(C.LCD_MONITOR_DEFAULT_ITEMS)))
                p.setdefault("media_fit", cur.get("media_fit", "cover"))
                p.setdefault("media_items", cur.get("media_items", list(C.LCD_MEDIA_DEFAULT_ITEMS)))
                p.setdefault("font_scale", cur.get("font_scale", C.LCD_FONT_SCALE_DEFAULT))
                p.setdefault("font_family", cur.get("font_family", ""))
                p.setdefault("font_bold", cur.get("font_bold", True))
                p.setdefault("font_italic", cur.get("font_italic", False))
                p.setdefault("font_items", cur.get("font_items", {}))
                p.setdefault("info_sources", cur.get("info_sources", {}))
                p.setdefault("monitor_sources", cur.get("monitor_sources", {}))
                p.setdefault("info_devices", cur.get("info_devices", {}))
                p.setdefault("monitor_devices", cur.get("monitor_devices", {}))
                if "gauge_devices" not in p and cur.get("gauge_devices"):
                    p["gauge_devices"] = cur["gauge_devices"]
                if "gauge_sources" not in p and cur.get("gauge_sources") and args.gauge_count is None \
                        and args.gauge_source == "manual" and args.gauge == 50:
                    p["gauge_sources"] = cur["gauge_sources"]
                    p["gauge_values"] = cur.get("gauge_values", [cur.get("gauge", 50)])
                    if "gauge_fan_ids" not in p and cur.get("gauge_fan_ids"):
                        p["gauge_fan_ids"] = cur["gauge_fan_ids"]
                if "gauge_count" not in p:
                    p["gauge_count"] = cur.get("gauge_count", 1)
                if args.resolution is None:
                    p["resolution"] = st.target.get("resolution") or st.descriptor.options.get("resolution", "warframe_320")
                else:
                    p["resolution"] = args.resolution
                if args.pixel_order is None:
                    p["pixel_order"] = st.target.get("pixel_order") or st.descriptor.options.get("pixel_order", "rgb565_le")
                else:
                    p["pixel_order"] = args.pixel_order
                from .. import lcd_transport
                with lcd_transport.elevation_allowed(True):
                    mgr.set_lcd(tid, **p)
                print(f"[OK] LCD {tid}: {p['content']} {p['brightness']}% {p['fps']}fps "
                      f"({mgr.get(tid).actual.get('width')}x{mgr.get(tid).actual.get('height')})")
        elif args.cmd == "gpu":
            if args.reset and args.confirm:
                raise ValueError("--reset 与 --confirm 不能同时使用")
            if args.reset:
                st = mgr.reset_gpu(args.target)
                out = {"action": "reset", "device": st.descriptor.id, "target": st.target,
                       "actual": st.actual}
            elif args.confirm:
                st = mgr.confirm_gpu(args.target)
                out = {"action": "confirm", "device": st.descriptor.id, "target": st.target,
                       "actual": st.actual}
            else:
                params: Dict[str, Any] = {
                    "core_offset": args.core,
                    "mem_offset": args.mem,
                    "voltage": args.voltage,
                    "power_limit": args.power,
                    "temp_limit": args.temp,
                    "safety_seconds": args.safety,
                    "fan_mode": args.fan_mode,
                    "fan_speed": args.fan_speed,
                    "fan_stop": bool(args.fan_stop),
                }
                if args.fan_curve is not None:
                    params["fan_curve"] = args.fan_curve
                st = mgr.set_gpu(args.target, **params)
                out = {"action": "apply", "device": st.descriptor.id, "target": st.target,
                       "actual": st.actual}
            if args.json:
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                a = out["actual"] or {}
                if args.reset:
                    print(f"[OK] GPU {args.target}: 已恢复默认设置")
                elif args.confirm:
                    print(f"[OK] GPU {args.target}: 已确认保留当前超频设置")
                else:
                    t = st.target
                    print(f"[OK] GPU {args.target}: 核心 {t['core_offset']:+d} MHz / 显存 {t['mem_offset']:+d} MHz / "
                          f"功耗 {t['power_limit']}% / 温度上限 {t['temp_limit']}°C / 风扇 {t['fan_mode']}"
                          + (f" {t['fan_speed']}%" if t["fan_mode"] != "auto" else ""))
                    print(f"     当前核心 {a.get('core_clock', '--')} MHz · 显存 {a.get('mem_clock', '--')} MHz · "
                          f"核心温度 {a.get('temp_c', '--')}°C · 功耗 {a.get('power_w', '--')}W / "
                          f"{a.get('power_limit_w', '--')}W · 风扇 {a.get('fan_speed', '--')}%")
                    if a.get("pending"):
                        print(f"[提示] 安全时间 {t['safety_seconds']} 秒：请在倒计时内执行 "
                              f"`gpu {args.target} --confirm` 确认保留，否则将自动恢复默认设置")
        elif args.cmd == "preset":
            changed = mgr.apply_preset(args.name)
            print(f"[OK] 预设 [{args.name}] 已应用到 {len(changed)} 个设备")
        elif args.cmd == "monitor":
            def show(tele):
                print(f"CPU {tele.get('cpu_temp', '--')}°C | 风扇 {tele.get('fan_rpm', '--')} RPM | "
                      f"在线 {mgr.summary()['online']}/{mgr.summary()['devices']}")
            mgr.monitor(args.interval, args.duration, show)
    except (ValueError, KeyError, RuntimeError, OSError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    return 0
