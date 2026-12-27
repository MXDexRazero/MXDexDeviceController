"""「关于」页数据：版本号规则、致谢项目与更新日志。

- ``CHANGELOG.md`` 为全部更新日志的唯一来源，本模块负责解析版本与分类条目；
- ``USED_PROJECTS`` 记录运行时使用/对接的第三方代码与系统组件；
- ``REFERENCED_PROJECTS`` 记录借鉴、参考的开源项目与社区资料；
- 版本号规则：程序重构 ``v(n+1).0.0``、新增功能 ``vx.(n+1).0``、修改功能 ``vx.x.(n+1)``。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import constants as C

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CHANGELOG_FILE = PROJECT_ROOT / "CHANGELOG.md"

VERSION_RULES: List[Dict[str, str]] = [
    {
        "kind": "major",
        "label": "程序重构",
        "pattern": "v(n+1).0.0",
        "description": "整体重构或架构调整时递增主版本号，次版本号与修订号归零",
    },
    {
        "kind": "minor",
        "label": "新增功能",
        "pattern": "vx.(n+1).0",
        "description": "新增页面或功能模块时递增次版本号，修订号归零",
    },
    {
        "kind": "patch",
        "label": "修改功能",
        "pattern": "vx.x.(n+1)",
        "description": "调整或修复已有功能时递增修订号",
    },
]

USED_PROJECTS: List[Dict[str, str]] = [
    {
        "name": "Python 标准库",
        "role": "运行时核心",
        "url": "https://www.python.org/",
        "desc": "核心运行零第三方 Python 依赖：ctypes、http.server、threading、struct、subprocess、winreg 等标准库实现全部控制逻辑。",
    },
    {
        "name": "Microsoft Edge WebView2",
        "role": "界面渲染引擎",
        "url": "https://developer.microsoft.com/microsoft-edge/webview2/",
        "desc": "承载可视化面板；使用系统 WebView2 Runtime 与项目附带的 WebView2Loader.dll、WebView2.h 构建原生宿主。",
    },
    {
        "name": "Windows Win32 API",
        "role": "系统接口",
        "url": "https://learn.microsoft.com/windows/win32/",
        "desc": "SetupAPI 与 hid.dll 设备枚举/HID 读写、GDI 任务栏监控自绘、PDH 性能计数、WinUSB 与 SCSI 透传直连水冷屏、WASAPI 回环音频采集与音频会话程序枚举（音乐律动）。",
    },
    {
        "name": "NVIDIA NVAPI",
        "role": "显卡灯控接口",
        "url": "https://developer.nvidia.com/nvapi",
        "desc": "通过系统自带 nvapi64.dll 的 I2C 接口实现七彩虹 iGame 显卡 RGB 灯控（V1/V2 协议握手与逐灯帧下发）。",
    },
    {
        "name": "NVIDIA NVML / nvidia-smi",
        "role": "显卡超频与遥测",
        "url": "https://developer.nvidia.com/nvidia-management-library-nvml",
        "desc": "通过系统自带 nvml.dll 与 nvidia-smi 实现核心/显存偏移、功耗、温度上限、风扇控制与实时遥测。",
    },
    {
        "name": "InpOut32 / inpoutx64",
        "role": "端口 I/O",
        "url": "https://github.com/highresolutionenterprises/InpOut32",
        "desc": "复用系统已安装的 inpoutx64.dll 访问 AMD FCH SMBus（内存灯条/内存温度）与 Nuvoton SuperIO 风扇 PWM 寄存器。",
    },
    {
        "name": "FanControl",
        "role": "风扇配置与桥接",
        "url": "https://github.com/Rem0o/FanControl.Releases",
        "desc": "读取 userConfig.json 自动发现并拆分各风扇控制器，输出 runtime/fan_targets.json 桥接文件；显卡转速参考其校准表。",
    },
    {
        "name": "SignalRGB",
        "role": "灯光生态桥接",
        "url": "https://www.signalrgb.com/",
        "desc": "桥接文件协同与第三方设备灯效兼容，同时兼容 SignalRGB 利民 LCD 插件的帧格式。",
    },
    {
        "name": "七彩虹 iGameCenter（iGC）",
        "role": "交互参考与驱动接口",
        "url": "https://www.colorful.cn/",
        "desc": "GPU 超频页、任务栏监控与灯光控制页的功能/交互参考；复用其安装的 inpoutx64.dll 与 ENE CTIIO 驱动接口。",
    },
    {
        "name": "华擎 ASRock Polychrome SYNC / ASRRGBLED",
        "role": "主板灯控兼容",
        "url": "https://www.asrock.com/",
        "desc": "主板 USB HID 灯控灯区映射参考与桥接协同目标。",
    },
    {
        "name": "利民 TRCC / TRCCCAP",
        "role": "水冷屏兼容",
        "url": "https://www.thermalright.com/",
        "desc": "利民水冷显示屏协议兼容、TRCC 进程接管，以及 TRCCCAP 自带 ffmpeg 路径兼容。",
    },
    {
        "name": "Pillow（PIL）",
        "role": "可选媒体增强",
        "url": "https://python-pillow.org/",
        "desc": "可选依赖：水冷屏抗锯齿字体渲染，以及 PNG/JPG/GIF 图片解码与编码。",
    },
    {
        "name": "FFmpeg",
        "role": "可选媒体增强",
        "url": "https://ffmpeg.org/",
        "desc": "可选依赖：水冷屏视频解码为 RGB565/JPEG 原始帧流（自动查找 PATH 或 TRCCCAP 目录）。",
    },
]

REFERENCED_PROJECTS: List[Dict[str, str]] = [
    {
        "name": "OpenRGB",
        "role": "协议实现参考",
        "url": "https://github.com/CalcProgrammer1/OpenRGB",
        "desc": "公开协议实现参考：ASRockPolychromeUSBController、ColorfulGPUController、ENESMBusController、Sinowealth10c、LogitechProtocolCommon。",
    },
    {
        "name": "OpenPyAURA",
        "role": "ENE 内存灯控协议参考",
        "url": "https://gitlab.com/thelastguardian/openpyaura",
        "desc": "auraramcontroller 给出 ENE DRAM SMBus 设备地址范围、寄存器读写与颜色缓冲布局。",
    },
    {
        "name": "GccLite（gigabyte-rgb-lite）",
        "role": "ENE 灯效参数逆向资料",
        "url": "https://github.com/jianghuifr/gigabyte-rgb-lite",
        "desc": "记录 ENE DDR5 完整写序列与 0x80F2 灯效参数表（静态/呼吸/彩虹等），用于灯效模式映射。",
    },
    {
        "name": "Mushkin Lumina Dynamic Lighting",
        "role": "ENE SMBus 安全访问参考",
        "url": "https://github.com/ThatMarko/mushkin-lumina-dynamic-lighting",
        "desc": "提供 CTIIO 安全访问方式与 Global\\Access_SMBUS.HTP.Method 互斥量串行方案，避免有风险的块写 IOCTL。",
    },
    {
        "name": "DeetsRGB",
        "role": "Sinowealth 键盘协议文档",
        "url": "https://github.com/deets-137/DeetsRGB",
        "desc": "Monka K100（258A:010C）配置块与效果表偏移的协议文档参考。",
    },
    {
        "name": "dram-rgb（undermoonn）",
        "role": "CTIIO 安全 IOCTL 参考",
        "url": "https://github.com/undermoonn/dram-rgb",
        "desc": "直接向 \\\\.\\CTIIO 发送 12 字节内联请求的 Rust 实现，验证安全逐字节读写路径。",
    },
    {
        "name": "WinRing0",
        "role": "端口 I/O 权限调研",
        "url": "https://github.com/GermanAizek/WinRing0",
        "desc": "端口 I/O 与 SMBus 访问权限、IOCTL 资料调研参考（最终优先使用系统已有 inpoutx64）。",
    },
    {
        "name": "OpenHardwareMonitor",
        "role": "硬件监控资料参考",
        "url": "https://github.com/openhardwaremonitor/openhardwaremonitor",
        "desc": "SuperIO 风扇/温度寄存器与硬件监控实现调研参考。",
    },
    {
        "name": "OpenRazer / OpenRazer-Win32",
        "role": "外设灯控调研",
        "url": "https://github.com/openrazer/openrazer",
        "desc": "开源外设灯控协议与 Windows 端口方案调研参考。",
    },
    {
        "name": "ckb-next",
        "role": "外设灯控调研",
        "url": "https://github.com/ckb-next/ckb-next",
        "desc": "键盘/鼠标灯效协议调研参考。",
    },
    {
        "name": "PawnIO",
        "role": "内核态 I/O 方案调研",
        "url": "https://pawnio.eu/",
        "desc": "内核态端口 I/O 方案评估参考；为保持零内核驱动，本项目未引入。",
    },
    {
        "name": "libusb / hidapi",
        "role": "USB/HID 方案调研",
        "url": "https://github.com/libusb/hidapi",
        "desc": "USB/HID 访问方案评估参考；最终采用 Win32 SetupAPI + hid.dll 原生封装以保留设备定制行为。",
    },
    {
        "name": "libe131",
        "role": "网络灯光协议调研",
        "url": "https://github.com/hhromic/libe131",
        "desc": "E1.31/sACN 网络 DMX 协议调研参考（本项目控制本机设备，未引入）。",
    },
    {
        "name": "NVFC",
        "role": "NVIDIA 控制库调研",
        "url": "https://github.com/graphitemaster/NVFC",
        "desc": "NVIDIA 监控/超频/风扇 C++ 库评估参考；本项目直接使用系统 NVML/NVAPI 以避免驱动兼容与冲突问题。",
    },
    {
        "name": "trcc-linux 协议资料",
        "role": "利民 LCD 协议表参考",
        "url": "",
        "desc": "利民水冷屏分辨率与线序旋转（base, invert）协议表参考，与 TRCC 保持一致。",
    },
    {
        "name": "设备厂商协议资料",
        "role": "外设协议分析",
        "url": "",
        "desc": "罗技 HID++ 2.0（LIGHTSPEED 0x8070）、SteelSeries Arctis GameBuds 0xB0/0xB7、Compx 2.4G 0x13/0x4A 等协议分析与实测资料。",
    },
]

THANKS = (
    "感谢 OpenRGB、OpenPyAURA、GccLite、Mushkin Lumina、DeetsRGB、dram-rgb、WinRing0、"
    "OpenHardwareMonitor、OpenRazer、ckb-next、PawnIO、libusb/hidapi、libe131、NVFC 等开源项目与社区资料，"
    "也感谢 Python、Microsoft Edge WebView2、NVIDIA、FanControl、SignalRGB、InpOut32、"
    "七彩虹 iGameCenter、华擎、利民、Pillow 与 FFmpeg 提供的软件与文档支持。"
    "没有这些公开的实现、协议资料与工具，本项目无法完成对整机硬件的直控与兼容。"
    "特别感谢深度求索（DeepSeek）的 DeepSeek-V4.1-Flash-1214 模型在项目代码实现、调试与文档整理过程中提供的辅助支持。"
)


def bump_version(version: str, kind: str) -> str:
    """按版本号规则递增版本号：major=重构，minor=新增功能，patch=修改功能。"""
    parts = [int(x) for x in str(version).strip().lstrip("vV").split(".")]
    while len(parts) < 3:
        parts.append(0)
    major, minor, patch = parts[:3]
    key = str(kind).strip().lower()
    if key in ("major", "refactor", "重构", "程序重构"):
        return f"{major + 1}.0.0"
    if key in ("minor", "feature", "feat", "新增功能"):
        return f"{major}.{minor + 1}.0"
    if key in ("patch", "fix", "修改功能"):
        return f"{major}.{minor}.{patch + 1}"
    raise ValueError(f"未知的版本递增类型: {kind}")


def _parse_changelog(text: str) -> List[Dict[str, Any]]:
    """把 CHANGELOG.md 解析为 [{version, tag, date, sections:[{title, items}]}]。"""
    releases: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    section: Optional[Dict[str, Any]] = None
    for raw in text.splitlines():
        line = raw.rstrip()
        heading = re.match(r"^##\s+v?(\d+\.\d+\.\d+)\b(.*)$", line)
        if heading:
            version = heading.group(1)
            rest = heading.group(2)
            date_match = re.search(r"(\d{4}-\d{2}-\d{2})", rest)
            current = {
                "version": version,
                "tag": f"v{version}",
                "date": date_match.group(1) if date_match else "",
                "title": re.sub(r"^[\s\-—–:：|()（）]+|[\s\-—–:：|()（）]+$", "", rest),
                "sections": [],
            }
            releases.append(current)
            section = None
            continue
        if current is None:
            continue
        group = re.match(r"^###\s+(.+?)\s*$", line)
        if group:
            section = {"title": group.group(1), "items": []}
            current["sections"].append(section)
            continue
        item = re.match(r"^\s*[-*]\s+(.+?)\s*$", line)
        if item:
            if section is None:
                section = {"title": "更新", "items": []}
                current["sections"].append(section)
            section["items"].append(item.group(1))
    return releases


def load_changelog(path: Optional[Path] = None) -> Dict[str, Any]:
    """读取 CHANGELOG.md，返回原始文本与解析后的版本列表（文件缺失时安全返回空内容）。"""
    target = Path(path) if path is not None else CHANGELOG_FILE
    try:
        raw = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        raw = ""
    return {"raw": raw, "releases": _parse_changelog(raw), "file": str(target)}


def about_payload() -> Dict[str, Any]:
    """「关于」页完整数据（供 /api/about 与测试使用）。"""
    changelog = load_changelog()
    return {
        "ok": True,
        "app": {"name": C.APP_NAME, "version": C.APP_VERSION},
        "version_rules": [dict(item) for item in VERSION_RULES],
        "used_projects": [dict(item) for item in USED_PROJECTS],
        "referenced_projects": [dict(item) for item in REFERENCED_PROJECTS],
        "thanks": THANKS,
        "changelog_file": changelog["file"],
        "changelog": changelog["raw"],
        "releases": changelog["releases"],
    }
