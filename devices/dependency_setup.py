"""首次开箱依赖检测、下载自动安装与手动路径配置。

依赖项：FFmpeg（水冷屏视频/媒体解码）与 Pillow（图像与字体增强）。
- 检测只检查环境变量、PATH 与常见安装路径，绝不遍历磁盘；
- 每个缺失依赖可「下载并自动安装」，下载期间持续监测速度，若低于
  100 KB/s 持续超过阈值时长，则停止自动下载并给出手动下载地址与路径提示；
- 也可手动填写依赖程序/安装包路径，自动验证并即时生效；
- 首次检查状态持久化在 preferences 的 dependency_setup.first_run_done。
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import shutil
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import constants as C, preferences

ROOT_DIR = Path(__file__).resolve().parents[1]
RUNTIME_DIR = ROOT_DIR / "runtime"
DEPS_DIR = RUNTIME_DIR / "deps"
DOWNLOADS_DIR = RUNTIME_DIR / "downloads"
FFMPEG_DIR = DEPS_DIR / "ffmpeg"
FFMPEG_INSTALLED = FFMPEG_DIR / "ffmpeg.exe"
PILLOW_DIR = DEPS_DIR / "pillow"

LOW_SPEED_LIMIT_BYTES = 100 * 1024
LOW_SPEED_SECONDS = 10.0
DOWNLOAD_CHUNK_SIZE = 64 * 1024
DOWNLOAD_UI_INTERVAL = 0.12

FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
FFMPEG_MANUAL_URL = "https://www.gyan.dev/ffmpeg/builds/"
FFMPEG_MANUAL_HINT = "安装或解压 FFmpeg 后，将 ffmpeg.exe 的完整路径粘贴到输入框，再点击「自动识别」"
FFMPEG_ENV_VARS = ("MXDEX_FFMPEG", "FFMPEG_PATH")
FFMPEG_COMMON_PATHS = (
    r"C:\Program Files\TRCCCAP\ffmpeg.exe",
    r"C:\ffmpeg\bin\ffmpeg.exe",
    r"D:\ffmpeg\bin\ffmpeg.exe",
)

PYPI_PILLOW_JSON = "https://pypi.org/pypi/Pillow/json"
PILLOW_MANUAL_URL = "https://pypi.org/project/Pillow/#files"
PILLOW_MANUAL_HINT = "安装 Pillow 后，将 .whl 安装包路径或包含 PIL 的目录（如 site-packages）粘贴到输入框，再点击「自动识别」"
PILLOW_ENV_VARS = ("MXDEX_PILLOW", "MXDEX_PILLOW_PATH", "PILLOW_PATH")

DEPENDENCY_ORDER = ("ffmpeg", "pillow")
DEPENDENCY_META: Dict[str, Dict[str, str]] = {
    "ffmpeg": {
        "name": "FFmpeg",
        "description": "水冷屏视频 / GIF 解码与转码（可选增强；缺失时视频播放不可用）",
        "kind": "program",
        "manual_hint": FFMPEG_MANUAL_HINT,
        "download_url": FFMPEG_URL,
        "manual_url": FFMPEG_MANUAL_URL,
    },
    "pillow": {
        "name": "Pillow（PIL）",
        "description": "水冷屏抗锯齿字体与图片 / GIF 解码（可选增强；缺失时退化为纯标准库渲染）",
        "kind": "python",
        "manual_hint": PILLOW_MANUAL_HINT,
        "download_url": PILLOW_MANUAL_URL,
        "manual_url": PILLOW_MANUAL_URL,
    },
}


class DownloadCancelled(Exception):
    """用户停止下载或改为手动下载。"""


class SlowDownloadError(Exception):
    def __init__(self, speed: float):
        super().__init__(f"download speed too low: {speed:.0f} B/s")
        self.speed = float(speed or 0.0)


def format_speed(bps: float) -> str:
    bps = max(0.0, float(bps or 0.0))
    if bps >= 1024 * 1024:
        return f"{bps / (1024 * 1024):.2f} MB/s"
    if bps >= 1024:
        return f"{bps / 1024:.1f} KB/s"
    return f"{bps:.0f} B/s"


def format_size(num: float) -> str:
    num = max(0.0, float(num or 0.0))
    if num >= 1024 * 1024:
        return f"{num / (1024 * 1024):.1f} MB"
    if num >= 1024:
        return f"{num / 1024:.0f} KB"
    return f"{num:.0f} B"


def _clean_path_text(raw: Any) -> str:
    text = str(raw or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()
    return text


def _expand_path(raw: Any) -> Optional[Path]:
    text = _clean_path_text(raw)
    if not text:
        return None
    try:
        return Path(os.path.expanduser(os.path.expandvars(text)))
    except (OSError, ValueError):
        return None


def _is_file(path: Optional[Path]) -> bool:
    try:
        return path is not None and path.is_file()
    except OSError:
        return False


def _is_dir(path: Optional[Path]) -> bool:
    try:
        return path is not None and path.is_dir()
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 检测（仅环境变量 / PATH / 常见路径）
# ---------------------------------------------------------------------------
def _resolve_ffmpeg_candidate(raw: Optional[Path]) -> Optional[Path]:
    if raw is None:
        return None
    if _is_file(raw):
        return raw
    if _is_dir(raw):
        for rel in ("ffmpeg.exe", Path("bin") / "ffmpeg.exe"):
            candidate = raw / rel
            if _is_file(candidate):
                return candidate
    return None


def _ffmpeg_candidates() -> List[Tuple[str, Path]]:
    items: List[Tuple[str, Path]] = []
    try:
        saved = _expand_path(preferences.dependency_path("ffmpeg"))
    except Exception:  # noqa: BLE001
        saved = None
    if saved is not None:
        items.append(("已保存路径", saved))
    for env_name in FFMPEG_ENV_VARS:
        raw = os.environ.get(env_name, "")
        if _clean_path_text(raw):
            p = _expand_path(raw)
            if p is not None:
                items.append((f"环境变量 {env_name}", p))
    try:
        which = shutil.which("ffmpeg")
    except Exception:  # noqa: BLE001
        which = None
    if which:
        items.append(("PATH 环境变量", Path(which)))
    for raw in FFMPEG_COMMON_PATHS:
        items.append(("常见路径", Path(raw)))
    items.append(("应用目录", ROOT_DIR / "bin" / "ffmpeg.exe"))
    items.append(("自动安装目录", FFMPEG_INSTALLED))
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        base = os.environ.get(env_name, "").strip()
        if base:
            root = Path(base)
            items.append(("常见路径", root / "ffmpeg" / "bin" / "ffmpeg.exe"))
            items.append(("常见路径", root / "ffmpeg" / "ffmpeg.exe"))
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        items.append(("常见路径", Path(local_app) / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe"))
    profile = os.environ.get("USERPROFILE", "").strip()
    if profile:
        items.append(("常见路径", Path(profile) / "scoop" / "shims" / "ffmpeg.exe"))
    return items


def detect_ffmpeg() -> Dict[str, Any]:
    for source, raw in _ffmpeg_candidates():
        resolved = _resolve_ffmpeg_candidate(raw)
        if resolved is not None:
            return {"found": True, "path": str(resolved), "source": source}
    return {"found": False, "path": "", "source": ""}


def _pillow_search_dir(raw: Optional[Path]) -> Optional[Path]:
    if raw is None or not _is_dir(raw):
        return None
    try:
        if raw.name.lower() == "pil" and (raw / "__init__.py").is_file():
            return raw.parent
        if (raw / "PIL" / "__init__.py").is_file():
            return raw
    except OSError:
        return None
    return None


def detect_pillow() -> Dict[str, Any]:
    try:
        saved = _expand_path(preferences.dependency_path("pillow"))
    except Exception:  # noqa: BLE001
        saved = None
    saved_dir = _pillow_search_dir(saved)
    if saved_dir is not None:
        return {"found": True, "path": str(saved_dir), "source": "已保存路径"}
    for env_name in PILLOW_ENV_VARS:
        raw = os.environ.get(env_name, "")
        if _clean_path_text(raw):
            env_dir = _pillow_search_dir(_expand_path(raw))
            if env_dir is not None:
                return {"found": True, "path": str(env_dir), "source": f"环境变量 {env_name}"}
    managed = _pillow_search_dir(PILLOW_DIR)
    if managed is not None:
        return {"found": True, "path": str(managed), "source": "自动安装目录"}
    try:
        spec = importlib.util.find_spec("PIL")
    except Exception:  # noqa: BLE001
        spec = None
    if spec is not None:
        path = ""
        locs = getattr(spec, "submodule_search_locations", None)
        try:
            if locs:
                path = str(Path(list(locs)[0]).parent)
        except Exception:  # noqa: BLE001
            path = ""
        if not path:
            origin = getattr(spec, "origin", "") or ""
            path = str(Path(origin).parent.parent) if origin else "PIL"
        return {"found": True, "path": path, "source": "Python 环境"}
    return {"found": False, "path": "", "source": ""}


def _detect(dep_id: str) -> Dict[str, Any]:
    if dep_id == "ffmpeg":
        return detect_ffmpeg()
    if dep_id == "pillow":
        return detect_pillow()
    raise ValueError(f"未知依赖: {dep_id}")


# ---------------------------------------------------------------------------
# Pillow 手动路径/自动安装后的即时生效
# ---------------------------------------------------------------------------
def activate_pillow_dir(base_dir: Path, saved: bool = False) -> str:
    base = _pillow_search_dir(base_dir)
    if base is None:
        raise ValueError("该路径下未找到 PIL 包（应为包含 PIL 文件夹的目录或 PIL 目录本身）")
    text = str(base)
    if text not in sys.path:
        sys.path.insert(0, text)
    importlib.invalidate_caches()
    try:
        image = importlib.import_module("PIL.Image")
        image_draw = importlib.import_module("PIL.ImageDraw")
        image_enhance = importlib.import_module("PIL.ImageEnhance")
        image_font = importlib.import_module("PIL.ImageFont")
        importlib.import_module("PIL")
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"该路径无法导入 Pillow：{exc}") from exc
    try:
        from . import lcd_render
        lcd_render.Image = image
        lcd_render.ImageDraw = image_draw
        lcd_render.ImageEnhance = image_enhance
        lcd_render.ImageFont = image_font
        lcd_render.HAS_PIL = True
    except Exception:  # noqa: BLE001 - 渲染模块尚未加载时忽略
        pass
    if saved:
        preferences.set_dependency_path("pillow", text)
    return text


def _safe_extract_wheel(whl_path: Path, dest_dir: Path) -> None:
    with zipfile.ZipFile(whl_path) as zf:
        names = zf.namelist()
        if not any(n.replace("\\", "/").startswith("PIL/") for n in names):
            raise RuntimeError("安装包中未找到 PIL 包")
        base_resolved = dest_dir.resolve()
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if not name:
                continue
            target = (dest_dir / name).resolve()
            try:
                target.relative_to(base_resolved)
            except ValueError:
                raise RuntimeError("安装包包含非法路径，已拒绝解压") from None
            if name.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)


# ---------------------------------------------------------------------------
# 下载 / 自动安装管理
# ---------------------------------------------------------------------------
class DependencySetupManager:
    def __init__(self, low_speed_limit: int = LOW_SPEED_LIMIT_BYTES,
                 low_speed_seconds: float = LOW_SPEED_SECONDS):
        self.low_speed_limit = max(1, int(low_speed_limit))
        self.low_speed_seconds = max(0.1, float(low_speed_seconds))
        self._lock = threading.RLock()
        self._states: Dict[str, Dict[str, Any]] = {}
        self._threads: Dict[str, threading.Thread] = {}
        self._cancels: Dict[str, threading.Event] = {}
        self._tokens: Dict[str, object] = {}

    def _update(self, dep_id: str, token: object, **fields: Any) -> None:
        with self._lock:
            if self._tokens.get(dep_id) is not token:
                return
            state = self._states.setdefault(dep_id, {})
            state.update(fields)

    def _item_payload(self, dep_id: str) -> Dict[str, Any]:
        meta = DEPENDENCY_META[dep_id]
        info = _detect(dep_id)
        with self._lock:
            rt = dict(self._states.get(dep_id) or {})
        status = str(rt.get("status") or "missing")
        found = bool(info.get("found"))
        if found and status not in ("downloading", "installing"):
            status = "ready"
        if not found and status == "ready":
            status = "missing"
        progress = 100.0 if found else 0.0
        if status in ("downloading", "installing"):
            progress = float(rt.get("progress") or 0.0)
        return {
            "id": dep_id,
            "name": meta["name"],
            "description": meta["description"],
            "kind": meta["kind"],
            "manual_hint": meta["manual_hint"],
            "manual_url": meta["manual_url"],
            "download_url": str(rt.get("url") or meta["download_url"]),
            "found": found,
            "path": str(info.get("path", "")) if found else str(rt.get("path") or ""),
            "source": str(info.get("source", "")) if found else "",
            "status": status,
            "progress": round(max(0.0, min(100.0, progress)), 1),
            "downloaded": int(rt.get("downloaded") or 0),
            "total": int(rt.get("total") or 0),
            "speed": float(rt.get("speed") or 0.0),
            "speed_text": str(rt.get("speed_text") or ""),
            "message": str(rt.get("message") or ""),
        }

    def snapshot(self) -> Dict[str, Any]:
        settings = preferences.dependency_setup_state()
        items = [self._item_payload(dep_id) for dep_id in DEPENDENCY_ORDER]
        missing = [it["id"] for it in items if not it["found"]]
        all_ready = not missing
        first_run = not bool(settings.get("first_run_done"))
        if first_run and all_ready:
            preferences.set_dependency_setup_done(True)
            first_run = False
        any_downloading = any(it["status"] in ("downloading", "installing") for it in items)
        return {
            "first_run": first_run,
            "all_ready": all_ready,
            "missing": missing,
            "any_downloading": any_downloading,
            "low_speed_limit": self.low_speed_limit,
            "low_speed_seconds": self.low_speed_seconds,
            "items": items,
        }

    def refresh(self) -> Dict[str, Any]:
        """重新自动识别：清除上次失败/低速/手动/取消提示状态。"""
        with self._lock:
            for dep_id in DEPENDENCY_ORDER:
                state = self._states.get(dep_id)
                if state and state.get("status") in ("error", "cancelled", "slow", "manual"):
                    self._tokens[dep_id] = object()
                    self._states[dep_id] = {"status": "missing", "message": ""}
        return self.snapshot()

    # ---------------- 下载 ----------------
    def _download_file(self, dep_id: str, token: object, url: str, dest: Path,
                       cancel: threading.Event) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(
            url, headers={"User-Agent": f"MXDexDeviceController/{C.APP_VERSION}"}
        )
        timeout = max(0.2, min(2.0, self.low_speed_seconds / 2.0))
        sample_period = max(0.05, min(0.5, self.low_speed_seconds / 3.0))
        clock = time.monotonic
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                total = 0
                try:
                    total = int(resp.headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    total = 0
                reader = getattr(resp, "read1", None) or resp.read
                downloaded = 0
                last_sample_t = clock()
                last_sample_bytes = 0
                low_since: Optional[float] = None
                last_ui = 0.0
                speed = 0.0
                self._update(dep_id, token, status="downloading", downloaded=0, total=total,
                             progress=0.0, speed=0.0, speed_text="", message="正在下载…")
                with dest.open("wb") as fh:
                    while True:
                        if cancel.is_set():
                            raise DownloadCancelled()
                        timed_out = False
                        try:
                            chunk = reader(DOWNLOAD_CHUNK_SIZE)
                        except (TimeoutError, socket.timeout):
                            chunk = None
                            timed_out = True
                        now = clock()
                        if chunk == b"":
                            break
                        if chunk:
                            fh.write(chunk)
                            downloaded += len(chunk)
                        if now - last_sample_t >= sample_period or timed_out:
                            dt = max(1e-6, now - last_sample_t)
                            speed = max(0.0, (downloaded - last_sample_bytes) / dt)
                            last_sample_t = now
                            last_sample_bytes = downloaded
                            if speed < self.low_speed_limit:
                                if low_since is None:
                                    low_since = now
                                elif now - low_since >= self.low_speed_seconds:
                                    raise SlowDownloadError(speed)
                            else:
                                low_since = None
                        if now - last_ui >= DOWNLOAD_UI_INTERVAL or timed_out or chunk is None:
                            pct = (downloaded / total * 100.0) if total > 0 else 0.0
                            self._update(
                                dep_id, token, downloaded=downloaded, total=total,
                                progress=min(99.9, max(0.0, pct)), speed=speed,
                                speed_text=format_speed(speed),
                                message=(f"正在下载 {format_size(downloaded)}"
                                         + (f" / {format_size(total)}" if total > 0 else "")
                                         + f" · {format_speed(speed)}"),
                            )
                            last_ui = now
                if downloaded <= 0:
                    raise RuntimeError("下载内容为空")
                return downloaded
        except BaseException:
            try:
                dest.unlink()
            except OSError:
                pass
            raise

    def _resolve_pillow_wheel(self) -> Tuple[str, str]:
        request = urllib.request.Request(
            PYPI_PILLOW_JSON, headers={"User-Agent": f"MXDexDeviceController/{C.APP_VERSION}"}
        )
        with urllib.request.urlopen(request, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        files = data.get("urls") or []
        tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
        best: Optional[Tuple[int, str, str]] = None
        for item in files:
            filename = str(item.get("filename") or "")
            low = filename.lower()
            if item.get("packagetype") != "bdist_wheel":
                continue
            if not low.endswith("win_amd64.whl") or not low.startswith("pillow-"):
                continue
            if f"-{tag}-" in low:
                score = 3
            elif "-abi3-" in low:
                score = 2
            elif "-py3-" in low:
                score = 1
            else:
                continue
            url = str(item.get("url") or "")
            if url and (best is None or score > best[0]):
                best = (score, url, filename)
        if best is None:
            raise RuntimeError("未在 PyPI 找到适配当前 Python 版本的 Pillow Windows 安装包")
        return best[1], best[2]

    def _install_ffmpeg_zip(self, zip_path: Path) -> str:
        try:
            with zipfile.ZipFile(zip_path) as zf:
                names = [n for n in zf.namelist()
                         if n.replace("\\", "/").lower().endswith("ffmpeg.exe")]
                if not names:
                    raise RuntimeError("下载的压缩包中未找到 ffmpeg.exe")
                match = next(
                    (n for n in names if "/bin/" in n.replace("\\", "/").lower()),
                    names[0],
                )
                FFMPEG_DIR.mkdir(parents=True, exist_ok=True)
                tmp = FFMPEG_DIR / "ffmpeg.exe.tmp"
                with zf.open(match) as src, tmp.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                if tmp.stat().st_size <= 0:
                    tmp.unlink(missing_ok=True)
                    raise RuntimeError("解压得到的 ffmpeg.exe 为空")
                os.replace(tmp, FFMPEG_INSTALLED)
                return str(FFMPEG_INSTALLED)
        except zipfile.BadZipFile as exc:
            raise RuntimeError("下载的 FFmpeg 压缩包无效") from exc

    def _install_pillow_whl(self, whl_path: Path) -> str:
        PILLOW_DIR.parent.mkdir(parents=True, exist_ok=True)
        tmp_dir = PILLOW_DIR.with_name(PILLOW_DIR.name + ".tmp")
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            _safe_extract_wheel(whl_path, tmp_dir)
            if not (tmp_dir / "PIL" / "__init__.py").is_file():
                raise RuntimeError("Pillow 安装包内容不完整")
            if PILLOW_DIR.exists():
                shutil.rmtree(PILLOW_DIR, ignore_errors=True)
            os.replace(tmp_dir, PILLOW_DIR)
            return str(PILLOW_DIR)
        except zipfile.BadZipFile as exc:
            raise RuntimeError("下载的 Pillow 安装包无效") from exc
        finally:
            if tmp_dir.exists():
                shutil.rmtree(tmp_dir, ignore_errors=True)

    def _run_install(self, dep_id: str, token: object, cancel: threading.Event) -> None:
        meta = DEPENDENCY_META[dep_id]
        try:
            if dep_id == "ffmpeg":
                url, filename = meta["download_url"], "ffmpeg-release-essentials.zip"
            else:
                url, filename = self._resolve_pillow_wheel()
            self._update(dep_id, token, status="downloading", url=url,
                         message="正在连接下载服务器…", progress=0.0, downloaded=0,
                         total=0, speed=0.0, speed_text="")
            dest = DOWNLOADS_DIR / filename
            self._download_file(dep_id, token, url, dest, cancel)
            if cancel.is_set():
                raise DownloadCancelled()
            self._update(dep_id, token, status="installing", message="下载完成，正在安装…",
                         progress=100.0, speed=0.0, speed_text="")
            if dep_id == "ffmpeg":
                saved = self._install_ffmpeg_zip(dest)
            else:
                saved = self._install_pillow_whl(dest)
                activate_pillow_dir(Path(saved), saved=True)
            try:
                dest.unlink()
            except OSError:
                pass
            info = _detect(dep_id)
            if not info.get("found"):
                raise RuntimeError("安装完成后仍未检测到依赖，请手动填写程序路径")
            preferences.set_dependency_path(dep_id, saved)
            self._update(dep_id, token, status="done", progress=100.0, speed=0.0,
                         speed_text="", downloaded=0, total=0, path=saved,
                         message=f"{meta['name']} 自动下载并安装完成")
        except SlowDownloadError as exc:
            self._update(
                dep_id, token, status="slow", speed=0.0, speed_text="",
                url=meta["manual_url"],
                message=(f"下载速度持续低于 {max(1, self.low_speed_limit // 1024)} KB/s"
                         f"（当前 {format_speed(exc.speed)}），已停止自动下载。请点击「手动下载」获取"
                         f"{meta['name']}，安装完成后将对应程序路径粘贴到下方输入框，再点击「自动识别」。"),
            )
        except DownloadCancelled:
            pass
        except Exception as exc:  # noqa: BLE001
            self._update(
                dep_id, token, status="error", speed=0.0, speed_text="",
                url=meta["manual_url"],
                message=(f"{meta['name']} 自动下载/安装失败：{exc}。请点击「手动下载」或手动填写依赖程序路径。"),
            )

    def start_install(self, dep_id: str) -> Dict[str, Any]:
        if dep_id not in DEPENDENCY_META:
            raise ValueError(f"未知依赖: {dep_id}")
        if _detect(dep_id).get("found"):
            return self.snapshot()
        with self._lock:
            thread = self._threads.get(dep_id)
            if thread is not None and thread.is_alive():
                busy = True
            else:
                busy = False
                token = object()
                cancel = threading.Event()
                self._tokens[dep_id] = token
                self._cancels[dep_id] = cancel
                self._states[dep_id] = {
                    "status": "downloading",
                    "progress": 0.0,
                    "downloaded": 0,
                    "total": 0,
                    "speed": 0.0,
                    "speed_text": "",
                    "message": "正在准备下载…",
                    "path": "",
                    "url": DEPENDENCY_META[dep_id]["download_url"],
                }
                thread = threading.Thread(
                    target=self._run_install, args=(dep_id, token, cancel),
                    name=f"dsetup-{dep_id}", daemon=True,
                )
                self._threads[dep_id] = thread
        if not busy:
            thread.start()
        return self.snapshot()

    def start_install_all(self) -> Dict[str, Any]:
        for dep_id in DEPENDENCY_ORDER:
            if not _detect(dep_id).get("found"):
                try:
                    self.start_install(dep_id)
                except Exception:  # noqa: BLE001
                    pass
        return self.snapshot()

    def cancel_download(self, dep_id: str) -> Dict[str, Any]:
        if dep_id not in DEPENDENCY_META:
            raise ValueError(f"未知依赖: {dep_id}")
        with self._lock:
            cancel = self._cancels.get(dep_id)
            if cancel is not None:
                cancel.set()
            thread = self._threads.get(dep_id)
            if thread is not None and thread.is_alive():
                self._tokens[dep_id] = object()
                prev = self._states.get(dep_id) or {}
                self._states[dep_id] = {**prev, "status": "cancelled", "speed": 0.0,
                                        "speed_text": "", "message": "已停止下载"}
        return self.snapshot()

    def manual_download(self, dep_id: str) -> Dict[str, Any]:
        if dep_id not in DEPENDENCY_META:
            raise ValueError(f"未知依赖: {dep_id}")
        meta = DEPENDENCY_META[dep_id]
        with self._lock:
            cancel = self._cancels.get(dep_id)
            if cancel is not None:
                cancel.set()
            self._tokens[dep_id] = object()
            prev = self._states.get(dep_id) or {}
            self._states[dep_id] = {
                **prev,
                "status": "manual",
                "speed": 0.0,
                "speed_text": "",
                "url": meta["manual_url"],
                "message": f"{meta['name']} 自动下载已停止。{meta['manual_hint']}",
            }
        try:
            opened = bool(webbrowser.open(meta["manual_url"]))
        except Exception:  # noqa: BLE001
            opened = False
        message = (
            f"已停止 {meta['name']} 自动下载并打开下载页面；安装完成后请将程序路径粘贴到输入框，再点击「自动识别」"
            if opened else
            f"已停止 {meta['name']} 自动下载；请手动访问 {meta['manual_url']} 下载并安装，"
            f"完成后将程序路径粘贴到输入框，再点击「自动识别」"
        )
        return {
            "dependencies": self.snapshot(),
            "message": message,
            "url": meta["manual_url"],
            "manual_hint": meta["manual_hint"],
        }

    def _install_or_link_pillow(self, path: Path) -> Tuple[str, str]:
        if _is_file(path) and path.suffix.lower() == ".whl":
            saved = self._install_pillow_whl(path)
            activate_pillow_dir(Path(saved), saved=True)
            return saved, f"Pillow 安装包已解压并识别：{saved}"
        base = _pillow_search_dir(path)
        if base is None:
            raise ValueError("未找到 Pillow：请粘贴 *.whl 安装包路径，或包含 PIL 文件夹的目录（如 site-packages）")
        saved = activate_pillow_dir(base, saved=True)
        return saved, f"Pillow 路径已保存并识别：{saved}"

    def set_manual_path(self, dep_id: str, raw_path: Any) -> Dict[str, Any]:
        if dep_id not in DEPENDENCY_META:
            raise ValueError(f"未知依赖: {dep_id}")
        path = _expand_path(raw_path)
        if path is None:
            raise ValueError("请输入依赖程序路径")
        if dep_id == "ffmpeg":
            resolved = _resolve_ffmpeg_candidate(path)
            if resolved is None:
                raise ValueError(f"未找到 ffmpeg.exe：{path}（请粘贴 ffmpeg.exe 的完整路径或所在目录）")
            saved = preferences.set_dependency_path("ffmpeg", str(resolved))
            message = f"FFmpeg 路径已保存并识别：{saved}"
        else:
            saved, message = self._install_or_link_pillow(path)
        with self._lock:
            self._tokens[dep_id] = object()
            prev = self._states.get(dep_id) or {}
            self._states[dep_id] = {**prev, "status": "missing", "message": message,
                                    "path": saved, "speed": 0.0, "speed_text": ""}
        return {"dependencies": self.snapshot(), "message": message, "path": saved}


_manager: Optional[DependencySetupManager] = None
_manager_lock = threading.Lock()


def get_manager() -> DependencySetupManager:
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = DependencySetupManager()
        return _manager


def reset_manager() -> None:
    """仅供测试重置单例。"""
    global _manager
    with _manager_lock:
        _manager = None
