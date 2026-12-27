"""MXDexDeviceController 单元测试（无需真实硬件）。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices import adapters, constants as C
from devices.adapters.colorful_gpu import (
    build_breathing_packet,
    build_direct_packet,
    build_off_packet,
    build_spectrum_packet,
    finalize_crc,
)
from devices.adapters.thermalright_lcd import render_frame
from devices.core import DeviceManager
from devices.models import (
    DeviceDescriptor,
    compute_fan_duty,
    interpolate_curve,
    validate_fan,
    validate_lcd,
    validate_rgb,
)


class TestProtocol(unittest.TestCase):
    def test_crc_additive_le(self):
        pkt = finalize_crc(bytes([0xAA, 0xEF, 0x12, 0x03, 0x03, 0x00, 0x00,
                                  0x68, 0x01, 0xFF, 0x01, 0x05, 0x01, 0x00, 0x00]))
        self.assertEqual(pkt.hex(" ").upper(), "AA EF 12 03 03 00 00 68 01 FF 01 05 01 20 03")

    def test_spectrum_matches_verified_hardware_packet(self):
        pkt = build_spectrum_packet(speed=5, direction="forward", brightness=255)
        self.assertEqual(pkt.hex(" ").upper(), "AA EF 12 03 03 00 00 68 01 FF 01 05 01 20 03")

    def test_packet_lengths(self):
        self.assertEqual(len(build_off_packet()), 7)
        self.assertEqual(len(build_direct_packet("#00FF88", 200)), 11)
        self.assertEqual(len(build_breathing_packet("#00FF88", 5)), 20)
        self.assertEqual(len(build_spectrum_packet(5)), 15)

    def test_v2_direct_packet(self):
        from devices.adapters.colorful_gpu import build_rgb_packet_v2
        target = validate_rgb(mode="static", color="#FFFFFF", brightness=100)
        pkt = build_rgb_packet_v2(target)
        self.assertEqual(len(pkt), 122)
        self.assertEqual(pkt[:6], bytes.fromhex("AA EF 01 04 88 26"))
        self.assertEqual(pkt[6:120], b"\xff" * 114)
        crc = sum(pkt[:120]) & 0xFFFF
        self.assertEqual((pkt[120], pkt[121]), (crc & 0xFF, crc >> 8))
        off = build_rgb_packet_v2({**target, "mode": "off", "brightness": 0})
        self.assertEqual(off[6:120], b"\x00" * 114)
        dim = build_rgb_packet_v2({**target, "brightness": 50})
        self.assertEqual(dim[6:9], b"\x80\x80\x80")
        rainbow = build_rgb_packet_v2({**target, "mode": "rainbow"})
        self.assertEqual(len(rainbow), 122)
        self.assertNotEqual(rainbow[6:9], rainbow[9:12])
        reverse = build_rgb_packet_v2({**target, "mode": "rainbow", "direction": "reverse"})
        self.assertNotEqual(reverse[9:12], rainbow[9:12])

    def test_v2_subsystem_table(self):
        self.assertEqual(C.GPU_V2_PACKET_LEN, 122)
        self.assertEqual(C.GPU_V2_LED_COUNT, 38)
        for subsys in (0x12007377, 0x13007377, 0x13017377):
            self.assertIn(subsys, C.GPU_V2_SUBSYSTEMS)

    def test_gpu_protocol_selection(self):
        from types import SimpleNamespace
        from devices.adapters.colorful_gpu import ColorfulV1GpuAdapter
        desc = DeviceDescriptor("rgb.gpu", "GPU", C.Category.RGB, "Colorful", "colorful_gpu_v1")
        ad = ColorfulV1GpuAdapter(desc)
        ad._nvapi = SimpleNamespace(subsys=0x13007377)   # iGame RTX 4070 水神
        self.assertEqual(ad._select_protocol(), "v2")
        ad._nvapi = SimpleNamespace(subsys=0x15007377)   # iGame RTX 4070 Ultra W (V1)
        self.assertEqual(ad._select_protocol(), "v1")
        ad.options["protocol"] = "v1"
        ad._nvapi = SimpleNamespace(subsys=0x13007377)
        self.assertEqual(ad._select_protocol(), "v1")


class TestValidation(unittest.TestCase):
    def test_rgb_ranges(self):
        self.assertEqual(validate_rgb(color="#112233", brightness=50)["color"], "#112233")
        for kwargs in ({"brightness": 101}, {"speed": 0}, {"direction": "sideways"},
                       {"color": "#GGGGGG"}, {"led_count": 81}, {"mode": "unknown"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                validate_rgb(**kwargs)

    def test_fan_ranges_and_curve(self):
        t = validate_fan(strategy="curve", curve=[[30, 20], [60, 60], [85, 100]],
                         stop_temp=35, hysteresis=3, min_duty=20)
        self.assertEqual(t["curve"], [[30, 20], [60, 60], [85, 100]])
        # 占空比必须随温度单调不减
        self.assertEqual(validate_fan(curve=[[37, 42], [46, 100], [47, 100]])["curve"],
                         [[37, 42], [46, 100], [47, 100]])
        self.assertEqual(validate_fan(curve=[[37, 42], [46, 50], [47, 50]])["curve"],
                         [[37, 42], [46, 50], [47, 50]])
        for kwargs in ({"duty": 101}, {"stop_temp": 61}, {"hysteresis": 0},
                       {"curve": [[50, 20], [40, 30]]}, {"curve": [[30, 20]]},
                       {"curve": [[37, 42], [46, 100], [47, 50]]}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                validate_fan(**kwargs)

    def test_fan_duty_strategy(self):
        curve = [[30, 20], [50, 50], [70, 80], [85, 100]]
        self.assertEqual(interpolate_curve(curve, 40), 35)
        self.assertEqual(compute_fan_duty(validate_fan(strategy="manual", duty=65), 40), 65)
        self.assertEqual(compute_fan_duty(validate_fan(strategy="stop"), 40), 0)
        # 水泵最小占空比下限：停转/手动低于下限均被抬升
        self.assertEqual(compute_fan_duty(validate_fan(strategy="stop"), 40, min_floor=15), 15)
        self.assertEqual(compute_fan_duty(validate_fan(strategy="manual", duty=5), 40, min_floor=15), 15)
        self.assertEqual(compute_fan_duty(validate_fan(strategy="curve", curve=curve,
                                                      stop_temp=45, hysteresis=3), 40), 0)
        self.assertEqual(compute_fan_duty(validate_fan(strategy="curve", curve=curve), 95, True), 100)

    def test_lcd_ranges(self):
        self.assertEqual(validate_lcd(content="clock", brightness=60, fps=10)["content"], "clock")
        for kwargs in ({"brightness": 101}, {"fps": 31}, {"rotation": 45},
                       {"timeout": 61}, {"text": "X" * 65}, {"gauge": 101}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                validate_lcd(**kwargs)

    def test_lcd_frame(self):
        t = validate_lcd(content="text", text="MXDex", resolution="warframe_320")
        self.assertEqual(len(render_frame(t)), 320 * 320 * 2)
        t2 = validate_lcd(content="rainbow", resolution="dv_854x480", pixel_order="rgb565_be")
        self.assertEqual(len(render_frame(t2)), 854 * 480 * 2)
        self.assertEqual(len(render_frame(t)), len(render_frame(t)))


class TestManager(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "test_manager_devices.json"
        self.cfg.write_text(json.dumps({"devices": [
            {"id": "rgb.v1", "name": "虚拟灯1", "category": "rgb", "vendor": "V",
             "adapter": "virtual"},
            {"id": "rgb.v2", "name": "虚拟灯2", "category": "rgb", "vendor": "V",
             "adapter": "virtual"},
            {"id": "fan.v1", "name": "虚拟风扇", "category": "fan", "vendor": "V",
             "adapter": "virtual"},
            {"id": "lcd.v1", "name": "虚拟屏", "category": "lcd", "vendor": "V",
             "adapter": "virtual"},
        ]}), encoding="utf-8")
        self.mgr = DeviceManager(self.cfg)

    def tearDown(self):
        self.tmp.cleanup()
        state = ROOT / "runtime" / "state_test_manager_devices.json"
        if state.exists():
            state.unlink()

    def test_load_and_status(self):
        self.assertEqual(self.mgr.summary()["devices"], 4)
        self.assertEqual(self.mgr.summary()["online"], 4)
        self.assertEqual(self.mgr.summary()["by_category"], {"rgb": 2, "fan": 1, "lcd": 1, "gpu": 0})

    def test_rgb_sync_and_apply(self):
        st = self.mgr.set_rgb("rgb.v1", mode="static", color="#00FF88", brightness=80)
        self.assertEqual(st.actual["color"], "#00FF88")
        changed = self.mgr.sync_rgb_all(mode="rainbow", speed=6)
        self.assertEqual(len(changed), 2)
        self.assertEqual(self.mgr.get("rgb.v2").actual["mode"], "rainbow")

    def test_fan_and_lcd(self):
        st = self.mgr.set_fan("fan.v1", strategy="manual", duty=75)
        self.assertEqual(st.actual["computed_duty"], 75)
        st = self.mgr.set_lcd("lcd.v1", content="clock", brightness=40, fps=15)
        self.assertEqual(st.actual["fps"], 15)

    def test_virtual_specs_customization(self):
        st = self.mgr.set_device_specs("rgb.v1", led_count=48, max_rpm=6000, resolution="dv_320x240")
        specs = self.mgr.device_specs("rgb.v1")
        self.assertEqual((specs["led_count"], specs["max_rpm"], specs["resolution"]),
                         (48, 6000, "dv_320x240"))
        self.assertEqual(st.target["led_count"], 48)
        self.assertEqual(st.telemetry["led_count"], 48)
        self.assertEqual(st.telemetry["max_rpm"], 6000)
        self.assertEqual(st.telemetry["fan_rpm"], 2400)   # 默认占空比 40% × 6000
        self.assertEqual(st.telemetry["resolution"], "320x240")
        self.assertIn("48 颗灯珠", self.mgr.online_summary(st))

        fan = self.mgr.set_device_specs("fan.v1", max_rpm=5000)
        self.assertEqual(fan.telemetry["fan_rpm"], 2000)
        self.assertIn("RPM", self.mgr.online_summary(fan))

        lcd = self.mgr.set_device_specs("lcd.v1", resolution="square_480")
        self.assertEqual(lcd.telemetry["resolution"], "480x480")
        self.assertEqual(self.mgr.device_detail(lcd)["resolution"], "480x480")
        self.assertEqual(self.mgr.online_summary(lcd), "在线 · 480x480")

        # 应用灯效时灯珠数量同步进设备信息
        self.mgr.set_rgb("rgb.v1", mode="rainbow", led_count=24)
        self.assertEqual(self.mgr.device_specs("rgb.v1")["led_count"], 24)

        for bad in ({"led_count": 0}, {"led_count": 81}, {"max_rpm": 50},
                    {"max_rpm": 20000}, {"resolution": "nope"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.mgr.set_device_specs("rgb.v1", **bad)

        # 重新加载后规格保持
        mgr2 = DeviceManager(self.cfg)
        self.assertEqual(mgr2.device_specs("rgb.v1")["led_count"], 24)
        self.assertEqual(mgr2.device_specs("rgb.v1")["max_rpm"], 6000)
        self.assertEqual(mgr2.device_specs("rgb.v1")["resolution"], "dv_320x240")
        self.assertEqual(mgr2.device_specs("fan.v1")["max_rpm"], 5000)
        self.assertEqual(mgr2.device_specs("lcd.v1")["resolution"], "square_480")

    def test_preset_and_monitor(self):
        changed = self.mgr.apply_preset("quiet")
        self.assertEqual(len(changed), 4)
        self.assertEqual(self.mgr.get("rgb.v1").target["color"], "#1E5EFF")
        self.mgr.monitor(interval=0.5, duration=0.55)

    def test_errors(self):
        with self.assertRaises(KeyError):
            self.mgr.set_rgb("not.exist", mode="static")
        with self.assertRaises(ValueError):
            self.mgr.set_rgb("rgb.v1", brightness=200)
        with self.assertRaises(ValueError):
            self.mgr.set_fan("fan.v1", strategy="manual", duty=150)
        with self.assertRaises(ValueError):
            self.mgr.set_lcd("lcd.v1", fps=99)

    def test_log_category_and_dedupe(self):
        self.mgr._log("OK", "fan.v1", "FAN 自动重同步 (mode=bridge, ack=True)", category="auto")
        for _ in range(8):
            self.mgr._log("OK", "fan.v1", "FAN 自动重同步 (mode=bridge, ack=True)", category="auto")
        self.mgr._log("ERROR", "fan.v1", "下发失败")
        autos = [l for l in self.mgr.logs if l.get("category") == "auto"]
        errors = [l for l in self.mgr.logs if l.get("category") == "error"]
        self.assertEqual(len(autos), 1)
        self.assertEqual(autos[0]["repeat"], 9)
        self.assertEqual(errors[0]["level"], "ERROR")

    def test_lcd_presence_allocation(self):
        from devices import hardware
        orig = hardware.present_device_ids
        try:
            hardware.present_device_ids = lambda: [
                r"USB\VID_87AD&PID_70DB\AAA",
                r"USB\VID_0402&PID_3922\CCC",
                r"USBSTOR\DISK&VEN_USBLCD&PROD_USB_PRC_SYSTEM\DDD",
                r"STORAGE\VOLUME\_??_USBSTOR#DISK&VEN_USBLCD\EEE",
            ]
            self.mgr.add_device(DeviceDescriptor(
                "lcd.1", "屏1", C.Category.LCD, "T", "virtual",
                options={"detect": "VID_87AD&PID_70DB"}))
            self.mgr.add_device(DeviceDescriptor(
                "lcd.2", "屏2", C.Category.LCD, "T", "virtual",
                options={"detect": "VID_87AD&PID_70DB"}))
            self.mgr.add_device(DeviceDescriptor(
                "lcd.dv", "DV屏", C.Category.LCD, "T", "virtual",
                options={"detect": "VID_0402&PID_3922|VEN_USBLCD"}))
            pres = self.mgr._lcd_presence()
            self.assertTrue(pres["lcd.1"])
            self.assertFalse(pres["lcd.2"])
            self.assertTrue(pres["lcd.dv"])
            self.mgr.refresh()
            self.assertTrue(self.mgr.get("lcd.1").online)
            self.assertFalse(self.mgr.get("lcd.2").online)
            self.assertTrue(self.mgr.get("lcd.dv").online)
            # 拔掉 DV 屏（仅剩 87AD 屏），DV 项应离线
            hardware.present_device_ids = lambda: [r"USB\VID_87AD&PID_70DB\AAA"]
            self.mgr.refresh()
            self.assertFalse(self.mgr.get("lcd.dv").online)
            # 两个 USB 显示都接回时两块 87AD 均在线
            hardware.present_device_ids = lambda: [
                r"USB\VID_87AD&PID_70DB\AAA", r"USB\VID_87AD&PID_70DB\BBB",
                r"USB\VID_0402&PID_3922\CCC",
            ]
            self.mgr.refresh()
            self.assertTrue(self.mgr.get("lcd.2").online)
            self.assertTrue(self.mgr.get("lcd.dv").online)
        finally:
            hardware.present_device_ids = orig

    def test_extension(self):
        class CustomAdapter(adapters.DeviceAdapter):
            name = "unit_test_custom"
            capabilities = ("rgb",)

            def apply_rgb(self, target):
                return {**target, "custom": True}

        self.mgr.register_adapter(CustomAdapter)
        desc = DeviceDescriptor("rgb.custom", "自定义", C.Category.RGB, "V", "unit_test_custom")
        self.mgr.add_device(desc)
        st = self.mgr.set_rgb("rgb.custom", mode="static", color="#123456")
        self.assertTrue(st.actual["custom"])
        self.assertEqual(st.actual["color"], "#123456")


class TestGuiAndAutostart(unittest.TestCase):
    def test_startup_command(self):
        from devices import autostart
        cmd = autostart.startup_command()
        self.assertIn("--background", cmd)
        self.assertIn("MXDexDeviceController.py", cmd)
        if sys.platform == "win32":
            self.assertIn("pythonw.exe", cmd)

    def test_cli_parsers(self):
        from devices.ui.cli import build_parser
        ap = build_parser()
        self.assertEqual(ap.parse_args(["panel"]).cmd, "panel")
        self.assertEqual(ap.parse_args(["background"]).cmd, "background")
        self.assertEqual(ap.parse_args(["--background"]).bg_flag, True)
        self.assertEqual(ap.parse_args(["autostart", "enable"]).action, "enable")
        # 原有命令行参数保持兼容
        old = ap.parse_args(["rgb", "all", "--mode", "rainbow", "--speed", "6"])
        self.assertEqual(old.cmd, "rgb")
        self.assertEqual(old.speed, 6)


class TestWebBridge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "test_bridge_devices.json"
        self.cfg.write_text(json.dumps({"devices": [
            {"id": "rgb.v1", "name": "虚拟灯", "category": "rgb", "vendor": "V", "adapter": "virtual"},
            {"id": "fan.v1", "name": "虚拟风扇", "category": "fan", "vendor": "V", "adapter": "virtual"},
            {"id": "lcd.v1", "name": "虚拟屏", "category": "lcd", "vendor": "V", "adapter": "virtual"},
        ]}), encoding="utf-8")
        self.mgr = DeviceManager(self.cfg)

        class DummyApp:
            def __init__(self): self.background = False
            def hide_to_background(self): self.background = True
            def show_panel(self): self.background = False
            def request_exit(self): pass

        from devices.ui.web_bridge import WebBridgeServer
        self.app = DummyApp()
        self.server = WebBridgeServer(self.mgr, self.app)

    def tearDown(self):
        try:
            self.server.httpd.server_close()
        except Exception:
            pass
        self.tmp.cleanup()
        state = ROOT / "runtime" / "state_test_bridge_devices.json"
        if state.exists():
            state.unlink()

    def test_state_payload(self):
        data = self.server.state_payload()
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["devices"]), 3)
        self.assertIn("rgb_modes", data["ranges"])
        self.assertIn("autostart", data)
        self.assertIn("nav_order", data)

    def test_dispatch(self):
        self.server.dispatch({"action": "rgb", "device": "rgb.v1", "mode": "static", "color": "#112233"})
        self.assertEqual(self.mgr.get("rgb.v1").target["color"], "#112233")
        res = self.server.dispatch({"action": "fan", "device": "fan.v1", "strategy": "manual", "duty": 66})
        self.assertEqual(res["computed_duty"], 66)
        self.server.dispatch({"action": "lcd", "device": "lcd.v1", "content": "clock"})
        self.assertEqual(self.mgr.get("lcd.v1").target["content"], "clock")
        self.server.dispatch({"action": "preset", "name": "quiet"})
        self.server.dispatch({"action": "background"})
        self.assertTrue(self.app.background)
        with self.assertRaises(ValueError):
            self.server.dispatch({"action": "unknown"})

    def test_rgb_feedback_distinguishes_bridge(self):
        self.mgr.add_device(DeviceDescriptor(
            "rgb.asrock", "华擎主板", C.Category.RGB, "ASRock", "asrock_polychrome",
            options={"bridge_dir": self.tmp.name}))
        res = self.server.dispatch({"action": "rgb", "device": "rgb.asrock",
                                    "mode": "static", "color": "#FFFFFF"})
        self.assertTrue(res["warn"])
        self.assertIn("桥接", res["message"])
        self.assertEqual(res["mode"], "bridge")
        res_all = self.server.dispatch({"action": "rgb", "device": "all",
                                        "mode": "static", "color": "#FFFFFF"})
        self.assertTrue(res_all["warn"])
        self.assertIn("桥接 1 台", res_all["message"])
        self.assertIn("仿真 1 台", res_all["message"])


class TestTrayMenu(unittest.TestCase):
    def test_menu_dispatch(self):
        if sys.platform != "win32":
            self.skipTest("仅 Windows")
        from devices.ui import tray

        events = []
        t = tray.TrayIcon(
            title="t",
            on_open=lambda: events.append("open"),
            on_hide=lambda: events.append("hide"),
            on_toggle_autostart=lambda: events.append("auto"),
            on_exit=lambda: events.append("exit"),
            on_restart=lambda: events.append("restart"),
        )
        real = tray._user32

        class Fake:
            def __init__(self, cmd):
                self.cmd = cmd
                self.flags = []
                self.items = []

            def CreatePopupMenu(self): return 1
            def AppendMenuW(self, menu, flags, item_id, text):
                self.items.append(text)
                return 1
            def SetForegroundWindow(self, *a): return 1
            def BringWindowToTop(self, *a): return 1
            def GetCursorPos(self, ptr): return 1
            def TrackPopupMenu(self, *a):
                self.flags.append(a[1])
                return self.cmd
            def PostMessageW(self, *a): return 1
            def DestroyMenu(self, *a): return 1

        try:
            for cmd in (tray.MENU_OPEN, tray.MENU_HIDE, tray.MENU_AUTOSTART,
                        tray.MENU_RESTART, tray.MENU_EXIT):
                fake = Fake(cmd)
                tray._user32 = fake
                t._show_menu()
                self.assertEqual(fake.flags, [tray.TPM_RIGHTBUTTON | tray.TPM_RETURNCMD])
                self.assertEqual(fake.items[-2:], ["重启程序", "退出程序"])
        finally:
            tray._user32 = real
        self.assertEqual(events, ["open", "hide", "auto", "restart", "exit"])

    def test_stop_when_not_running(self):
        from pathlib import Path
        from devices.ui import web_panel
        orig_pid, orig_port = web_panel.PID_FILE, web_panel.PORT_FILE
        orig_find = web_panel._find_running_pids
        web_panel.PID_FILE = Path("nonexistent_pid_file")
        web_panel.PORT_FILE = Path("nonexistent_port_file")
        web_panel._find_running_pids = lambda: []
        try:
            msg = web_panel.stop_background_process()
            self.assertIn("未发现", msg)
        finally:
            web_panel.PID_FILE, web_panel.PORT_FILE = orig_pid, orig_port
            web_panel._find_running_pids = orig_find


class TestSingleInstance(unittest.TestCase):
    def test_mutex_detects_second_instance(self):
        if sys.platform != "win32":
            self.skipTest("仅 Windows")
        from devices.instance import SingleInstance
        g1 = SingleInstance("Local\\MXDexDeviceController_UnitTest_Mutex")
        g2 = SingleInstance("Local\\MXDexDeviceController_UnitTest_Mutex")
        try:
            self.assertFalse(g1.already_running is False and g2.already_running is False)
            self.assertTrue(g2.already_running)
        finally:
            g2.close()
            g1.close()


class TestFanControllers(unittest.TestCase):
    """逐控制器独立风扇策略：FanControl 自动发现 + 独立桥接目标 + GPU 温度源。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        self._old_fan_hw_env = os.environ.get("MXDEX_DISABLE_FAN_HW")
        os.environ["MXDEX_DISABLE_FAN_HW"] = "1"  # 单元测试禁止写真实主板 PWM
        self.fc_cfg = self.tmpdir / "userConfig.json"
        self.fc_cfg.write_text(json.dumps({
            "FanControl": {
                "Controls": [
                    {"NickName": "CPU Radiator Fan", "Identifier": "/lpc/nct6799d/control/0",
                     "Enable": True, "PairedFanSensor": {"Identifier": "/lpc/nct6799d/fan/0"},
                     "Calibration": [[0, 1762], [100, 3191]]},
                    {"NickName": "Case Fan", "Identifier": "/lpc/nct6799d/control/1",
                     "Enable": True, "PairedFanSensor": {"Identifier": "/lpc/nct6799d/fan/1"},
                     "Calibration": [[0, 808], [50, 1235], [100, 1931]]},
                    {"NickName": "整体控制", "Identifier": "/lpc/nct6799d/control/2",
                     "Enable": True, "PairedFanSensor": {"Identifier": "/lpc/nct6799d/fan/2"}},
                    {"NickName": "Fan #4", "Identifier": "/lpc/nct6799d/control/3", "Enable": False},
                    {"NickName": "CPU Water Pump", "Identifier": "/lpc/nct6799d/control/6",
                     "Enable": True, "PairedFanSensor": {"Identifier": "/lpc/nct6799d/fan/6"}},
                    {"NickName": "NVIDIA GeForce RTX 4070",
                     "Identifier": "NVApiWrapper/0-AD104-A/control/0", "Enable": True,
                     "PairedFanSensor": {"Identifier": "NVApiWrapper/0-AD104-A/fan/0"},
                     "Calibration": [[0, 1143], [50, 1473], [100, 2040]]},
                ],
                "FanSensors": [
                    {"Identifier": "/lpc/nct6799d/fan/2", "NickName": "CPU Fan"},
                ],
            }
        }, ensure_ascii=False), encoding="utf-8")
        self.state_file = ROOT / "runtime" / "state_test_fan_devices.json"

    def tearDown(self):
        self.tmp.cleanup()
        if self._old_fan_hw_env is None:
            os.environ.pop("MXDEX_DISABLE_FAN_HW", None)
        else:
            os.environ["MXDEX_DISABLE_FAN_HW"] = self._old_fan_hw_env
        if self.state_file.exists():
            self.state_file.unlink()

    def _write_devices(self, devices, name="test_fan_devices.json"):
        cfg = self.tmpdir / name
        cfg.write_text(json.dumps({"devices": devices}, ensure_ascii=False), encoding="utf-8")
        return cfg

    def test_discover_fancontrol_devices(self):
        from devices.adapters.fan_controller import discover_fancontrol_devices
        devices = discover_fancontrol_devices({"fancontrol_config": str(self.fc_cfg)})
        ids = [d["id"] for d in devices]
        self.assertEqual(ids, ["fan.fc.nct6799d_c0", "fan.fc.nct6799d_c1",
                               "fan.fc.nct6799d_c2", "fan.fc.nct6799d_c6", "fan.fc.gpu0"])
        gpu = devices[-1]
        self.assertEqual(gpu["name"], "NVIDIA GeForce RTX 4070")
        self.assertEqual(gpu["options"]["temp_source"], "gpu")
        self.assertEqual(devices[0]["options"]["temp_source"], "cpu")
        self.assertEqual(devices[0]["options"]["calibration"], [[0, 1762], [100, 3191]])
        # 无配置时返回空，由调用方回退到单设备模板
        self.assertEqual(discover_fancontrol_devices({"fancontrol_config": "none"}), [])

    def test_independent_bridge_controls(self):
        devices = [
            {"id": "fan.cpu", "name": "CPU Fan", "category": "fan", "vendor": "V", "adapter": "fan_pwm",
             "options": {"control_id": "/lpc/nct6799d/control/0", "channel": "control/0",
                         "bridge_dir": str(self.tmpdir), "fancontrol_config": "none",
                         "calibration": [[0, 1762], [100, 3191]]}},
            {"id": "fan.case", "name": "Case Fan", "category": "fan", "vendor": "V", "adapter": "fan_pwm",
             "options": {"control_id": "/lpc/nct6799d/control/1", "channel": "control/1",
                         "bridge_dir": str(self.tmpdir), "fancontrol_config": "none"}},
            {"id": "fan.gpu", "name": "GPU Fan", "category": "fan", "vendor": "V", "adapter": "fan_pwm",
             "options": {"control_id": "NVApiWrapper/0-AD104-A/control/0", "channel": "GPU_FAN1",
                         "temp_source": "gpu", "bridge_dir": str(self.tmpdir),
                         "fancontrol_config": "none"}},
        ]
        mgr = DeviceManager(self._write_devices(devices))
        mgr.set_fan("fan.cpu", strategy="manual", duty=30)
        mgr.set_fan("fan.case", strategy="manual", duty=70)
        mgr.set_fan("fan.gpu", strategy="manual", duty=55)
        self.assertEqual(mgr.get("fan.cpu").actual["computed_duty"], 30)
        self.assertEqual(mgr.get("fan.case").actual["computed_duty"], 70)
        self.assertEqual(mgr.get("fan.gpu").actual["computed_duty"], 55)
        targets = json.loads((self.tmpdir / "fan_targets.json").read_text(encoding="utf-8"))
        self.assertEqual(targets["schema_version"], 2)
        self.assertEqual(targets["controls"]["/lpc/nct6799d/control/0"]["target_duty"], 30)
        self.assertEqual(targets["controls"]["/lpc/nct6799d/control/1"]["target_duty"], 70)
        self.assertEqual(targets["controls"]["NVApiWrapper/0-AD104-A/control/0"]["target_duty"], 55)
        self.assertEqual(targets["channels"], {"control/0": 30, "control/1": 70, "GPU_FAN1": 55})
        # RPM 按 FanControl 校准表估算
        self.assertEqual(mgr.get("fan.cpu").actual["rpm"], 2191)

    def test_gpu_temp_source(self):
        devices = [
            {"id": "fan.cpu", "name": "CPU Fan", "category": "fan", "vendor": "V", "adapter": "fan_pwm",
             "options": {"control_id": "/lpc/nct6799d/control/0", "channel": "control/0",
                         "temp_source": "cpu", "bridge_dir": str(self.tmpdir),
                         "fancontrol_config": "none"}},
            {"id": "fan.gpu", "name": "GPU Fan", "category": "fan", "vendor": "V", "adapter": "fan_pwm",
             "options": {"control_id": "NVApiWrapper/0-AD104-A/control/0", "channel": "GPU_FAN1",
                         "temp_source": "gpu", "bridge_dir": str(self.tmpdir),
                         "fancontrol_config": "none"}},
        ]
        mgr = DeviceManager(self._write_devices(devices), auto_resync=False)
        mgr.telemetry = {"cpu_temp": 50.0, "gpu_temp": 70.0}
        curve = [[40, 20], [80, 80]]
        mgr.set_fan("fan.cpu", strategy="curve", curve=curve, min_duty=0)
        mgr.set_fan("fan.gpu", strategy="curve", curve=curve, min_duty=0)
        self.assertEqual(mgr.get("fan.cpu").actual["computed_duty"], 35)
        self.assertEqual(mgr.get("fan.gpu").actual["computed_duty"], 65)
        self.assertEqual(mgr.get("fan.gpu").actual["temperature"], 70.0)
        self.assertEqual(mgr.get("fan.cpu").actual["temperature"], 50.0)

    def test_auto_discover_and_sync_all(self):
        cfg = self._write_devices([{
            "id": "fan.fancontrol", "name": "风扇控制器", "category": "fan",
            "vendor": "V", "adapter": "fan_pwm",
            "options": {"auto_discover": "fancontrol",
                        "fancontrol_config": str(self.fc_cfg),
                        "bridge_dir": str(self.tmpdir)},
        }])
        mgr = DeviceManager(cfg, auto_resync=False)
        fans = mgr.list_devices(C.Category.FAN)
        self.assertEqual(len(fans), 5)
        # 水泵默认不加入「全部风扇控制器」批量列表，其余控制器默认加入
        self.assertFalse(mgr.in_fan_group("fan.fc.nct6799d_c6"))
        self.assertTrue(mgr.in_fan_group("fan.fc.nct6799d_c0"))
        self.assertTrue(mgr.in_fan_group("fan.fc.nct6799d_c1"))
        # 仅按控制器名检测「泵」/Pump，忽略其它字段
        pump_desc = DeviceDescriptor("fan.p", "水冷水泵", C.Category.FAN, "V", "fan_pwm",
                                     options={"control_id": "/x/control/0"})
        self.assertFalse(DeviceManager._default_fan_group(pump_desc))
        fan_desc = DeviceDescriptor("fan.f", "机箱风扇", C.Category.FAN, "V", "fan_pwm",
                                    options={"control_id": "/x/pump/control/0"})
        self.assertTrue(DeviceManager._default_fan_group(fan_desc))
        mgr.set_fan("fan.fc.nct6799d_c0", strategy="manual", duty=30)
        mgr.set_fan("fan.fc.nct6799d_c1", strategy="manual", duty=70)
        targets = json.loads((self.tmpdir / "fan_targets.json").read_text(encoding="utf-8"))
        self.assertEqual(targets["controls"]["/lpc/nct6799d/control/0"]["target_duty"], 30)
        self.assertEqual(targets["controls"]["/lpc/nct6799d/control/1"]["target_duty"], 70)
        changed = mgr.sync_fan_all(strategy="manual", duty=55)
        self.assertEqual(len(changed), 4)
        self.assertNotIn("fan.fc.nct6799d_c6", changed)
        for dev_id in changed:
            self.assertEqual(mgr.get(dev_id).actual["computed_duty"], 55)
        self.assertNotEqual(mgr.get("fan.fc.nct6799d_c6").actual.get("computed_duty"), 55)
        # 手动把水泵加入列表后，批量应用应包含水泵
        mgr.set_fan_group("fan.fc.nct6799d_c6", True)
        self.assertTrue(mgr.in_fan_group("fan.fc.nct6799d_c6"))
        changed = mgr.sync_fan_all(strategy="manual", duty=45)
        self.assertEqual(len(changed), 5)
        self.assertEqual(mgr.get("fan.fc.nct6799d_c6").actual["computed_duty"], 45)
        # 移出列表并重载管理配置验证持久化
        mgr.set_fan_group("fan.fc.nct6799d_c6", False)
        mgr.set_fan_group("fan.fc.nct6799d_c1", False)
        changed = mgr.sync_fan_all(strategy="manual", duty=35)
        self.assertEqual(len(changed), 3)
        reloaded = DeviceManager(cfg, auto_resync=False)
        self.assertFalse(reloaded.in_fan_group("fan.fc.nct6799d_c6"))
        self.assertFalse(reloaded.in_fan_group("fan.fc.nct6799d_c1"))
        self.assertTrue(reloaded.in_fan_group("fan.fc.nct6799d_c0"))
        # 预设同样跳过未加入批量列表的风扇
        changed_preset = reloaded.apply_preset("quiet")
        self.assertNotIn("fan.fc.nct6799d_c6", changed_preset)
        self.assertNotIn("fan.fc.nct6799d_c1", changed_preset)

    def test_pump_floor_and_stop_disabled(self):
        cfg = self._write_devices([
            {"id": "fan.pump", "name": "CPU 水冷水泵", "category": "fan", "vendor": "V",
             "adapter": "fan_pwm",
             "options": {"control_id": "/lpc/nct6799d/control/6", "channel": "control/6",
                         "bridge_dir": str(self.tmpdir), "fancontrol_config": "none",
                         "hardware_control": False}},
            {"id": "fan.case", "name": "机箱风扇", "category": "fan", "vendor": "V",
             "adapter": "fan_pwm",
             "options": {"control_id": "/lpc/nct6799d/control/1", "channel": "control/1",
                         "bridge_dir": str(self.tmpdir), "fancontrol_config": "none",
                         "hardware_control": False}},
        ], name="test_fan_pump.json")
        state_pump = ROOT / "runtime" / "state_test_fan_pump.json"
        try:
            mgr = DeviceManager(cfg, auto_resync=False)
            self.assertFalse(mgr.in_fan_group("fan.pump"))
            # 水泵禁用停转策略
            with self.assertRaises(ValueError):
                mgr.set_fan("fan.pump", strategy="stop")
            # 手动占空比/最低占空比/曲线/停转温度全部受水泵保护
            st = mgr.set_fan("fan.pump", strategy="manual", duty=5, min_duty=0, stop_temp=30,
                             curve=[[30, 0], [60, 10], [80, 100]])
            self.assertEqual(st.target["duty"], 15)
            self.assertEqual(st.target["min_duty"], 15)
            self.assertEqual(st.target["stop_temp"], 0)
            self.assertEqual(st.target["curve"], [[30, 15], [60, 15], [80, 100]])
            self.assertEqual(st.actual["computed_duty"], 15)
            # 静音内置曲线低温段为 0%，水泵仍不得低于 15%
            mgr.telemetry = {"cpu_temp": 25.0}
            st = mgr.set_fan("fan.pump", strategy="silent", min_duty=0, stop_temp=50)
            self.assertEqual(st.actual["computed_duty"], 15)
            # 自定义曲线低温段同样抬升到 15%
            st = mgr.set_fan("fan.pump", strategy="curve", min_duty=0,
                             curve=[[30, 0], [60, 5], [80, 100]])
            self.assertEqual(st.target["curve"], [[30, 15], [60, 15], [80, 100]])
            self.assertEqual(st.actual["computed_duty"], 15)
            # 非水泵控制器不受 15% 下限限制
            st_case = mgr.set_fan("fan.case", strategy="manual", duty=5, min_duty=0)
            self.assertEqual(st_case.target["duty"], 5)
            self.assertEqual(st_case.actual["computed_duty"], 5)
            # 批量停转跳过水泵，其余风扇生效
            mgr.set_fan_group("fan.pump", True)
            changed = mgr.sync_fan_all(strategy="stop")
            self.assertIn("fan.case", changed)
            self.assertNotIn("fan.pump", changed)
            self.assertNotEqual(mgr.get("fan.pump").target["strategy"], "stop")
        finally:
            if state_pump.exists():
                state_pump.unlink()

    def test_no_fancontrol_config_falls_back_to_single_device(self):
        cfg = self._write_devices([{
            "id": "fan.fancontrol", "name": "风扇控制器", "category": "fan",
            "vendor": "V", "adapter": "fan_pwm",
            "options": {"auto_discover": "fancontrol", "fancontrol_config": "none",
                        "bridge_dir": str(self.tmpdir)},
        }], name="test_fan_fallback.json")
        state_fallback = ROOT / "runtime" / "state_test_fan_fallback.json"
        try:
            mgr = DeviceManager(cfg, auto_resync=False)
            self.assertEqual(len(mgr.list_devices(C.Category.FAN)), 1)
            st = mgr.set_fan("fan.fancontrol", strategy="manual", duty=45)
            self.assertEqual(st.actual["computed_duty"], 45)
            targets = json.loads((self.tmpdir / "fan_targets.json").read_text(encoding="utf-8"))
            self.assertIn("legacy/fan.fancontrol", targets["controls"])
        finally:
            if state_fallback.exists():
                state_fallback.unlink()

    def test_virtual_temp_does_not_override_real_cpu_temp(self):
        cfg = self._write_devices([{
            "id": "fan.virtual", "name": "虚拟风扇", "category": "fan", "vendor": "V",
            "adapter": "virtual", "options": {"max_rpm": 3000},
        }])
        mgr = DeviceManager(cfg, auto_resync=False)
        mgr._merge_telemetry({"adapter": "fan_pwm", "cpu_temp": 38.0})
        mgr._merge_telemetry({"adapter": "virtual", "cpu_temp": 44.0})
        self.assertEqual(mgr.telemetry["cpu_temp"], 38.0)


class TestFanHardware(unittest.TestCase):
    """Nuvoton NCT6799D 端口 I/O 逻辑与适配器硬件直控路径（假 IO，不触碰真实硬件）。"""

    def _fake_io(self):
        class FakeIO:
            CMD_TO_OUT = {0x109: 0x001, 0x209: 0x003, 0x309: 0x011,
                          0x809: 0x013, 0x909: 0x015}

            def __init__(self):
                self.regs = {0x804F: 0x5C, 0x004F: 0xA3,
                             0x202: 0x42, 0x209: 0x56, 0x003: 0x56,
                             0x4B2: 0x2E, 0x4B3: 0x04,
                             0x075: 0x28, 0x076: 0x80}
                self.ldn = 1
                self.cfg_reg = 0
                self.hwm_addr_reg = 0
                self.hwm_bank = 0
                self.hwm_reg = 0

            def inp(self, port):
                if port == 0x2F:
                    if self.cfg_reg == 0x20:
                        return 0xD8
                    if self.cfg_reg == 0x21:
                        return 0x02
                    if self.cfg_reg == 0x07:
                        return 0x01
                    if self.ldn == 0x0B:
                        return {0x30: 0x09, 0x60: 0x02, 0x61: 0x90}.get(self.cfg_reg, 0)
                    return 0
                if port == 0x296:
                    return self.regs.get((self.hwm_bank << 8) | self.hwm_reg, 0)
                return 0

            def out(self, port, value):
                if port == 0x2E:
                    self.cfg_reg = value
                elif port == 0x2F:
                    if self.cfg_reg == 0x07:
                        self.ldn = value
                elif port == 0x295:
                    if value == 0x4E:
                        self.hwm_addr_reg = 0x4E
                    else:
                        self.hwm_addr_reg = 0
                        self.hwm_reg = value
                elif port == 0x296:
                    if self.hwm_addr_reg == 0x4E:
                        self.hwm_bank = value
                    else:
                        addr = (self.hwm_bank << 8) | self.hwm_reg
                        self.regs[addr] = value
                        if addr in self.CMD_TO_OUT:
                            self.regs[self.CMD_TO_OUT[addr]] = value
        return FakeIO()

    def test_nuvoton_detect_read_write_restore(self):
        from devices import fan_hw
        fake = self._fake_io()
        with tempfile.TemporaryDirectory() as tmp:
            defaults = Path(tmp) / "defaults.json"
            ctl = fan_hw.NuvotonFanControl(io=fake, defaults_file=defaults)
            self.assertTrue(ctl.available())
            self.assertEqual(ctl.base, 0x290)
            self.assertEqual(ctl.chip_name, "NCT6799D")
            self.assertEqual(ctl.read_cpu_temp(), 40.5)
            self.assertEqual(ctl.read_mode(1), 0x42)
            self.assertEqual(ctl.read_pwm(1), round(0x56 / 2.55, 1))
            rpm_before = ctl.read_rpm(1)
            self.assertIsNotNone(rpm_before)
            res = ctl.set_manual_duty(1, 75)
            self.assertTrue(res["ack"])
            self.assertEqual(fake.regs[0x202], 0x00)
            self.assertEqual(fake.regs[0x209], 0xBF)
            self.assertEqual(res["pwm_byte"], 0xBF)
            # 原始 BIOS 模式已持久化，供异常重启后恢复
            saved = json.loads(defaults.read_text(encoding="utf-8"))
            self.assertEqual(saved["0290:1"], {"mode": 0x42, "cmd": 0x56})
            self.assertTrue(ctl.restore(1))
            self.assertEqual(fake.regs[0x202], 0x42)
            self.assertEqual(fake.regs[0x209], 0x56)
            self.assertFalse(defaults.exists())

    def test_cpu_temp_prefers_alternate_register(self):
        from devices import fan_hw
        fake = self._fake_io()
        # 主 CPUTIN 悬空漂移：0x075=0xFB(-5)、0x076=0x80；替代寄存器 0x491=0x26(38)
        fake.regs[0x075] = 0xFB
        fake.regs[0x076] = 0x80
        fake.regs[0x491] = 0x26
        with tempfile.TemporaryDirectory() as tmp:
            ctl = fan_hw.NuvotonFanControl(io=fake, defaults_file=Path(tmp) / "d.json")
            self.assertEqual(ctl.read_cpu_temp(), 38.0)
            # 替代寄存器无效且主寄存器为悬空低位读数（2°C）时返回 None，不产生负温/假温度
            fake.regs[0x491] = 0x00
            fake.regs[0x075] = 0x02
            fake.regs[0x076] = 0x00
            ctl._temp_cache.update({"at": 0.0, "value": None})
            self.assertIsNone(ctl.read_cpu_temp())

    def test_adapter_real_hardware_path(self):
        from devices import fan_hw
        from devices.adapters.fan_controller import FanControllerAdapter
        fake = self._fake_io()
        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.pop("MXDEX_DISABLE_FAN_HW", None)
            old_ctl, old_tried = fan_hw._NUVOTON, fan_hw._NUVOTON_TRIED
            defaults = Path(tmp) / "defaults.json"
            ctl = fan_hw.NuvotonFanControl(io=fake, defaults_file=defaults)
            fan_hw._NUVOTON = ctl
            fan_hw._NUVOTON_TRIED = True
            try:
                desc = DeviceDescriptor(
                    "fan.case", "Case Fan", C.Category.FAN, "ASRock", "fan_pwm",
                    options={"control_id": "/lpc/nct6799d/control/1", "channel": "control/1",
                             "bridge_dir": tmp, "fancontrol_config": "none",
                             "hardware_control": True})
                adapter = FanControllerAdapter(desc)
                adapter.connect()
                self.assertEqual(adapter.mode, "real")
                self.assertTrue(adapter.hardware_controlled)
                target = validate_fan(strategy="manual", duty=60)
                actual = adapter.apply_fan(target, {"cpu_temp": 40.0})
                self.assertEqual(actual["computed_duty"], 60)
                self.assertTrue(actual["hardware_ack"])
                self.assertEqual(fake.regs[0x202], 0x00)
                self.assertEqual(fake.regs[0x209], int(round(60 * 255 / 100)))
                rb = adapter.readback(C.Category.FAN, target)
                self.assertTrue(rb["bridge_ack"])
                self.assertTrue(rb["hardware_ack"])
                probe = adapter.probe()
                self.assertEqual(probe["mode"], "real")
                self.assertIn("hardware", probe["source"])
                self.assertIsNotNone(probe["fan_rpm"])
                adapter.disconnect()
                self.assertEqual(fake.regs[0x202], 0x42)
                self.assertEqual(fake.regs[0x209], 0x56)
            finally:
                fan_hw._NUVOTON, fan_hw._NUVOTON_TRIED = old_ctl, old_tried
                if old_env is not None:
                    os.environ["MXDEX_DISABLE_FAN_HW"] = old_env

    def test_transient_alive_failure_recovers_on_probe(self):
        """启动瞬间 alive() 误判失败后，probe() 重试可自动恢复 real 硬件直控。"""
        from devices import fan_hw
        from devices.adapters.fan_controller import FanControllerAdapter
        fake = self._fake_io()
        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.pop("MXDEX_DISABLE_FAN_HW", None)
            old_ctl, old_tried = fan_hw._NUVOTON, fan_hw._NUVOTON_TRIED
            defaults = Path(tmp) / "defaults.json"
            ctl = fan_hw.NuvotonFanControl(io=fake, defaults_file=defaults)
            orig_alive = ctl.alive
            calls = {"n": 0}

            def flaky_alive():
                calls["n"] += 1
                return False if calls["n"] == 1 else orig_alive()

            ctl.alive = flaky_alive
            fan_hw._NUVOTON = ctl
            fan_hw._NUVOTON_TRIED = True
            try:
                desc = DeviceDescriptor(
                    "fan.fc.nct6799d_c1", "机箱风扇", C.Category.FAN, "ASRock", "fan_pwm",
                    options={"control_id": "/lpc/nct6799d/control/1", "channel": "control/1",
                             "bridge_dir": tmp, "fancontrol_config": "none",
                             "hardware_control": True})
                adapter = FanControllerAdapter(desc)
                adapter.connect()
                self.assertEqual(adapter.mode, "bridge")
                self.assertFalse(adapter.hardware_controlled)
                probe = adapter.probe()
                self.assertEqual(probe["mode"], "real")
                self.assertTrue(adapter.hardware_controlled)
                self.assertEqual(probe["source"], "NCT6799D hardware")
                self.assertTrue(adapter.mode == "real")
                adapter.disconnect()
            finally:
                fan_hw._NUVOTON, fan_hw._NUVOTON_TRIED = old_ctl, old_tried
                if old_env is not None:
                    os.environ["MXDEX_DISABLE_FAN_HW"] = old_env


class TestNotificationsSetting(unittest.TestCase):
    def setUp(self):
        from devices import preferences
        self.pref = preferences
        self.orig_file = preferences.PREFERENCES_FILE
        self.tmpdir = tempfile.TemporaryDirectory()
        preferences.PREFERENCES_FILE = Path(self.tmpdir.name) / "preferences.json"

    def tearDown(self):
        self.pref.PREFERENCES_FILE = self.orig_file
        self.tmpdir.cleanup()

    def test_default_off_and_persist(self):
        self.assertFalse(self.pref.notifications_enabled())
        self.assertTrue(self.pref.set_notifications(True))
        self.assertTrue(self.pref.notifications_enabled())
        self.assertFalse(self.pref.set_notifications(False))
        self.assertFalse(self.pref.notifications_enabled())

    def test_tray_tip_respects_switch(self):
        if sys.platform != "win32":
            self.skipTest("仅 Windows")
        from devices.ui import tray

        calls = []

        class FakeShell:
            def Shell_NotifyIconW(self, msg, ptr):
                calls.append(msg)
                return 1

        t = tray.TrayIcon(title="t")
        t._added = True
        t.hwnd = 1
        orig_shell = tray._shell32
        tray._shell32 = FakeShell()
        try:
            t.tip("通知测试")
            self.assertEqual(calls, [])
            self.pref.set_notifications(True)
            t.tip("通知测试")
            self.assertEqual(calls, [tray.NIM_MODIFY])
            self.pref.set_notifications(False)
            t.tip("通知测试")
            self.assertEqual(calls, [tray.NIM_MODIFY])
        finally:
            tray._shell32 = orig_shell

    def test_web_bridge_notifications_action(self):
        from devices.ui.web_bridge import WebBridgeServer
        server = WebBridgeServer(None, None)
        try:
            res = server.dispatch({"action": "notifications", "enable": True})
            self.assertTrue(res["enabled"])
            self.assertTrue(self.pref.notifications_enabled())
            res = server.dispatch({"action": "notifications", "enable": False})
            self.assertFalse(res["enabled"])
            self.assertFalse(self.pref.notifications_enabled())
        finally:
            server.httpd.server_close()


class TestRestart(unittest.TestCase):
    def test_relaunch_command(self):
        from devices.ui.web_panel import build_relaunch_command
        cmd = build_relaunch_command(4321, False)
        self.assertEqual(cmd[2:], ["relaunch", "--pid", "4321"])
        self.assertTrue(cmd[0].lower().endswith(("pythonw.exe", "python.exe")))
        cmd_bg = build_relaunch_command(99, True, "config/custom.json")
        self.assertIn("--background", cmd_bg)
        self.assertEqual(cmd_bg[-2:], ["--config", "config/custom.json"])

    def test_cli_relaunch_parser(self):
        from devices.ui.cli import build_parser
        args = build_parser().parse_args(
            ["relaunch", "--pid", "123", "--background", "--config", "x.json"])
        self.assertEqual(args.cmd, "relaunch")
        self.assertEqual(args.pid, 123)
        self.assertTrue(args.background)
        self.assertEqual(args.relaunch_config, "x.json")

    def test_wait_for_pid_exit_dead_process(self):
        from devices.instance import wait_for_pid_exit
        self.assertTrue(wait_for_pid_exit(999999, timeout=0.2))
        self.assertTrue(wait_for_pid_exit(0, timeout=0.1))

    def test_request_restart_spawns_then_exits(self):
        from devices.ui import web_panel
        app = web_panel.WebPanelApp.__new__(web_panel.WebPanelApp)
        app._restarting = False
        app._exit = False
        app.background = False

        class Mgr:
            config_path = "config/devices.json"

        class Tray:
            def tip(self, *a, **k):
                pass

        app.mgr = Mgr()
        app.tray = Tray()
        app._log_error = lambda *a, **k: None
        calls = []
        orig = web_panel.spawn_restart
        web_panel.spawn_restart = lambda pid, bg, cfg: calls.append((pid, bg, cfg))
        try:
            app.request_restart()
        finally:
            web_panel.spawn_restart = orig
        self.assertEqual(len(calls), 1)
        self.assertTrue(app._exit)

    def test_request_restart_spawn_failure_keeps_running(self):
        from devices.ui import web_panel
        app = web_panel.WebPanelApp.__new__(web_panel.WebPanelApp)
        app._restarting = False
        app._exit = False
        app.background = False

        class Mgr:
            config_path = "config/devices.json"

        class Tray:
            def tip(self, *a, **k):
                pass

        app.mgr = Mgr()
        app.tray = Tray()
        app._log_error = lambda *a, **k: None

        def boom(*a, **k):
            raise OSError("spawn failed")

        orig = web_panel.spawn_restart
        web_panel.spawn_restart = boom
        try:
            app.request_restart()
        finally:
            web_panel.spawn_restart = orig
        self.assertFalse(app._exit)
        self.assertFalse(app._restarting)


class TestNavOrder(unittest.TestCase):
    def setUp(self):
        from devices import preferences
        self.pref = preferences
        self.orig_file = preferences.PREFERENCES_FILE
        self.tmpdir = tempfile.TemporaryDirectory()
        preferences.PREFERENCES_FILE = Path(self.tmpdir.name) / "preferences.json"

    def tearDown(self):
        self.pref.PREFERENCES_FILE = self.orig_file
        self.tmpdir.cleanup()

    def test_nav_order_persist_and_normalize(self):
        self.assertEqual(self.pref.nav_order(), [])
        saved = self.pref.set_nav_order(
            ["system", "overview", "system", "bad key!", "../x", 123, "rgb"])
        self.assertEqual(saved, ["system", "overview", "rgb"])
        self.assertEqual(self.pref.nav_order(), ["system", "overview", "rgb"])

    def test_web_bridge_nav_order_action(self):
        from devices.ui.web_bridge import WebBridgeServer
        server = WebBridgeServer(None, None)
        try:
            res = server.dispatch({"action": "nav_order",
                                   "order": ["fan", "overview", "fan", "../x"]})
            self.assertEqual(res["order"], ["fan", "overview"])
            self.assertEqual(self.pref.nav_order(), ["fan", "overview"])
            self.assertIn("已保存", res["message"])
        finally:
            server.httpd.server_close()

    def test_panel_html_has_nav_sort_controls(self):
        html = (ROOT / "devices" / "ui" / "webui" / "index.html").read_text(encoding="utf-8")
        for needle in ('id="nav-sort-btn"', "function toggleNavSort",
                       "function saveNavOrder", "function cancelNavSort",
                       "function applyNavOrder", "api('nav_order'", "draggable"):
            self.assertIn(needle, html)


if __name__ == "__main__":
    unittest.main()
