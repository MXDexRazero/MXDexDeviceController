"""控制台颜色输出测试：不支持 ANSI/VT 时不泄露转义序列。"""
from __future__ import annotations

import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices.ui import console


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class TestConsoleColor(unittest.TestCase):
    def test_no_ansi_when_color_disabled(self):
        with mock.patch.object(console, "USE_COLOR", False), \
                redirect_stdout(io.StringIO()) as buf:
            console._title("整机状态总览")
        out = buf.getvalue()
        self.assertNotIn("\033[", out)
        self.assertIn("整机状态总览", out)

    def test_ansi_when_color_enabled(self):
        with mock.patch.object(console, "USE_COLOR", True):
            colored = console._c("标题", "1;36")
        self.assertEqual(colored, "\033[1;36m标题\033[0m")

    def test_color_supported_checks_vt_and_env(self):
        fake_os = SimpleNamespace(name="nt", environ={"NO_COLOR": "", "TERM": "xterm"})
        with mock.patch.object(console, "os", fake_os), \
                mock.patch.object(console.sys, "stdout", _TTY()), \
                mock.patch.object(console, "_enable_windows_vt", return_value=True):
            self.assertTrue(console._color_supported())
        fake_os.environ["NO_COLOR"] = "1"
        with mock.patch.object(console, "os", fake_os), \
                mock.patch.object(console.sys, "stdout", _TTY()), \
                mock.patch.object(console, "_enable_windows_vt", return_value=True):
            self.assertFalse(console._color_supported())
        fake_os.environ["NO_COLOR"] = ""
        fake_os.environ["TERM"] = "dumb"
        with mock.patch.object(console, "os", fake_os), \
                mock.patch.object(console.sys, "stdout", _TTY()), \
                mock.patch.object(console, "_enable_windows_vt", return_value=True):
            self.assertFalse(console._color_supported())
        # 无法启用 VT 的控制台回退为无颜色输出
        fake_os.environ["TERM"] = "xterm"
        with mock.patch.object(console, "os", fake_os), \
                mock.patch.object(console.sys, "stdout", _TTY()), \
                mock.patch.object(console, "_enable_windows_vt", return_value=False):
            self.assertFalse(console._color_supported())

    def test_non_tty_or_non_windows_disabled(self):
        with mock.patch.object(console, "os", SimpleNamespace(name="nt", environ={})), \
                mock.patch.object(console.sys, "stdout", io.StringIO()):
            self.assertFalse(console._color_supported())
        with mock.patch.object(console, "os", SimpleNamespace(name="posix", environ={})), \
                mock.patch.object(console.sys, "stdout", _TTY()):
            self.assertFalse(console._color_supported())
        with mock.patch.object(console, "os", SimpleNamespace(name="nt", environ={})):
            self.assertIsInstance(console._enable_windows_vt(), bool)


if __name__ == "__main__":
    unittest.main()
