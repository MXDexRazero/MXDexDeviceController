"""运行依赖检查与路径解析（只读检查，不修改硬件或设备配置）。"""
from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import preferences

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = PROJECT_ROOT / "bin"
HOST_EXE = BIN_DIR / "MXDexWebViewHost.exe"
LOADER_DLL = BIN_DIR / "WebView2Loader.dll"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

FFMPEG_CANDIDATES = (
    r"C:\Program Files\TRCCCAP\ffmpeg.exe",
    r"C:\ffmpeg\bin\ffmpeg.exe",
    r"D:\ffmpeg\bin\ffmpeg.exe",
)
INPOUT_CANDIDATES = (
    PROJECT_ROOT / "inpoutx64.dll",
    Path(r"C:\Program Files\iGameCenter\inpoutx64.dll"),
    Path(r"C:\Program Files (x86)\iGameCenter\inpoutx64.dll"),
    Path(r"C:\Windows\System32\inpoutx64.dll"),
    Path(r"C:\Windows\inpoutx64.dll"),
)

DEPENDENCY_CATALOG: List[Dict[str, Any]] = [
    {
        "key": "python",
        "name": "Python 运行时",
        "description": "程序核心运行环境（要求 Python 3.9 及以上）",
        "required": True,
        "configurable": False,
        "default_hint": "使用当前运行本程序的 Python 解释器",
    },
    {
        "key": "webview2",
        "name": "WebView2 原生宿主",
        "description": "可视化控制面板所需的 MXDexWebViewHost.exe、WebView2Loader.dll 与系统 WebView2 Runtime",
        "required": True,
        "configurable": False,
        "default_hint": "项目 bin 目录与 Windows 系统 WebView2 Runtime",
    },
    {
        "key": "pillow",
        "name": "Pillow（PIL）",
        "description": "可选依赖：水冷屏图片/GIF 解码与抗锯齿字体渲染；缺失时退化为内置渲染",
        "required": False,
        "configurable": False,
        "default_hint": "当前 Python 环境的 site-packages",
    },
    {
        "key": "ffmpeg",
        "name": "ffmpeg",
        "description": "可选依赖：水冷屏视频播放解码，以及无 Pillow 时的图片/JPEG 转码",
        "required": False,
        "configurable": True,
        "default_hint": "环境变量 MXDEX_FFMPEG、PATH、TRCCCAP 目录或 C:\\ffmpeg\\bin",
    },
    {
        "key": "nvidia_smi",
        "name": "nvidia-smi",
        "description": "可选依赖：NVIDIA 显卡温度 / 占用率 / 显存 / 频率遥测（任务栏监控与风扇温控参考）",
        "required": False,
        "configurable": True,
        "default_hint": "PATH 或 C:\\Windows\\System32\\nvidia-smi.exe",
    },
    {
        "key": "nvml",
        "name": "nvml.dll",
        "description": "可选依赖：NVIDIA 显卡驱动 NVML 接口（GPU 超频调校）",
        "required": False,
        "configurable": True,
        "default_hint": "C:\\Windows\\System32\\nvml.dll（由 NVIDIA 驱动安装）",
    },
    {
        "key": "inpoutx64",
        "name": "inpoutx64.dll",
        "description": "可选依赖：主板风扇 PWM 直控、内存灯控与内存温度读取的端口 I/O 驱动",
        "required": False,
        "configurable": True,
        "default_hint": "项目根目录、iGameCenter 目录或 C:\\Windows\\System32",
    },
]

_CATALOG_BY_KEY = {item["key"]: item for item in DEPENDENCY_CATALOG}


def dependency_name(key: str) -> str:
    item = _CATALOG_BY_KEY.get(key)
    return str(item["name"]) if item else key


def _first_file(candidates: List[Any]) -> Optional[str]:
    for cand in candidates:
        if not cand:
            continue
        try:
            path = Path(str(cand))
            if path.is_file():
                return str(path)
        except OSError:
            continue
    return None


def resolve_ffmpeg() -> Optional[str]:
    try:
        configured = preferences.dependency_path("ffmpeg")
        if configured and Path(configured).is_file():
            return configured
    except Exception:  # noqa: BLE001
        pass
    env = os.environ.get("MXDEX_FFMPEG")
    if env and Path(env).is_file():
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    return _first_file(list(FFMPEG_CANDIDATES))


def resolve_nvidia_smi() -> Optional[str]:
    try:
        configured = preferences.dependency_path("nvidia_smi")
        if configured and Path(configured).is_file():
            return configured
    except Exception:  # noqa: BLE001
        pass
    found = shutil.which("nvidia-smi")
    if found:
        return found
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    return _first_file([
        Path(system_root) / "System32" / "nvidia-smi.exe",
        Path(system_root) / "Sysnative" / "nvidia-smi.exe",
    ])


def resolve_nvml() -> Optional[str]:
    try:
        configured = preferences.dependency_path("nvml")
        if configured and Path(configured).is_file():
            return configured
    except Exception:  # noqa: BLE001
        pass
    system_root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
    return _first_file([system_root / "System32" / "nvml.dll"])


def resolve_inpoutx64() -> Optional[str]:
    candidates: List[Any] = []
    try:
        configured = preferences.dependency_path("inpoutx64")
        if configured:
            candidates.append(configured)
    except Exception:  # noqa: BLE001
        pass
    candidates.extend(INPOUT_CANDIDATES)
    return _first_file(candidates)


def _webview2_runtime_version() -> str:
    if sys.platform != "win32":
        return ""
    try:
        import winreg
    except Exception:  # noqa: BLE001
        return ""
    subkeys = (
        r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
        r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
    )
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for sub in subkeys:
            try:
                with winreg.OpenKey(root, sub) as key:
                    pv, _ = winreg.QueryValueEx(key, "pv")
                    if pv and str(pv) not in ("", "0.0.0.0"):
                        return str(pv)
            except OSError:
                continue
    return ""


def _check_python(item: Dict[str, Any]) -> Dict[str, Any]:
    version = tuple(sys.version_info[:2])
    ok = version >= (3, 9)
    detail = f"Python {platform.python_version()} · {sys.executable or '未知解释器'}"
    return {
        **item,
        "status": "ok" if ok else "error",
        "found": ok,
        "path": sys.executable or "",
        "configured_path": "",
        "detail": detail if ok else detail + "（版本过低，需要 3.9 及以上）",
        "hint": "" if ok else "请安装 Python 3.9 或更高版本后重新启动程序",
    }


def _check_webview2(item: Dict[str, Any]) -> Dict[str, Any]:
    host_ok = HOST_EXE.is_file()
    loader_ok = LOADER_DLL.is_file()
    runtime = _webview2_runtime_version()
    missing: List[str] = []
    if not host_ok:
        missing.append("bin\\MXDexWebViewHost.exe")
    if not loader_ok:
        missing.append("bin\\WebView2Loader.dll")
    if sys.platform == "win32" and not runtime:
        missing.append("系统 WebView2 Runtime")
    ok = not missing
    parts = [f"宿主：{'已找到' if host_ok else '缺失'}（{HOST_EXE}）",
             f"Loader：{'已找到' if loader_ok else '缺失'}",
             f"WebView2 Runtime：{runtime or ('已找到' if sys.platform != 'win32' else '未检测到')}"]
    return {
        **item,
        "status": "ok" if ok else "missing",
        "found": ok,
        "path": str(HOST_EXE) if host_ok else "",
        "configured_path": "",
        "detail": " · ".join(parts) + (f" · 缺失：{', '.join(missing)}" if missing else ""),
        "hint": "" if ok else "请恢复项目 bin 目录中的宿主文件，或安装 Microsoft Edge WebView2 Runtime",
    }


def _check_pillow(item: Dict[str, Any]) -> Dict[str, Any]:
    found = False
    detail = ""
    path = ""
    try:
        spec = importlib.util.find_spec("PIL")
        if spec is not None:
            found = True
            path = str(spec.origin or "")
            try:
                import PIL  # type: ignore
                version = getattr(PIL, "__version__", "")
            except Exception:  # noqa: BLE001
                version = ""
            detail = f"Pillow {version}".strip() if version else "已安装 Pillow"
        else:
            detail = "未安装（图片/GIF 与抗锯齿字体使用内置退化渲染）"
    except Exception as exc:  # noqa: BLE001
        detail = f"检测失败：{exc}"
    return {
        **item,
        "status": "ok" if found else "missing",
        "found": found,
        "path": path,
        "configured_path": "",
        "detail": detail,
        "hint": "" if found else "可选：安装 Pillow 可提升水冷屏图片/GIF 与字体渲染效果",
    }


def _check_executable(item: Dict[str, Any], resolver, probe: bool = True) -> Dict[str, Any]:
    key = item["key"]
    try:
        configured = preferences.dependency_path(key)
    except Exception:  # noqa: BLE001
        configured = ""
    resolved = resolver()
    if resolved:
        detail = f"已找到：{resolved}"
        if probe:
            try:
                out = subprocess.run(
                    [resolved, "-version"] if key == "ffmpeg" else [resolved],
                    capture_output=True, text=True, timeout=2,
                    creationflags=CREATE_NO_WINDOW,
                )
                if key == "ffmpeg":
                    first = next((ln.strip() for ln in (out.stdout or "").splitlines() if ln.strip()), "")
                    if first:
                        detail += f"（{first[:80]}）"
            except Exception:  # noqa: BLE001
                pass
        return {
            **item,
            "status": "ok",
            "found": True,
            "path": resolved,
            "configured_path": configured,
            "detail": detail,
            "hint": "",
        }
    missing_detail = {
        "ffmpeg": "未检测到 ffmpeg（视频播放 / 无 Pillow 时转码不可用）",
        "nvidia_smi": "未检测到 nvidia-smi（NVIDIA 显卡温度 / 占用率 / 频率遥测不可用）",
    }.get(key, "未检测到")
    hint = {
        "ffmpeg": "可选：安装 ffmpeg 并加入 PATH，或在上方填写 ffmpeg.exe 完整路径",
        "nvidia_smi": "可选：安装 NVIDIA 显卡驱动，或在上方填写 nvidia-smi.exe 完整路径",
    }.get(key, "")
    return {
        **item,
        "status": "missing",
        "found": False,
        "path": "",
        "configured_path": configured,
        "detail": missing_detail + (f"（当前自定义路径：{configured}）" if configured else ""),
        "hint": hint,
    }


def _check_library(item: Dict[str, Any], resolver) -> Dict[str, Any]:
    key = item["key"]
    try:
        configured = preferences.dependency_path(key)
    except Exception:  # noqa: BLE001
        configured = ""
    resolved = resolver()
    if resolved:
        return {
            **item,
            "status": "ok",
            "found": True,
            "path": resolved,
            "configured_path": configured,
            "detail": f"已找到：{resolved}",
            "hint": "",
        }
    name = item["name"]
    missing_detail = {
        "nvml": "未检测到 nvml.dll（GPU 超频与 NVIDIA 遥测不可用）",
        "inpoutx64": "未检测到 inpoutx64.dll（风扇 PWM 直控 / 内存灯控与内存温度不可用）",
    }.get(key, f"未检测到 {name}")
    hint = "可选：安装对应显卡/主板厂商驱动或工具，或在上方填写 DLL 完整路径"
    return {
        **item,
        "status": "missing",
        "found": False,
        "path": "",
        "configured_path": configured,
        "detail": missing_detail + (f"（当前自定义路径：{configured}）" if configured else ""),
        "hint": hint,
    }


_CHECKERS = {
    "python": _check_python,
    "webview2": _check_webview2,
    "pillow": _check_pillow,
    "ffmpeg": lambda item: _check_executable(item, resolve_ffmpeg),
    "nvidia_smi": lambda item: _check_executable(item, resolve_nvidia_smi, probe=False),
    "nvml": lambda item: _check_library(item, resolve_nvml),
    "inpoutx64": lambda item: _check_library(item, resolve_inpoutx64),
}


def check_all() -> Dict[str, Any]:
    """检查所有运行依赖，返回 {items, summary}；任何单项失败都不会抛出异常。"""
    items: List[Dict[str, Any]] = []
    for base in DEPENDENCY_CATALOG:
        item = dict(base)
        checker = _CHECKERS.get(item["key"])
        try:
            result = checker(item) if checker else {
                **item, "status": "error", "found": False, "path": "",
                "configured_path": "", "detail": "未实现该依赖检查项", "hint": "",
            }
        except Exception as exc:  # noqa: BLE001
            result = {
                **item, "status": "error", "found": False, "path": "",
                "configured_path": "", "detail": f"检查失败：{exc}", "hint": "",
            }
        items.append(result)
    total = len(items)
    ok_count = sum(1 for it in items if it["status"] == "ok")
    missing_required = sum(1 for it in items if it["status"] != "ok" and it.get("required"))
    missing_optional = sum(1 for it in items if it["status"] != "ok" and not it.get("required"))
    return {
        "items": items,
        "summary": {
            "total": total,
            "ok": ok_count,
            "missing_required": missing_required,
            "missing_optional": missing_optional,
            "missing": missing_required + missing_optional,
        },
    }
