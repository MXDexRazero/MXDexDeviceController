"""水冷屏真实硬件协议、渲染与新增内容测试（不依赖真实硬件）。"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices import constants as C, lcd_render, lcd_transport
from devices.core import DeviceManager
from devices.models import DeviceDescriptor, default_target, validate_lcd


class TestLcdTransportProfiles(unittest.TestCase):
    def test_bulk_pm32_320x320_rgb565_big_endian(self):
        p = lcd_transport.bulk_profile(32, 0)
        self.assertEqual(p.resolution, (320, 320))
        self.assertFalse(p.jpeg)
        self.assertTrue(p.big_endian)
        self.assertFalse(p.rotate)
        self.assertEqual(p.fbl, 100)
        self.assertEqual(p.wire_angle(0), 0)
        self.assertEqual(p.wire_angle(90), 270)

    def test_bulk_pm50_320x240_rotate90(self):
        p = lcd_transport.bulk_profile(50, 0)
        self.assertEqual(p.resolution, (320, 240))
        self.assertFalse(p.jpeg)
        self.assertTrue(p.big_endian)
        self.assertTrue(p.rotate)
        self.assertEqual(p.wire_angle(0), 90)
        self.assertEqual(p.wire_angle(90), 0)
        self.assertEqual(p.wire_angle(270), 180)

    def test_bulk_unknown_pm_defaults_to_jpeg_480(self):
        p = lcd_transport.bulk_profile(99, 0)
        self.assertEqual(p.resolution, (480, 480))
        self.assertTrue(p.jpeg)

    def test_bulk_pm10_sub7_960x540_jpeg_rotate180(self):
        p = lcd_transport.bulk_profile(10, 7)
        self.assertEqual(p.resolution, (960, 540))
        self.assertTrue(p.jpeg)
        self.assertTrue(p.rotate)
        self.assertEqual(p.fbl, 224)
        self.assertEqual(p.wire_angle(0), 180)
        self.assertEqual(p.wire_angle(90), 90)
        self.assertEqual(p.wire_angle(270), 270)

    def test_bulk_pm10_sub0_960x540_base0(self):
        p = lcd_transport.bulk_profile(10, 0)
        self.assertEqual(p.resolution, (960, 540))
        self.assertEqual(p.wire_angle(0), 0)
        self.assertEqual(p.wire_angle(90), 270)

    def test_scsi_fbl50_320x240_little_endian_rotate(self):
        p = lcd_transport.scsi_profile(50)
        self.assertEqual(p.resolution, (320, 240))
        self.assertFalse(p.big_endian)
        self.assertTrue(p.rotate)
        self.assertEqual(p.wire_angle(0), 90)
        self.assertEqual(p.fbl, 50)

    def test_scsi_fbl100_320x320_big_endian(self):
        p = lcd_transport.scsi_profile(100)
        self.assertEqual(p.resolution, (320, 320))
        self.assertTrue(p.big_endian)
        self.assertFalse(p.rotate)

    def test_scsi_fbl51_big_endian(self):
        p = lcd_transport.scsi_profile(51)
        self.assertEqual(p.resolution, (320, 240))
        self.assertTrue(p.big_endian)

    def test_scsi_frame_chunks_320x240(self):
        chunks = lcd_transport.ScsiLcd.frame_chunks(320, 240)
        self.assertEqual([size for _, size in chunks], [0xE100, 0xE100, 0x9600])
        self.assertEqual([cmd for cmd, _ in chunks], [0x101F5, 0x10101F5, 0x20101F5])
        self.assertEqual(sum(size for _, size in chunks), 320 * 240 * 2)

    def test_scsi_frame_chunks_320x320(self):
        chunks = lcd_transport.ScsiLcd.frame_chunks(320, 320)
        self.assertEqual([size for _, size in chunks], [0x10000, 0x10000, 0x10000, 0x2000])
        self.assertEqual([cmd for cmd, _ in chunks], [0x101F5, 0x10101F5, 0x20101F5, 0x30101F5])


class TestScsiHelperRemote(unittest.TestCase):
    """非提权面板经提权助手（本机回环 TCP）转发 SCSI 屏初始化的客户端协议。"""

    def setUp(self):
        import socket
        import threading
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.received = {}
        self.token_seen = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        with conn:
            rf = conn.makefile("rb")
            while True:
                line = rf.readline()
                if not line:
                    break
                req = json.loads(line.decode("utf-8"))
                self.token_seen.append(req.get("token"))
                op = req.get("op")
                if op == "connect":
                    resp = {"ok": True, "fbl": 50, "width": 320, "height": 240,
                            "big_endian": False}
                elif op == "frame":
                    size = int(req.get("size") or 0)
                    self.received["frame"] = rf.read(size)
                    resp = {"ok": True}
                elif op == "disconnect":
                    self.received["disconnect"] = True
                    conn.sendall(b'{"ok": true}\n')
                    break
                else:
                    resp = {"ok": False, "error": "unknown op"}
                conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))

    def tearDown(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def test_remote_connect_send_frame_close(self):
        from unittest import mock
        dev = lcd_transport.ScsiLcd(allow_elevate=False)
        dev._direct = False  # 强制走提权助手分支（与进程是否管理员无关）
        payload = bytes(i % 251 for i in range(320 * 240 * 2))
        with mock.patch.object(lcd_transport, "ensure_scsi_helper",
                               return_value={"port": self.port, "token": "tok123"}) as ensure:
            info = dev.connect()
            self.assertEqual(info["fbl"], 50)
            self.assertEqual(dev.profile.resolution, (320, 240))
            self.assertTrue(dev._remote)
            self.assertTrue(dev.is_open)
            with self.assertRaises(ValueError):
                dev.send_frame(b"\x00" * 16)
            dev.send_frame(payload)
            dev.close()
            ensure.assert_called_once_with(allow_launch=False)
        self.thread.join(timeout=3.0)
        self.assertEqual(self.received.get("frame"), payload)
        self.assertTrue(self.received.get("disconnect"))
        self.assertTrue(all(t == "tok123" for t in self.token_seen))
        self.assertFalse(dev.is_open)

    def test_run_scsi_helper_server_roundtrip(self):
        import socket
        import threading
        from unittest import mock

        real_cls = lcd_transport.ScsiLcd
        frames = []

        class FakeDevice:
            def __init__(self, device_path=None, allow_elevate=None):
                self.path = device_path
                self.profile = None
                self.closed = False

            def connect(self):
                self.profile = lcd_transport.scsi_profile(50)
                return {"fbl": 50, "poll_byte": 50, "width": 320, "height": 240,
                        "big_endian": False}

            def send_frame(self, payload):
                frames.append(payload)

            def close(self):
                self.closed = True

        port = lcd_transport._new_local_port()
        token = "secret-token"
        info = {"port": port, "token": token}
        payload = bytes(i % 251 for i in range(320 * 240 * 2))
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(lcd_transport, "SCSI_HELPER_FILE", Path(tmp) / "h.json"), \
                 mock.patch.object(lcd_transport, "SCSI_HELPER_LOG", Path(tmp) / "h.log"), \
                 mock.patch.object(lcd_transport, "find_scsi_physical_drive_path",
                                   return_value="\\\\.\\PhysicalDrive2"), \
                 mock.patch.object(lcd_transport, "ScsiLcd", FakeDevice):
                thread = threading.Thread(target=lcd_transport.run_scsi_helper,
                                          args=(port, token), daemon=True)
                thread.start()
                deadline = time.time() + 5.0
                while time.time() < deadline and not lcd_transport._helper_ping(info, 0.3):
                    time.sleep(0.05)
                self.assertTrue(lcd_transport._helper_ping(info, 0.5))

                dev = real_cls(allow_elevate=False)
                dev._direct = False
                with mock.patch.object(lcd_transport, "ensure_scsi_helper", return_value=info):
                    res = dev.connect()
                    self.assertEqual(res["fbl"], 50)
                    self.assertEqual(dev.profile.resolution, (320, 240))
                    # 帧连接保持期间 ping 仍可用（助手按连接并发处理）
                    self.assertTrue(lcd_transport._helper_ping(info, 0.5))
                    dev.send_frame(payload)
                    bad = b"\x00" * (len(payload) + 2)
                    with self.assertRaises(OSError):
                        dev._rpc({"op": "frame", "size": len(bad)}, timeout=5.0, raw=bad)
                    dev.close()
                self.assertEqual(frames, [payload])

                with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
                    sock.sendall((json.dumps({"op": "shutdown", "token": token}) + "\n").encode())
                    sock.recv(1024)
                thread.join(timeout=4.0)
                self.assertFalse(thread.is_alive())
            self.assertTrue(Path(tmp, "h.json").is_file())

    def test_remote_requires_admin_when_not_allowed(self):
        from unittest import mock
        dev = lcd_transport.ScsiLcd(allow_elevate=True)
        dev._direct = False
        with mock.patch.object(lcd_transport, "ensure_scsi_helper",
                               side_effect=PermissionError("需要管理员授权")):
            with self.assertRaises(PermissionError):
                dev.open()

    def test_cli_hidden_subcommand(self):
        from devices.ui.cli import build_parser
        args = build_parser().parse_args(["lcd-scsi-helper", "--port", "4321", "--token", "abc"])
        self.assertEqual(args.cmd, "lcd-scsi-helper")
        self.assertEqual(args.port, 4321)
        self.assertEqual(args.token, "abc")


class TestLcdStreamRecovery(unittest.TestCase):
    """硬件发送失败后流线程必须自动重连，且重连成功前不得累计发送帧数。"""

    def test_off_stream_keeps_sending_black_frames(self):
        import threading
        from unittest import mock
        from devices import hardware
        from devices.adapters.thermalright_lcd import ThermalrightLcdAdapter

        desc = DeviceDescriptor("lcd.off", "Off", C.Category.LCD, "T", "thermalright_lcd",
                                options={"resolution": "dv_320x240", "pixel_order": "rgb565_le",
                                         "transport": "scsi"})
        adapter = ThermalrightLcdAdapter(desc, options=desc.options)
        profile = lcd_transport.scsi_profile(50)
        payloads = []

        class FakeHw:
            def send_frame(self, payload):
                payloads.append(payload)

            def close(self):
                pass

        adapter._hw = FakeHw()
        adapter._profile = profile
        stop_event = threading.Event()
        first_event = threading.Event()
        target = validate_lcd(content="off", resolution="dv_320x240", brightness=100)
        with mock.patch.object(adapter, "_write_bridge", lambda *a, **k: None), \
             mock.patch.object(hardware, "live_stats", return_value={}):
            thread = threading.Thread(
                target=adapter._stream_loop,
                args=(target, profile, stop_event, first_event), daemon=True)
            thread.start()
            deadline = time.time() + 3.0
            while time.time() < deadline and len(payloads) < 2:
                time.sleep(0.05)
            stop_event.set()
            thread.join(timeout=4.0)
        self.assertTrue(first_event.is_set())
        self.assertGreaterEqual(len(payloads), 2)
        self.assertEqual(len(payloads[0]), 320 * 240 * 2)
        self.assertEqual(payloads[0], b"\x00" * (320 * 240 * 2))
        self.assertGreaterEqual(adapter._frames_sent, 2)
        self.assertTrue(adapter._last_send_ok)

    def test_off_works_in_bridge_mode_without_hardware(self):
        from unittest import mock
        from devices import hardware
        from devices.adapters.thermalright_lcd import ThermalrightLcdAdapter

        desc = DeviceDescriptor("lcd.off_bridge", "OffBridge", C.Category.LCD, "T",
                                "thermalright_lcd",
                                options={"resolution": "dv_320x240", "pixel_order": "rgb565_le",
                                         "transport": "scsi"})
        adapter = ThermalrightLcdAdapter(desc, options=desc.options)
        target = validate_lcd(content="off", resolution="dv_320x240")
        with mock.patch.object(adapter, "_ensure_hardware", side_effect=FileNotFoundError("离线")), \
             mock.patch.object(adapter, "_write_bridge", lambda *a, **k: None), \
             mock.patch.object(hardware, "live_stats", return_value={}):
            actual = adapter.apply_lcd(target)
            adapter.disconnect()
        self.assertEqual(actual.get("mode"), "bridge")
        self.assertEqual(actual.get("content"), "off")

    def test_stream_loop_reconnects_after_send_failure(self):
        import threading
        from unittest import mock
        from devices import hardware
        from devices.adapters.thermalright_lcd import ThermalrightLcdAdapter

        desc = DeviceDescriptor("lcd.recover", "Recover", C.Category.LCD, "T", "thermalright_lcd",
                                options={"resolution": "dv_320x240", "pixel_order": "rgb565_le",
                                         "transport": "scsi"})
        adapter = ThermalrightLcdAdapter(desc, options=desc.options)
        profile = lcd_transport.scsi_profile(50)

        class FakeHw:
            def __init__(self, fail_after=0):
                self.calls = 0
                self.fail_after = fail_after
                self.closed = False

            def send_frame(self, payload):
                self.calls += 1
                if self.fail_after and self.calls >= self.fail_after:
                    raise OSError("SCSI 帧分块 0 写入失败: cmd=0x101F5 WinError 31 SCSI 0")

            def close(self):
                self.closed = True

        hw1 = FakeHw(fail_after=2)
        hw2 = FakeHw()
        adapter._hw = hw1
        adapter._profile = profile

        def fake_ensure():
            adapter._hw = hw2
            adapter._profile = profile
            return profile

        adapter._ensure_hardware = fake_ensure
        stop_event = threading.Event()
        first_event = threading.Event()
        target = {"content": "rainbow", "theme_color": "#00E5FF", "brightness": 80,
                  "fps": 30, "rotation": 0, "resolution": "dv_320x240",
                  "pixel_order": "rgb565_le", "invert_rgb565": False, "timeout": 0}
        with mock.patch.object(adapter, "_write_bridge", lambda *a, **k: None), \
             mock.patch.object(hardware, "live_stats", return_value={}):
            thread = threading.Thread(
                target=adapter._stream_loop,
                args=(target, profile, stop_event, first_event), daemon=True)
            thread.start()
            deadline = time.time() + 6.0
            while time.time() < deadline and hw2.calls < 1:
                time.sleep(0.05)
            stop_event.set()
            thread.join(timeout=4.0)
        self.assertGreaterEqual(hw1.calls, 2)
        self.assertTrue(hw1.closed)
        self.assertGreaterEqual(hw2.calls, 1)
        self.assertTrue(adapter._last_send_ok)
        self.assertEqual(adapter._last_error, "")
        self.assertFalse(thread.is_alive())


class TestLcdValidationAndDefaults(unittest.TestCase):
    def test_new_contents_and_gauge_source(self):
        for content in ("system_monitor", "gif", "video", "image"):
            t = validate_lcd(content=content, gauge_source="gpu_temp", media_path="C:/x/a.gif")
            self.assertEqual(t["content"], content)
            self.assertEqual(t["gauge_source"], "gpu_temp")
            self.assertEqual(t["media_path"], "C:/x/a.gif")
        for kwargs in ({"gauge_source": "bad"}, {"media_path": "x" * 2000}, {"content": "bad"}):
            with self.assertRaises(ValueError):
                validate_lcd(**kwargs)

    def test_text_align_info_items_and_multiline_limits(self):
        t = validate_lcd()
        self.assertEqual(t["text_align"], "center")
        self.assertEqual(t["info_title"], "MXDEX SYSTEM")
        self.assertEqual(t["info_items"], ["title", "cpu", "gpu", "fan", "custom"])
        t2 = validate_lcd(content="system_info", info_title="主机",
                          info_items="ram, cpu,ram", text_align="right")
        self.assertEqual(t2["info_items"], ["ram", "cpu"])
        self.assertEqual(t2["info_title"], "主机")
        t3 = validate_lcd(content="text", text="A\nB", text_align="left")
        self.assertEqual(t3["text"], "A\nB")
        self.assertEqual(t3["text_align"], "left")
        self.assertEqual(len(validate_lcd(content="text", text="X" * 512)["text"]), 512)
        for kwargs in ({"text_align": "top"}, {"info_items": ["bad"]},
                       {"content": "text", "text": "X" * 513},
                       {"info_title": "T" * 33}, {"content": "clock", "text": "X" * 65}):
            with self.assertRaises(ValueError):
                validate_lcd(**kwargs)

    def test_gauge_fan_ids_validation_and_poll(self):
        from unittest import mock
        t = validate_lcd(gauge_count=2)
        self.assertEqual(t["gauge_fan_ids"], ["", ""])
        t2 = validate_lcd(content="gauge", gauge_count=3, gauge_sources=["fan_rpm"] * 3,
                          gauge_fan_ids=["fan.a", "fan.b"])
        self.assertEqual(t2["gauge_fan_ids"], ["fan.a", "fan.b", ""])
        t3 = validate_lcd(gauge_count=2, gauge_fan_ids="fan.a, fan.b, fan.c")
        self.assertEqual(t3["gauge_fan_ids"], ["fan.a", "fan.b"])
        with self.assertRaises(ValueError):
            validate_lcd(gauge_count=1, gauge_fan_ids=["x" * 121])
        tmp = tempfile.TemporaryDirectory()
        state = ROOT / "runtime" / "state_unittest_fan_cfg.json"
        try:
            cfg = Path(tmp.name) / "unittest_fan_cfg.json"
            cfg.write_text(json.dumps({"devices": [
                {"id": "fan.v1", "name": "v1", "category": "fan", "vendor": "V",
                 "adapter": "virtual", "options": {"max_rpm": 3000}},
            ]}), encoding="utf-8")
            mgr = DeviceManager(cfg)
            with mock.patch("devices.core.preferences.feature_enabled", return_value=True):
                mgr.refresh()
            fmap = mgr.telemetry.get("fan_rpms")
            self.assertIsInstance(fmap, dict)
            self.assertIn("fan.v1", fmap)
            with mock.patch("devices.core.preferences.feature_enabled", return_value=True):
                polled = mgr.poll_fan_rpms(min_interval=0)
            self.assertIn("fan.v1", polled)
            mgr.shutdown()
        finally:
            if state.exists():
                state.unlink()
            tmp.cleanup()

    def test_font_scale_validation_and_render(self):
        self.assertEqual(validate_lcd()["font_scale"], 100)
        self.assertEqual(validate_lcd(font_scale=150)["font_scale"], 150)
        for bad in (49, 201, "abc"):
            with self.assertRaises(ValueError):
                validate_lcd(font_scale=bad)
        stats = {"cpu_temp": 45.2, "cpu_usage": 32.1, "gpu_temp": 39.7,
                 "gpu_usage": 66.0, "mem_percent": 48.0, "fan_rpm": 1020}
        frames = {}
        for scale in (50, 100, 200):
            t = validate_lcd(content="text", resolution="dv_320x240",
                             text="CPU {cpu_temp}", font_scale=scale)
            frames[scale] = lcd_render.render_frame(t, stats)
            self.assertEqual(len(frames[scale]), 320 * 240 * 2)
        self.assertNotEqual(frames[50], frames[200])
        for content in ("clock", "system_info", "system_monitor", "text", "gauge"):
            t = validate_lcd(content=content, resolution="dv_320x240", font_scale=150)
            self.assertEqual(len(lcd_render.render_frame(t, stats)), 320 * 240 * 2)

    def test_clock_monitor_gauge_media_fields(self):
        t = validate_lcd(clock_items=["time", "custom"], monitor_title="MY MONITOR",
                         monitor_items="cpu,ram,custom", gauge_count=3,
                         gauge_sources=["cpu_temp", "gpu_temp", "manual"],
                         gauge_values=[20, 30, 40], media_fit="contain",
                         media_items=["overlay"])
        self.assertEqual(t["clock_items"], ["time", "custom"])
        self.assertEqual(t["monitor_title"], "MY MONITOR")
        self.assertEqual(t["monitor_items"], ["cpu", "ram", "custom"])
        self.assertEqual(t["gauge_count"], 3)
        self.assertEqual(t["gauge_sources"], ["cpu_temp", "gpu_temp", "manual"])
        self.assertEqual(t["gauge_values"], [20, 30, 40])
        self.assertEqual(t["gauge_source"], "cpu_temp")
        self.assertEqual(t["media_fit"], "contain")
        self.assertEqual(t["media_items"], ["overlay"])
        t0 = validate_lcd()
        self.assertEqual(t0["clock_items"], ["time", "date", "weekday"])
        self.assertEqual(t0["monitor_items"], ["title", "time", "cpu", "gpu", "ram", "fan"])
        self.assertEqual(t0["gauge_count"], 1)
        self.assertEqual(t0["media_fit"], "cover")
        self.assertEqual(t0["media_items"], [])
        for kwargs in ({"clock_items": ["bad"]}, {"monitor_items": ["bad"]},
                       {"gauge_count": 0}, {"gauge_count": 5},
                       {"gauge_sources": ["bad"]}, {"gauge_values": [101]},
                       {"media_fit": "stretch"}, {"media_items": ["bad"]}):
            with self.assertRaises(ValueError):
                validate_lcd(**kwargs)

    def test_rainbow_theme_color(self):
        t = validate_lcd(content="text", theme_color="RAINBOW", text="HI")
        self.assertEqual(t["theme_color"], "rainbow")
        self.assertEqual(validate_lcd(theme_color="#123456")["theme_color"], "#123456")
        self.assertNotEqual(lcd_render.resolve_theme(t, 1.0), lcd_render.resolve_theme(t, 2.0))
        self.assertEqual(lcd_render.resolve_theme({"theme_color": "rainbow"}, 0.0), (255, 0, 0))

    def test_follow_rgb_theme(self):
        t = validate_lcd(content="text", theme_color="follow_RGB", text="HI")
        self.assertEqual(t["theme_color"], "follow_rgb")
        self.assertEqual(lcd_render.resolve_theme(t, 1.0, {"rgb_color": "#FF8800"}), (255, 136, 0))
        self.assertEqual(lcd_render.resolve_theme(t, 1.0, {}), (0, 229, 255))
        self.assertEqual(lcd_render.resolve_theme(t, 1.0), (0, 229, 255))
        self.assertEqual(len(lcd_render.render_frame(t, {"rgb_color": "#FF8800"})), 320 * 320 * 2)
        # 跟随 RGB 彩虹灯效：主题色变为随时间循环的动态彩虹
        self.assertEqual(lcd_render.resolve_theme(t, 1.0, {"rgb_color": "rainbow"}),
                         lcd_render.rainbow_color(1.0))
        self.assertNotEqual(lcd_render.resolve_theme(t, 1.0, {"rgb_color": "rainbow"}),
                            lcd_render.resolve_theme(t, 2.0, {"rgb_color": "rainbow"}))
        self.assertTrue(lcd_render.is_rainbow_resolved(t, {"rgb_color": "rainbow"}))
        self.assertFalse(lcd_render.is_rainbow_resolved(t, {"rgb_color": "#FF8800"}))
        self.assertTrue(lcd_render.is_rainbow_resolved(
            {"theme_color": "rainbow"}, {"rgb_color": "#FF8800"}))
        self.assertEqual(len(lcd_render.render_frame(t, {"rgb_color": "rainbow"})), 320 * 320 * 2)
        mon = validate_lcd(content="system_monitor", theme_color="follow_rgb")
        self.assertEqual(len(lcd_render.render_frame(mon, {"rgb_color": "rainbow"})), 320 * 320 * 2)

    def test_auto_resume_includes_off_content(self):
        from unittest import mock
        tmp = tempfile.TemporaryDirectory()
        state = ROOT / "runtime" / "state_unittest_resume_cfg.json"
        try:
            cfg = Path(tmp.name) / "unittest_resume_cfg.json"
            cfg.write_text(json.dumps({"devices": [
                {"id": "lcd.v", "name": "v", "category": "lcd", "vendor": "V", "adapter": "virtual"},
            ]}), encoding="utf-8")
            mgr = DeviceManager(cfg)
            st = mgr.get("lcd.v")
            st.target = validate_lcd(content="off", resolution="dv_320x240")
            calls = []
            mgr.set_lcd = lambda dev, **kw: calls.append((dev, kw))
            with mock.patch("devices.core.preferences.feature_enabled", return_value=True):
                mgr.auto_resume_lcd()
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][1].get("content"), "off")
            mgr.shutdown()
        finally:
            if state.exists():
                state.unlink()
            tmp.cleanup()

    def test_manager_tracks_rgb_color_for_follow_theme(self):
        tmp = tempfile.TemporaryDirectory()
        state = ROOT / "runtime" / "state_unittest_follow_cfg.json"
        try:
            cfg = Path(tmp.name) / "unittest_follow_cfg.json"
            cfg.write_text(json.dumps({"devices": [
                {"id": "rgb.v1", "name": "v1", "category": "rgb", "vendor": "V", "adapter": "virtual"},
                {"id": "rgb.v2", "name": "v2", "category": "rgb", "vendor": "V", "adapter": "virtual"},
            ]}), encoding="utf-8")
            mgr = DeviceManager(cfg)
            mgr.set_rgb("rgb.v1", mode="static", color="#FF8800")
            self.assertEqual(mgr.telemetry.get("rgb_color"), "#FF8800")
            mgr.set_rgb("rgb.v2", mode="static", color="#123456")
            self.assertEqual(mgr.telemetry.get("rgb_color"), "#FF8800")
            mgr.set_rgb("rgb.v1", mode="rainbow", color="#FF8800")
            self.assertEqual(mgr.telemetry.get("rgb_color"), "rainbow")
            mgr.set_rgb("rgb.v1", mode="static", color="#FF8800")
            self.assertEqual(mgr.telemetry.get("rgb_color"), "#FF8800")
            mgr.shutdown()
        finally:
            if state.exists():
                state.unlink()
            tmp.cleanup()

    def test_device_default_resolution(self):
        desc = DeviceDescriptor("lcd.dv", "DV", C.Category.LCD, "T", "thermalright_lcd",
                                options={"resolution": "dv_320x240", "pixel_order": "rgb565_le"})
        t = default_target(C.Category.LCD, desc)
        self.assertEqual(t["resolution"], "dv_320x240")
        self.assertEqual(t["gauge_source"], "manual")
        desc2 = DeviceDescriptor("lcd.bulk", "Bulk", C.Category.LCD, "T", "thermalright_lcd",
                                 options={"resolution": "bulk_960x540", "pixel_order": "rgb565_be",
                                          "rotation": 90})
        t2 = default_target(C.Category.LCD, desc2)
        self.assertEqual(t2["resolution"], "bulk_960x540")
        self.assertEqual(t2["rotation"], 90)

    def test_manager_migrates_stale_lcd_resolution(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            cfg = Path(tmp.name) / "unittest_lcd_cfg.json"
            state = ROOT / "runtime" / "state_unittest_lcd_cfg.json"
            cfg.write_text(json.dumps({"devices": [
                {"id": "rgb.v", "name": "v", "category": "rgb", "vendor": "V", "adapter": "virtual"},
            ]}), encoding="utf-8")
            mgr = DeviceManager(cfg)
            desc = DeviceDescriptor("lcd.dv", "DV", C.Category.LCD, "T", "thermalright_lcd",
                                    options={"resolution": "dv_320x240", "pixel_order": "rgb565_le"})
            saved = {
                "content": "clock", "text": "MXDex", "brightness": 60, "fps": 10,
                "rotation": 0, "timeout": 0, "theme_color": "#00E5FF", "gauge": 50,
                "resolution": "warframe_320", "pixel_order": "rgb565_be", "invert_rgb565": False,
            }
            target = mgr._resolve_target(desc, saved)
            self.assertEqual(target["resolution"], "dv_320x240")
            self.assertEqual(target["pixel_order"], "rgb565_le")
            self.assertIn("gauge_source", target)
            self.assertIn("media_path", target)
            if state.exists():
                state.unlink()
        finally:
            tmp.cleanup()


class TestLcdRender(unittest.TestCase):
    STATS = {
        "cpu_temp": 45.2, "cpu_usage": 32.1, "gpu_temp": 39.7, "gpu_usage": 66.0,
        "mem_percent": 48.0, "mem_used_gb": 15.2, "mem_total_gb": 31.7, "fan_rpm": 1020,
    }

    def test_all_builtin_contents_render_correct_size(self):
        for content in ("off", "clock", "system_info", "system_monitor", "text", "rainbow", "gauge"):
            for res, dims in (("warframe_320", (320, 320)), ("dv_320x240", (320, 240)),
                              ("bulk_960x540", (960, 540))):
                with self.subTest(content=content, res=res):
                    t = validate_lcd(content=content, resolution=res, brightness=80,
                                     gauge_source="cpu_temp")
                    frame = lcd_render.render_frame(t, self.STATS)
                    self.assertEqual(len(frame), dims[0] * dims[1] * 2)

    def test_960x540_jpeg_wire_output_matches_header_dims(self):
        from PIL import Image  # type: ignore
        p = lcd_transport.bulk_profile(10, 7)
        t = validate_lcd(content="system_monitor", resolution="bulk_960x540", brightness=85)
        t["_render_size"] = (540, 960)   # 旋转 90/270 时的竖屏逻辑画布
        logical = lcd_render.render_logical(t, self.STATS, None, now=time.time())
        self.assertEqual(logical.size, (540, 960))
        payload, angle = lcd_render.encode_wire(logical, p, 90, 85, False)
        self.assertEqual(angle, 90)
        im = Image.open(lcd_render.io.BytesIO(payload))
        self.assertEqual(im.size, (960, 540))
        self.assertLess(len(payload), lcd_render.MAX_JPEG_FRAME_BYTES)

    def test_rotation_changes_dimensions_but_not_byte_count(self):
        t = validate_lcd(content="system_monitor", resolution="dv_320x240")
        logical = lcd_render.render_logical(t, self.STATS, None, now=time.time())
        self.assertEqual(logical.size, (320, 240))
        profile = lcd_transport.scsi_profile(50)
        payload, angle = lcd_render.encode_wire(logical, profile, 0, 80, False)
        self.assertEqual(angle, 90)
        self.assertEqual(len(payload), 320 * 240 * 2)
        rotated, _ = lcd_render.encode_wire(logical, profile, 90, 80, False)
        self.assertEqual(len(rotated), len(payload))
        self.assertEqual(profile.wire_angle(90), 0)

    def test_clock_monitor_items_render(self):
        for kwargs in (
            {"content": "clock", "clock_items": ["time", "custom"],
             "text": "{cpu_temp}\n{cpu_usage}", "text_align": "left"},
            {"content": "clock", "clock_items": []},
            {"content": "system_monitor", "monitor_items": ["title", "cpu"],
             "monitor_title": "MY PC"},
            {"content": "system_monitor", "monitor_items": ["custom"],
             "text": "CPU {cpu_temp}"},
            {"content": "system_monitor", "monitor_items": []},
        ):
            with self.subTest(kwargs=kwargs):
                t = validate_lcd(resolution="dv_320x240", **kwargs)
                frame = lcd_render.render_frame(t, self.STATS)
                self.assertEqual(len(frame), 320 * 240 * 2)

    def test_gauge_fan_device_source(self):
        stats = {**self.STATS,
                 "fan_rpm": 1200,
                 "fan_rpms": {"fan.cpu": 900, "fan.gpu": 1500}}
        t = validate_lcd(content="gauge", gauge_count=4,
                         gauge_sources=["fan_rpm"] * 4,
                         gauge_fan_ids=["fan.cpu", "fan.gpu", "", "fan.missing"])
        metrics = lcd_render.gauge_metrics(t, stats)
        self.assertEqual(metrics[0][3], "900 RPM")
        self.assertEqual(metrics[1][3], "1500 RPM")
        self.assertEqual(metrics[2][3], "1200 RPM")
        self.assertEqual(metrics[3][3], "0 RPM")
        self.assertEqual(len(lcd_render.render_frame(t, stats)), 320 * 320 * 2)

    def test_multi_gauge_render(self):
        t = validate_lcd(content="gauge", resolution="dv_320x240", gauge_count=4,
                         gauge_sources=["cpu_temp", "gpu_temp", "cpu_usage", "manual"],
                         gauge_values=[10, 20, 30, 40])
        metrics = lcd_render.gauge_metrics(t, self.STATS)
        self.assertEqual(len(metrics), 4)
        self.assertEqual(metrics[3][3], "40%")
        self.assertEqual(len(lcd_render.render_frame(t, self.STATS)), 320 * 240 * 2)
        for count in (1, 2, 3, 4):
            t2 = validate_lcd(content="gauge", gauge_count=count)
            self.assertEqual(len(lcd_render.gauge_metrics(t2, self.STATS)), count)
            self.assertEqual(len(lcd_render.render_frame(t2, self.STATS)), 320 * 320 * 2)

    def test_media_fit_and_overlay(self):
        if not lcd_render.HAS_PIL:
            self.skipTest("Pillow 未安装")
        from PIL import Image, ImageDraw  # type: ignore
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "wide.png"
            img = Image.new("RGB", (400, 100), (200, 0, 0))
            ImageDraw.Draw(img).rectangle([150, 20, 250, 80], fill=(0, 0, 200))
            img.save(p)
            media = lcd_render.MediaManager()
            try:
                t = validate_lcd(content="image", resolution="dv_320x240",
                                 media_path=str(p), media_fit="contain",
                                 media_items=["overlay"], text="CPU {cpu_temp}",
                                 text_align="left")
                frame = lcd_render.render_logical(t, self.STATS, media, now=time.time())
                self.assertEqual(frame.size, (320, 240))
                self.assertEqual(frame.getpixel((160, 10)), (0, 0, 0))
                t2 = validate_lcd(content="image", resolution="dv_320x240",
                                  media_path=str(p), media_fit="cover")
                frame2 = lcd_render.render_logical(t2, self.STATS, media, now=time.time())
                self.assertEqual(frame2.size, (320, 240))
            finally:
                media.close()

    def test_rainbow_theme_all_contents_render(self):
        for content in ("clock", "system_info", "system_monitor", "text", "gauge", "rainbow"):
            with self.subTest(content=content):
                t = validate_lcd(content=content, theme_color="rainbow", resolution="dv_320x240")
                frame = lcd_render.render_frame(t, self.STATS)
                self.assertEqual(len(frame), 320 * 240 * 2)

    def test_rgb565_byte_order_and_bgr(self):
        from PIL import Image  # type: ignore
        img = Image.new("RGB", (1, 1), (255, 0, 0))
        self.assertEqual(lcd_render.encode_rgb565(img, big_endian=False), b"\x00\xf8")
        self.assertEqual(lcd_render.encode_rgb565(img, big_endian=True), b"\xf8\x00")
        self.assertEqual(lcd_render.encode_rgb565(img, big_endian=False, invert=True), b"\x1f\x00")
        del Image

    def test_text_template_vars_and_multiline(self):
        stats = {"cpu_temp": 42.4, "cpu_usage": 19.2, "gpu_temp": 27.6,
                 "gpu_usage": 38.0, "mem_percent": 55.0, "fan_rpm": 1152.0}
        out = lcd_render.expand_text_vars(
            "CPU {cpu_temp} {cpu_usage} FAN {fan_rpm} {unknown}", stats, now=time.time())
        self.assertIn("CPU 42°C 19%", out)
        self.assertIn("FAN 1152", out)
        self.assertIn("{unknown}", out)
        t = validate_lcd(content="text", resolution="dv_320x240",
                         text="LINE1 {cpu_temp}\nLINE2 {gpu_usage}", text_align="left")
        frame = lcd_render.render_frame(t, stats)
        self.assertEqual(len(frame), 320 * 240 * 2)

    def test_system_info_custom_items(self):
        t = validate_lcd(content="system_info", resolution="dv_320x240",
                         info_title="MY PC {cpu_temp}", info_items=["title", "ram", "fan", "custom"],
                         text="hello {gpu_usage}", text_align="right")
        self.assertEqual(t["info_items"], ["title", "ram", "fan", "custom"])
        frame = lcd_render.render_frame(t, self.STATS)
        self.assertEqual(len(frame), 320 * 240 * 2)
        lines = lcd_render._system_info_lines(t, self.STATS, time.time(), (0, 229, 255))
        texts = [x[0] for x in lines]
        self.assertEqual(len(texts), 4)
        self.assertTrue(texts[0].startswith("MY PC "))
        self.assertTrue(texts[1].startswith("RAM "))
        self.assertTrue(texts[2].startswith("FAN "))
        self.assertEqual(texts[3], "HELLO 66%")
        t_empty = validate_lcd(content="system_info", info_items=[])
        self.assertEqual(t_empty["info_items"], [])
        self.assertEqual(len(lcd_render.render_frame(t_empty, self.STATS)), 320 * 320 * 2)

    def test_gauge_metric_sources(self):
        t = validate_lcd(content="gauge", gauge_source="gpu_usage")
        v, mx, label, display = lcd_render.gauge_metric(t, self.STATS)
        self.assertEqual((v, mx, label, display), (66.0, 100.0, "GPU LOAD", "66%"))
        t2 = validate_lcd(content="gauge", gauge_source="manual", gauge=73)
        self.assertEqual(lcd_render.gauge_metric(t2, self.STATS)[3], "73%")

    def test_image_and_gif_media(self):
        if not lcd_render.HAS_PIL:
            self.skipTest("Pillow 未安装")
        from PIL import Image, ImageDraw  # type: ignore
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            img = Image.new("RGB", (400, 300), (20, 40, 60))
            ImageDraw.Draw(img).ellipse([100, 50, 300, 250], fill=(0, 229, 255))
            img.save(p / "a.png")
            frames = []
            for i in range(4):
                f = Image.new("RGB", (100, 100), (10, 10, 20))
                ImageDraw.Draw(f).rectangle([10 + i * 10, 10, 60 + i * 10, 90], fill=(255, 90, 0))
                frames.append(f)
            frames[0].save(p / "a.gif", save_all=True, append_images=frames[1:], duration=100, loop=0)
            media = lcd_render.MediaManager()
            try:
                t = validate_lcd(content="image", resolution="dv_320x240", media_path=str(p / "a.png"))
                frame = lcd_render.render_logical(t, {}, media, now=time.time())
                self.assertEqual(frame.size, (320, 240))
                payload, _ = lcd_render.encode_wire(frame, lcd_transport.scsi_profile(50), 0, 80, False)
                self.assertEqual(len(payload), 320 * 240 * 2)
                media.close()
                t2 = validate_lcd(content="gif", resolution="warframe_320", media_path=str(p / "a.gif"))
                f1 = lcd_render.render_logical(t2, {}, media, now=100.0)
                f2 = lcd_render.render_logical(t2, {}, media, now=100.25)
                self.assertEqual(f1.size, (320, 320))
                self.assertIsNotNone(f2)
                self.assertNotEqual(f1.tobytes(), f2.tobytes())
            finally:
                media.close()

    def test_video_media_when_ffmpeg(self):
        exe = lcd_render.find_ffmpeg()
        if not exe:
            self.skipTest("ffmpeg 不可用")
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "a.mp4"
            subprocess.run([exe, "-y", "-hide_banner", "-loglevel", "error",
                            "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10", "-t", "0.5",
                            "-pix_fmt", "yuv420p", str(mp4)], check=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            media = lcd_render.MediaManager()
            try:
                t = validate_lcd(content="video", resolution="dv_320x240", media_path=str(mp4), fps=10)
                frame = lcd_render.render_logical(t, {}, media, now=time.time())
                self.assertEqual(frame.size, (320, 240))
            finally:
                media.close()


class TestRgbRainbowWebUi(unittest.TestCase):
    def test_rainbow_hides_color_and_lcd_follow_handles_rainbow(self):
        html = (ROOT / "devices" / "ui" / "webui" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="rgb-color-field"', html)
        self.assertIn('id="demo-color-field"', html)
        self.assertIn("const musicRainbow = isMusic && musicForm && musicForm.color_mode==='rainbow';", html)
        self.assertIn("cf.style.display = (rgbMode==='rainbow' || isWave || isCustom || musicRainbow) ? 'none' : ''", html)
        self.assertIn("cf.style.display = (v.mode==='rainbow' || isWave || isCustom) ? 'none' : ''", html)
        self.assertIn("function lcdFollowRgbInfo()", html)
        self.assertIn("rainbow:true", html)
        self.assertIn("rgb_color", html)


class TestWebBridgeLcdControl(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "lcd_bridge_cfg.json"
        self.cfg.write_text(json.dumps({"devices": [
            {"id": "rgb.v1", "name": "虚拟灯", "category": "rgb", "vendor": "V", "adapter": "virtual"},
            {"id": "lcd.v1", "name": "虚拟屏", "category": "lcd", "vendor": "V", "adapter": "virtual"},
        ]}), encoding="utf-8")
        self.mgr = DeviceManager(self.cfg)

        class DummyApp:
            def hide_to_background(self): pass
            def show_panel(self): pass
            def request_exit(self): pass

        from devices.ui.web_bridge import WebBridgeServer
        self.server = WebBridgeServer(self.mgr, DummyApp())

    def tearDown(self):
        self.mgr.shutdown()
        try:
            self.server.httpd.server_close()
        except Exception:
            pass
        self.tmp.cleanup()
        state = ROOT / "runtime" / "state_lcd_bridge_cfg.json"
        if state.exists():
            state.unlink()

    def test_state_has_lcd_control_and_new_ranges(self):
        data = self.server.state_payload()
        self.assertIn("lcd_control", data)
        self.assertIn("trcc_running", data["lcd_control"])
        self.assertIn("scsi_needs_admin", data["lcd_control"])
        self.assertIn("scsi_ready", data["lcd_control"])
        self.assertIn("system_monitor", data["ranges"]["lcd_contents"])
        self.assertIn("video", data["ranges"]["lcd_contents"])
        self.assertIn("dv_320x240", data["ranges"]["resolutions"])
        self.assertIn("gpu_temp", data["ranges"]["lcd_gauge_sources"])
        self.assertIn("left", data["ranges"]["lcd_text_aligns"])
        self.assertIn("ram", data["ranges"]["lcd_info_items"])

    def test_stats_payload_matches_render_inputs(self):
        data = self.server.stats_payload()
        self.assertTrue(data["ok"])
        self.assertIn("telemetry", data)
        self.assertIn("cpu_usage", data["telemetry"])
        self.assertIn("mem_percent", data["telemetry"])

    def test_grant_scsi_helper_action(self):
        from unittest import mock
        with mock.patch.object(lcd_transport, "ensure_scsi_helper",
                               return_value={"port": 5566, "token": "t"}) as ensure:
            res = self.server.dispatch({"action": "lcd_grant_scsi"})
        self.assertTrue(res["granted"])
        self.assertEqual(res["port"], 5566)
        ensure.assert_called_once_with(allow_launch=True)

    def test_upload_media(self):
        from devices.ui import web_bridge
        orig = web_bridge.MEDIA_DIR
        web_bridge.MEDIA_DIR = Path(self.tmp.name) / "lcd_media"
        try:
            res = self.server.save_upload("../../evil.png", b"\x89PNG\r\n\x1a\n" + b"x" * 16)
            self.assertEqual(Path(res["path"]).parent, web_bridge.MEDIA_DIR)
            self.assertEqual(Path(res["path"]).name, "evil.png")
            self.assertTrue(Path(res["path"]).is_file())
            with self.assertRaises(ValueError):
                self.server.save_upload("bad.exe", b"x")
        finally:
            web_bridge.MEDIA_DIR = orig


if __name__ == "__main__":
    unittest.main()
