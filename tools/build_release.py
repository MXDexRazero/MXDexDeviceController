#!/usr/bin/env python3
"""构建 MDC 的便携包（zip）与 Windows 安装包（Inno Setup）。

仅使用 Python 标准库；在仓库根目录运行：
    python tools/build_release.py

产物输出到 dist/：
    MDC-v<版本>-portable.zip   便携包（内置 Python 3.14.7 embeddable）
    MDC-v<版本>-setup.exe      Windows 安装包（需本机已安装 Inno Setup 6）
    SHA256SUMS.txt             两个附件的 SHA-256
    release-notes.md           GitHub Release 说明
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
PYTHON_EMBED_VERSION = "3.14.7"
PYTHON_EMBED_URL = (
    "https://www.python.org/ftp/python/"
    f"{PYTHON_EMBED_VERSION}/python-{PYTHON_EMBED_VERSION}-embed-amd64.zip"
)
RELEASE_PREFIX = "MDC"
APP_ID_GUID = "8E6F2C1D-7B4A-4F3E-9A21-5C0D9E8B7A64"


def read_version(root: Path) -> str:
    text = (root / "devices" / "constants.py").read_text(encoding="utf-8")
    match = re.search(r'^APP_VERSION\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
    if not match:
        raise SystemExit("无法从 devices/constants.py 解析 APP_VERSION")
    version = match.group(1).strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit(f"非法 APP_VERSION: {version}")
    return version


def run(cmd: list, cwd: Optional[Path] = None) -> subprocess.CompletedProcess:
    print("+", " ".join(str(x) for x in cmd))
    return subprocess.run(
        [str(x) for x in cmd],
        cwd=str(cwd) if cwd else None,
        check=True,
    )


def git_short_sha(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()
    except Exception:
        return ""


def export_tracked_app(root: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    archive = dest.parent / "source.zip"
    run(["git", "-C", str(root), "archive", "--format=zip", "-o", str(archive), "HEAD"])
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(dest)
    archive.unlink(missing_ok=True)


def ensure_python_embed_zip(out_dir: Path, explicit: Optional[str]) -> Path:
    candidate = explicit or os.environ.get("MDC_PYTHON_EMBED_ZIP", "").strip()
    if candidate:
        path = Path(candidate).expanduser().resolve()
        if not path.is_file():
            raise SystemExit(f"找不到内嵌 Python 压缩包: {path}")
        return path
    cache_dir = out_dir / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = cache_dir / f"python-{PYTHON_EMBED_VERSION}-embed-amd64.zip"
    if cached.is_file() and cached.stat().st_size > 1_000_000:
        print(f"使用缓存的内嵌 Python: {cached}")
        return cached
    tmp = cached.with_suffix(".zip.part")
    last_error: Optional[Exception] = None
    for attempt in range(1, 4):
        try:
            print(f"下载内嵌 Python {PYTHON_EMBED_VERSION}（第 {attempt} 次）: {PYTHON_EMBED_URL}")
            req = urllib.request.Request(PYTHON_EMBED_URL, headers={"User-Agent": "MDC-build-release"})
            with urllib.request.urlopen(req, timeout=180) as resp, tmp.open("wb") as fh:
                shutil.copyfileobj(resp, fh)
            if tmp.stat().st_size < 1_000_000:
                raise RuntimeError("下载文件过小")
            tmp.replace(cached)
            return cached
        except (urllib.error.URLError, OSError, RuntimeError) as exc:
            last_error = exc
            tmp.unlink(missing_ok=True)
            time.sleep(3)
    raise SystemExit(f"下载内嵌 Python 失败: {last_error}")


def extract_embed(embed_zip: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(embed_zip) as zf:
        zf.extractall(dest)
    if not (dest / "python.exe").is_file() or not (dest / "pythonw.exe").is_file():
        raise SystemExit(f"内嵌 Python 压缩包缺少 python.exe / pythonw.exe: {embed_zip}")


def write_launchers(portable_root: Path) -> None:
    panel = (
        "@echo off\r\n"
        'cd /d "%~dp0"\r\n'
        'start "" "%~dp0pythonw.exe" "%~dp0MXDexDeviceController.py" panel\r\n'
    )
    console = (
        "@echo off\r\n"
        'cd /d "%~dp0"\r\n'
        '"%~dp0python.exe" "%~dp0MXDexDeviceController.py" %*\r\n'
    )
    (portable_root / "Launch Panel.cmd").write_bytes(panel.encode("ascii"))
    (portable_root / "Launch Console.cmd").write_bytes(console.encode("ascii"))


def make_portable_zip(portable_root: Path, zip_path: Path) -> None:
    base = portable_root.name
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for file in sorted(portable_root.rglob("*")):
            if not file.is_file():
                continue
            arcname = f"{base}/{file.relative_to(portable_root).as_posix()}"
            zf.write(file, arcname)


def find_iscc(explicit: Optional[str]) -> Path:
    candidate = explicit or os.environ.get("ISCC_PATH", "").strip()
    if candidate:
        path = Path(candidate).expanduser().resolve()
        if path.is_file():
            return path
        raise SystemExit(f"找不到 ISCC.exe: {path}")
    which = shutil.which("ISCC.exe") or shutil.which("iscc")
    if which:
        return Path(which)
    env_dirs = [
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
    ]
    for base in env_dirs:
        if not base:
            continue
        for pattern in ("Inno Setup 6/ISCC.exe", "Inno Setup */ISCC.exe"):
            matches = sorted(Path(base).glob(pattern))
            if matches:
                return matches[-1]
    raise SystemExit(
        "未找到 Inno Setup 6 的 ISCC.exe；请安装 Inno Setup 6 或通过 --iscc / ISCC_PATH 指定路径"
    )


def write_iss(stage: Path, portable_name: str, version: str, out_dir: Path) -> Path:
    template = f'''#define MyAppName "MXDexDeviceController"
#define MyAppVersion "{version}"
#define MyAppPublisher "MXDexRazero"
#define MyAppURL "https://github.com/MXDexRazero/MXDexDeviceController"
#define PortableDir "{portable_name}"

[Setup]
AppId=@@APP_ID@@
AppName={{#MyAppName}}
AppVersion={{#MyAppVersion}}
AppVerName={{#MyAppName}} v{{#MyAppVersion}}
AppPublisher={{#MyAppPublisher}}
AppPublisherURL={{#MyAppURL}}
AppSupportURL={{#MyAppURL}}
AppUpdatesURL={{#MyAppURL}}/releases
DefaultDirName={{autopf}}\\{{#MyAppName}}
DefaultGroupName={{#MyAppName}}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={out_dir}
OutputBaseFilename={RELEASE_PREFIX}-v{{#MyAppVersion}}-setup
SetupIconFile={{#PortableDir}}\\bin\\mxdex.ico
UninstallDisplayIcon={{app}}\\bin\\mxdex.ico
UninstallDisplayName={{#MyAppName}}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
VersionInfoVersion={version}.0
VersionInfoProductName={{#MyAppName}}
VersionInfoDescription=MXDexDeviceController Setup
VersionInfoCompany={{#MyAppPublisher}}

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked

[Files]
Source: "{{#PortableDir}}\\*"; DestDir: "{{app}}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{{group}}\\{{#MyAppName}}"; Filename: "{{app}}\\pythonw.exe"; Parameters: "MXDexDeviceController.py panel"; WorkingDir: "{{app}}"; IconFilename: "{{app}}\\bin\\mxdex.ico"
Name: "{{group}}\\{{#MyAppName}} (Console)"; Filename: "{{app}}\\Launch Console.cmd"; WorkingDir: "{{app}}"; IconFilename: "{{app}}\\bin\\mxdex.ico"
Name: "{{group}}\\Uninstall {{#MyAppName}}"; Filename: "{{uninstallexe}}"
Name: "{{autodesktop}}\\{{#MyAppName}}"; Filename: "{{app}}\\pythonw.exe"; Parameters: "MXDexDeviceController.py panel"; WorkingDir: "{{app}}"; IconFilename: "{{app}}\\bin\\mxdex.ico"; Tasks: desktopicon

[Run]
Filename: "{{app}}\\pythonw.exe"; Parameters: "MXDexDeviceController.py panel"; WorkingDir: "{{app}}"; Description: "Launch {{#MyAppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{{app}}\\runtime"
Type: filesandordirs; Name: "{{app}}\\devices\\__pycache__"
Type: filesandordirs; Name: "{{app}}\\devices\\adapters\\__pycache__"
Type: filesandordirs; Name: "{{app}}\\devices\\ui\\__pycache__"
Type: filesandordirs; Name: "{{app}}\\tests\\__pycache__"
Type: filesandordirs; Name: "{{app}}\\tools\\__pycache__"
'''
    template = template.replace("@@APP_ID@@", "{{" + APP_ID_GUID + "}")
    iss_path = stage / "mdc.iss"
    iss_path.write_bytes(template.replace("\n", "\r\n").encode("utf-8"))
    return iss_path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def changelog_section(root: Path, version: str) -> str:
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    pattern = re.compile(
        r"^## v" + re.escape(version) + r"\b[^\n]*\n(.*?)(?=^## v|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(text)
    return match.group(1).strip() if match else ""


def write_release_notes(
    root: Path,
    out_dir: Path,
    version: str,
    setup_name: str,
    portable_name: str,
    setup_sha: str,
    portable_sha: str,
    short_sha: str,
) -> Path:
    changes = changelog_section(root, version)
    commit_line = f"（提交 `{short_sha}`）" if short_sha else ""
    notes = f"""## {RELEASE_PREFIX} v{version}

{changes}

### 下载

| 文件 | 说明 |
|---|---|
| `{setup_name}` | Windows 安装包（Inno Setup）：安装到当前用户目录，创建开始菜单与可选桌面快捷方式、卸载入口，内置 Python embeddable {PYTHON_EMBED_VERSION}，无需单独安装 Python |
| `{portable_name}` | 便携包：解压后运行 `Launch Panel.cmd`（可视化面板）或 `Launch Console.cmd`（交互式命令行 / CLI 参数透传），内置 Python embeddable {PYTHON_EMBED_VERSION}，免安装 |

### 系统要求

- Windows 10 / 11 x64
- Microsoft Edge WebView2 Runtime（Windows 10/11 预装）
- 核心运行零第三方 Python 依赖；Pillow 与 ffmpeg 为水冷屏可选增强，可在首次运行依赖向导中自动安装或手动配置路径

### SHA-256

- `{setup_name}`：`{setup_sha}`
- `{portable_name}`：`{portable_sha}`

本项目以 GPL-2.0-or-later 发布，详细许可与第三方组件说明见仓库 `LICENSE` 与 `THIRD_PARTY_NOTICES.md`。

由 GitHub Actions 自动构建并发布{commit_line}。
"""
    notes_path = out_dir / "release-notes.md"
    notes_path.write_text(notes, encoding="utf-8", newline="\n")
    return notes_path


def build(args: argparse.Namespace) -> int:
    root = ROOT
    version = read_version(root)
    out_dir = Path(args.output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = f"v{version}"
    assets_prefix = f"{RELEASE_PREFIX}-{tag}"
    portable_name = f"{assets_prefix}-portable"
    zip_name = f"{portable_name}.zip"
    setup_name = f"{assets_prefix}-setup.exe"
    zip_path = out_dir / zip_name
    setup_path = out_dir / setup_name

    embed_zip = ensure_python_embed_zip(out_dir, args.python_embed_zip)
    iscc = find_iscc(args.iscc)

    stage = out_dir / f".build-{version}"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    print(f"版本: {version}  便携包: {zip_name}  安装包: {setup_name}")
    portable_root = stage / portable_name
    export_tracked_app(root, portable_root)
    extract_embed(embed_zip, portable_root)
    write_launchers(portable_root)
    make_portable_zip(portable_root, zip_path)
    print(f"已生成便携包: {zip_path} ({zip_path.stat().st_size / 1024 / 1024:.2f} MB)")

    iss_path = write_iss(stage, portable_name, version, out_dir)
    run([iscc, iss_path], cwd=stage)
    if not setup_path.is_file():
        raise SystemExit(f"Inno Setup 编译完成但未找到安装包: {setup_path}")
    print(f"已生成安装包: {setup_path} ({setup_path.stat().st_size / 1024 / 1024:.2f} MB)")

    setup_sha = sha256_file(setup_path)
    portable_sha = sha256_file(zip_path)
    (out_dir / "SHA256SUMS.txt").write_text(
        f"{setup_sha}  {setup_name}\n{portable_sha}  {zip_name}\n",
        encoding="ascii",
    )
    notes_path = write_release_notes(
        root, out_dir, version, setup_name, zip_name, setup_sha, portable_sha, git_short_sha(root)
    )
    print(f"已生成校验和与发布说明: {out_dir / 'SHA256SUMS.txt'} / {notes_path}")

    shutil.rmtree(stage, ignore_errors=True)
    print(f"完成：{zip_path.name}, {setup_path.name}")
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="构建 MDC 便携包与 Windows 安装包")
    parser.add_argument(
        "--output-dir",
        default=str(ROOT / "dist"),
        help="输出目录（默认 dist/）",
    )
    parser.add_argument(
        "--python-embed-zip",
        default=None,
        help="本地 Python embeddable 压缩包路径（也支持环境变量 MDC_PYTHON_EMBED_ZIP）",
    )
    parser.add_argument(
        "--iscc",
        default=None,
        help="Inno Setup ISCC.exe 路径（也支持环境变量 ISCC_PATH）",
    )
    args = parser.parse_args(argv)
    try:
        return build(args)
    except subprocess.CalledProcessError as exc:
        print(f"构建失败：命令返回 {exc.returncode}", file=sys.stderr)
        return exc.returncode or 1


if __name__ == "__main__":
    sys.exit(main())
