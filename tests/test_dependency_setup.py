"""首次开箱依赖检测与自动安装测试（无需真实网络/硬件）。"""
from __future__ import annotations

import http.server
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices import dependency_setup as ds
from devices import preferences


def _find_free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _Server:
    """可控制响应速度与内容的本机 HTTP 测试服务器。"""

    def __init__(self, body: bytes, chunk: int = 65536, delay: float = 0.0,
                 stall_after: int | None = None, stall_seconds: float = 2.0):
        self.body = body
        self.chunk = chunk
        self.delay = delay
        self.stall_after = stall_after
        self.stall_seconds = stall_seconds
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(outer.body)))
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                sent = 0
                try:
                    while sent < len(outer.body):
                        if outer.stall_after is not None and sent >= outer.stall_after:
                            time.sleep(outer.stall_seconds)
                            break
                        part = outer.body[sent:sent + outer.chunk]
                        self.wfile.write(part)
                        self.wfile.flush()
                        sent += len(part)
                        if outer.delay:
                            time.sleep(outer.delay)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/file"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


class TestDependencyDetection(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.orig_pref = preferences.PREFERENCES_FILE
        preferences.PREFERENCES_FILE = self.tmp / "preferences.json"

    def tearDown(self):
        preferences.PREFERENCES_FILE = self.orig_pref
        self.tmpdir.cleanup()

    def test_ffmpeg_env_and_no_disk_scan(self):
        exe = self.tmp / "ffmpeg.exe"
        exe.write_bytes(b"MZ")
        with mock.patch.dict(os.environ, {
            "MXDEX_FFMPEG": str(exe),
            "ProgramFiles": "", "ProgramFiles(x86)": "", "ProgramW6432": "",
            "LOCALAPPDATA": "", "USERPROFILE": "",
        }), mock.patch.object(ds, "FFMPEG_COMMON_PATHS", ()), \
                mock.patch.object(ds, "ROOT_DIR", self.tmp / "app"), \
                mock.patch.object(ds, "FFMPEG_INSTALLED", self.tmp / "missing.exe"), \
                mock.patch.object(ds.os, "walk", side_effect=AssertionError("禁止全盘搜索")):
            info = ds.detect_ffmpeg()
        self.assertTrue(info["found"])
        self.assertEqual(Path(info["path"]), exe)
        self.assertIn("MXDEX_FFMPEG", info["source"])

    def test_ffmpeg_saved_path_and_missing(self):
        with mock.patch.dict(os.environ, {
            "MXDEX_FFMPEG": "", "FFMPEG_PATH": "",
            "ProgramFiles": "", "ProgramFiles(x86)": "", "ProgramW6432": "",
            "LOCALAPPDATA": "", "USERPROFILE": "",
        }), mock.patch.object(ds, "FFMPEG_COMMON_PATHS", ()), \
                mock.patch.object(ds, "ROOT_DIR", self.tmp / "app"), \
                mock.patch.object(ds, "FFMPEG_INSTALLED", self.tmp / "missing.exe"), \
                mock.patch.object(ds.shutil, "which", return_value=None):
            self.assertFalse(ds.detect_ffmpeg()["found"])
            exe = self.tmp / "custom" / "ffmpeg.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"MZ")
            preferences.set_dependency_path("ffmpeg", str(exe))
            info = ds.detect_ffmpeg()
        self.assertTrue(info["found"])
        self.assertEqual(info["source"], "已保存路径")
        self.assertEqual(Path(info["path"]), exe)

    def test_pillow_detection_without_global_package(self):
        pil_dir = self.tmp / "vendor" / "PIL"
        pil_dir.mkdir(parents=True)
        (pil_dir / "__init__.py").write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {k: "" for k in ds.PILLOW_ENV_VARS}), \
                mock.patch.object(ds, "PILLOW_DIR", self.tmp / "managed"), \
                mock.patch.object(ds.importlib.util, "find_spec", return_value=None):
            self.assertFalse(ds.detect_pillow()["found"])
            preferences.set_dependency_path("pillow", str(pil_dir.parent))
            info = ds.detect_pillow()
        self.assertTrue(info["found"])
        self.assertEqual(Path(info["path"]), pil_dir.parent)


class TestDependencySetupManager(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.orig_pref = preferences.PREFERENCES_FILE
        preferences.PREFERENCES_FILE = self.tmp / "preferences.json"
        self.patches = [
            mock.patch.object(ds, "RUNTIME_DIR", self.tmp / "runtime"),
            mock.patch.object(ds, "DEPS_DIR", self.tmp / "runtime" / "deps"),
            mock.patch.object(ds, "DOWNLOADS_DIR", self.tmp / "runtime" / "downloads"),
            mock.patch.object(ds, "FFMPEG_DIR", self.tmp / "runtime" / "deps" / "ffmpeg"),
            mock.patch.object(ds, "FFMPEG_INSTALLED",
                              self.tmp / "runtime" / "deps" / "ffmpeg" / "ffmpeg.exe"),
            mock.patch.object(ds, "PILLOW_DIR", self.tmp / "runtime" / "deps" / "pillow"),
            mock.patch.object(ds, "FFMPEG_COMMON_PATHS", ()),
            mock.patch.object(ds, "ROOT_DIR", self.tmp / "app"),
            mock.patch.object(ds.shutil, "which", return_value=None),
        ]
        for p in self.patches:
            p.start()
        self.env_patch = mock.patch.dict(os.environ, {
            "MXDEX_FFMPEG": "", "FFMPEG_PATH": "",
            "MXDEX_PILLOW": "", "MXDEX_PILLOW_PATH": "", "PILLOW_PATH": "",
            "ProgramFiles": "", "ProgramFiles(x86)": "", "ProgramW6432": "",
            "LOCALAPPDATA": "", "USERPROFILE": "",
        })
        self.env_patch.start()
        self.pil_patch = mock.patch.object(ds.importlib.util, "find_spec", return_value=None)
        self.pil_patch.start()

    def tearDown(self):
        self.pil_patch.stop()
        self.env_patch.stop()
        for p in reversed(self.patches):
            p.stop()
        preferences.PREFERENCES_FILE = self.orig_pref
        self.tmpdir.cleanup()

    def _wait_status(self, manager, dep_id: str, statuses, timeout: float = 8.0):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            snap = manager.snapshot()
            last = next(it for it in snap["items"] if it["id"] == dep_id)
            if last["status"] in statuses:
                return snap, last
            time.sleep(0.05)
        self.fail(f"等待状态 {statuses} 超时，当前：{last}")

    def test_first_run_flags_and_dismiss(self):
        manager = ds.DependencySetupManager(low_speed_limit=1024, low_speed_seconds=0.4)
        with mock.patch.object(ds, "_detect", side_effect=[{"found": False, "path": "", "source": ""},
                                                           {"found": False, "path": "", "source": ""}]):
            snap = manager.snapshot()
        self.assertTrue(snap["first_run"])
        self.assertEqual(snap["missing"], ["ffmpeg", "pillow"])
        preferences.set_dependency_setup_done(True)
        self.assertTrue(preferences.dependency_setup_state()["first_run_done"])
        snap = manager.snapshot()
        self.assertFalse(snap["first_run"])

    def test_first_run_all_ready_marks_done(self):
        manager = ds.DependencySetupManager()
        ready = {"found": True, "path": "C:/fake/dep.exe", "source": "测试"}
        with mock.patch.object(ds, "_detect", return_value=ready):
            snap = manager.snapshot()
        self.assertFalse(snap["first_run"])
        self.assertTrue(snap["all_ready"])
        self.assertTrue(preferences.dependency_setup_state()["first_run_done"])

    def test_manual_ffmpeg_path_and_auto_redetect(self):
        manager = ds.DependencySetupManager()
        exe = self.tmp / "tools" / "ffmpeg.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"MZ")
        res = manager.set_manual_path("ffmpeg", f'"{exe}"')
        self.assertIn("FFmpeg 路径已保存并识别", res["message"])
        item = next(it for it in res["dependencies"]["items"] if it["id"] == "ffmpeg")
        self.assertTrue(item["found"])
        self.assertEqual(Path(item["path"]), exe)
        self.assertEqual(Path(preferences.dependency_path("ffmpeg")), exe)
        # 传入所在目录也接受
        res2 = manager.set_manual_path("ffmpeg", str(exe.parent))
        self.assertEqual(Path(res2["path"]), exe)
        with self.assertRaises(ValueError):
            manager.set_manual_path("ffmpeg", str(self.tmp / "nope.exe"))

    def test_low_speed_stops_and_manual_download_hint(self):
        body = b"x" * (64 * 1024)
        slow_url = None
        with _Server(body, chunk=512, delay=0.08) as srv:
            slow_url = srv.url
            old_url = ds.DEPENDENCY_META["ffmpeg"]["download_url"]
            ds.DEPENDENCY_META["ffmpeg"]["download_url"] = slow_url
            try:
                manager = ds.DependencySetupManager(low_speed_limit=32 * 1024,
                                                    low_speed_seconds=0.6)
                manager.start_install("ffmpeg")
                snap, item = self._wait_status(manager, "ffmpeg", ("slow",), timeout=8.0)
            finally:
                ds.DEPENDENCY_META["ffmpeg"]["download_url"] = old_url
        self.assertFalse(item["found"])
        self.assertIn("32 KB/s", item["message"])
        self.assertIn("手动下载", item["message"])
        self.assertIn("粘贴", item["message"])
        self.assertIn("gyan.dev", item["manual_url"])
        self.assertFalse(any((self.tmp / "runtime" / "downloads").glob("*")))

        opened = []
        with mock.patch.object(ds.webbrowser, "open", side_effect=lambda url: opened.append(url) or True):
            res = manager.manual_download("ffmpeg")
        self.assertEqual(opened, [ds.DEPENDENCY_META["ffmpeg"]["manual_url"]])
        self.assertIn("停止", res["message"])
        self.assertIn("自动识别", res["message"])
        item = next(it for it in res["dependencies"]["items"] if it["id"] == "ffmpeg")
        self.assertEqual(item["status"], "manual")
        self.assertIn("粘贴", item["message"])

    def test_manual_download_stops_active_download(self):
        body = b"y" * (64 * 1024)
        with _Server(body, chunk=1024, delay=0.0, stall_after=1024, stall_seconds=1.5) as srv:
            old_url = ds.DEPENDENCY_META["ffmpeg"]["download_url"]
            ds.DEPENDENCY_META["ffmpeg"]["download_url"] = srv.url
            try:
                manager = ds.DependencySetupManager(low_speed_limit=1024,
                                                    low_speed_seconds=0.3)
                manager.start_install("ffmpeg")
                self._wait_status(manager, "ffmpeg", ("downloading",), timeout=3.0)
                with mock.patch.object(ds.webbrowser, "open", return_value=True):
                    res = manager.manual_download("ffmpeg")
                item = next(it for it in res["dependencies"]["items"] if it["id"] == "ffmpeg")
                self.assertEqual(item["status"], "manual")
                time.sleep(0.5)
                again = next(it for it in manager.snapshot()["items"] if it["id"] == "ffmpeg")
                self.assertEqual(again["status"], "manual")
            finally:
                ds.DEPENDENCY_META["ffmpeg"]["download_url"] = old_url

    def test_ffmpeg_download_install_success(self):
        zip_bytes = _make_zip({"ffmpeg-7.1/bin/ffmpeg.exe": b"MZFFMPEG"})
        with _Server(zip_bytes, chunk=4096) as srv:
            old_url = ds.DEPENDENCY_META["ffmpeg"]["download_url"]
            ds.DEPENDENCY_META["ffmpeg"]["download_url"] = srv.url
            try:
                manager = ds.DependencySetupManager()
                manager.start_install("ffmpeg")
                snap, item = self._wait_status(manager, "ffmpeg", ("ready",), timeout=8.0)
            finally:
                ds.DEPENDENCY_META["ffmpeg"]["download_url"] = old_url
        self.assertTrue(item["found"])
        self.assertTrue(Path(snap["items"][0]["path"]).is_file())
        installed = Path(snap["items"][0]["path"])
        self.assertEqual(installed.read_bytes(), b"MZFFMPEG")
        self.assertEqual(Path(preferences.dependency_path("ffmpeg")), installed)
        self.assertFalse(any((self.tmp / "runtime" / "downloads").glob("*")))

    def test_pillow_wheel_extract_and_manual_link(self):
        whl = self.tmp / "Pillow-test-win_amd64.whl"
        whl.write_bytes(_make_zip({
            "PIL/__init__.py": b"__version__ = 'test'",
            "PIL/Image.py": b"",
            "PIL/ImageDraw.py": b"",
            "PIL/ImageEnhance.py": b"",
            "PIL/ImageFont.py": b"",
        }))
        manager = ds.DependencySetupManager()
        saved = manager._install_pillow_whl(whl)
        self.assertTrue((Path(saved) / "PIL" / "__init__.py").is_file())
        self.assertEqual((Path(saved) / "PIL" / "__init__.py").read_text(encoding="utf-8"),
                         "__version__ = 'test'")
        # 路径穿越包必须拒绝
        evil = self.tmp / "evil.whl"
        evil.write_bytes(_make_zip({"PIL/__init__.py": b"", "../outside.txt": b"x"}))
        with self.assertRaises(RuntimeError):
            manager._install_pillow_whl(evil)
        self.assertFalse((self.tmp / "runtime" / "deps" / "outside.txt").exists())


class TestDependencySetupBridge(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.orig_pref = preferences.PREFERENCES_FILE
        preferences.PREFERENCES_FILE = self.tmp / "preferences.json"
        ds.reset_manager()

    def tearDown(self):
        ds.reset_manager()
        preferences.PREFERENCES_FILE = self.orig_pref
        self.tmpdir.cleanup()

    def test_dispatch_actions(self):
        from devices.ui.web_bridge import WebBridgeServer
        exe = self.tmp / "ffmpeg.exe"
        exe.write_bytes(b"MZ")
        server = WebBridgeServer(None, None)
        try:
            res = server.dispatch({"action": "dependency_set_path", "id": "ffmpeg",
                                   "path": str(exe)})
            self.assertIn("dependencies", res)
            self.assertIn("已保存并识别", res["message"])
            item = next(it for it in res["dependencies"]["items"] if it["id"] == "ffmpeg")
            self.assertTrue(item["found"])
            res = server.dispatch({"action": "dependency_setup_refresh"})
            self.assertIn("dependencies", res)
            self.assertIn("message", res)
            res = server.dispatch({"action": "dependency_setup_dismiss"})
            self.assertFalse(res["dependencies"]["first_run"])
            self.assertTrue(preferences.dependency_setup_state()["first_run_done"])
            with self.assertRaises(ValueError):
                server.dispatch({"action": "dependency_set_path", "id": "ffmpeg",
                                 "path": str(self.tmp / "missing.exe")})
            with self.assertRaises(ValueError):
                server.dispatch({"action": "dependency_install", "id": "unknown"})
        finally:
            server.httpd.server_close()

    def test_panel_html_contains_dependency_wizard(self):
        html = (ROOT / "devices" / "ui" / "webui" / "index.html").read_text(encoding="utf-8")
        for needle in ('id="ds-wizard"', 'id="ds-settings-list"', "function dsInstallAll",
                       "function dsSubmitPath", "function dsManualDownload",
                       "dependency_manual_download", "dependency_set_path",
                       "dependency_setup_refresh", "自动识别"):
            self.assertIn(needle, html)


if __name__ == "__main__":
    unittest.main()
