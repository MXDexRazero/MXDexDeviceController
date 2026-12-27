"""设备管理功能测试：可控制开关、改名/重置、在线详情与独立支持列表。"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices import constants as C, hardware, support
from devices.core import DeviceManager


class TestDeviceManagement(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        self.cfg = self.tmpdir / "mgmt_devices.json"
        self.state_files = [
            ROOT / "runtime" / "state_mgmt_devices.json",
            ROOT / "runtime" / "state_detail_devices.json",
        ]
        for path in self.state_files:
            try:
                path.unlink()
            except OSError:
                pass
        self.cfg.write_text(json.dumps({"devices": [
            {"id": "rgb.v1", "name": "虚拟灯1", "category": "rgb", "vendor": "V", "adapter": "virtual"},
            {"id": "rgb.v2", "name": "虚拟灯2", "category": "rgb", "vendor": "V", "adapter": "virtual"},
            {"id": "fan.v1", "name": "虚拟风扇", "category": "fan", "vendor": "V", "adapter": "virtual"},
            {"id": "lcd.v1", "name": "虚拟屏", "category": "lcd", "vendor": "V", "adapter": "virtual"},
        ]}, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()
        for path in self.state_files:
            try:
                path.unlink()
            except OSError:
                pass

    def test_control_switch_persists_and_blocks_commands(self):
        mgr = DeviceManager(self.cfg)
        self.assertTrue(mgr.is_controllable("rgb.v1"))
        mgr.set_controllable("rgb.v1", False)
        self.assertFalse(mgr.is_controllable("rgb.v1"))
        self.assertTrue((self.tmpdir / "mgmt_devices_overrides.json").exists())

        with self.assertRaises(RuntimeError):
            mgr.set_rgb("rgb.v1", mode="static", color="#112233")
        changed = mgr.sync_rgb_all(mode="rainbow")
        self.assertEqual(changed, ["rgb.v2"])
        self.assertEqual(mgr.get("rgb.v1").target["color"], "#FFFFFF")
        changed_preset = mgr.apply_preset("quiet")
        self.assertEqual(len(changed_preset), 3)
        self.assertNotIn("rgb.v1", changed_preset)

        mgr.set_controllable("rgb.v1", True)
        mgr.set_rgb("rgb.v1", mode="static", color="#112233")
        self.assertEqual(mgr.get("rgb.v1").target["color"], "#112233")

        # 重启后状态保持
        mgr.set_controllable("rgb.v2", False)
        reloaded = DeviceManager(self.cfg)
        self.assertFalse(reloaded.is_controllable("rgb.v2"))
        self.assertTrue(reloaded.is_controllable("rgb.v1"))

    def test_rename_and_reset_persist(self):
        mgr = DeviceManager(self.cfg)
        self.assertEqual(mgr.default_name("rgb.v1"), "虚拟灯1")
        st = mgr.rename_device("rgb.v1", "  主灯光  ")
        self.assertEqual(st.descriptor.name, "主灯光")
        self.assertEqual(mgr.custom_name("rgb.v1"), "主灯光")
        with self.assertRaises(ValueError):
            mgr.rename_device("rgb.v1", "   ")
        with self.assertRaises(ValueError):
            mgr.rename_device("rgb.v1", "X" * (C.DEVICE_NAME_MAX_LEN + 1))

        reloaded = DeviceManager(self.cfg)
        self.assertEqual(reloaded.get("rgb.v1").descriptor.name, "主灯光")
        self.assertEqual(reloaded.default_name("rgb.v1"), "虚拟灯1")

        reloaded.reset_device_name("rgb.v1")
        self.assertEqual(reloaded.get("rgb.v1").descriptor.name, "虚拟灯1")
        self.assertEqual(reloaded.custom_name("rgb.v1"), "")
        again = DeviceManager(self.cfg)
        self.assertEqual(again.get("rgb.v1").descriptor.name, "虚拟灯1")

        # 改名回默认名时自动清除自定义覆盖
        mgr2 = DeviceManager(self.cfg)
        mgr2.rename_device("rgb.v1", "主灯光")
        mgr2.rename_device("rgb.v1", "虚拟灯1")
        self.assertEqual(mgr2.custom_name("rgb.v1"), "")
        saved = json.loads((self.tmpdir / "mgmt_devices_overrides.json").read_text(encoding="utf-8"))
        self.assertNotIn("rgb.v1", saved["devices"])

    def test_online_detail_rgb_fan_lcd(self):
        cfg = self.tmpdir / "detail_devices.json"
        cfg.write_text(json.dumps({"devices": [
            {"id": "rgb.asrock", "name": "ARGB头", "category": "rgb", "vendor": "ASRock",
             "adapter": "asrock_polychrome",
             "options": {"header": "ADDR_LED1", "led_count": 12, "bridge_dir": str(self.tmpdir)}},
            {"id": "fan.cpu", "name": "CPU风扇", "category": "fan", "vendor": "V",
             "adapter": "fan_pwm",
             "options": {"control_id": "/lpc/nct6799d/control/0", "channel": "control/0",
                         "bridge_dir": str(self.tmpdir), "fancontrol_config": "none",
                         "calibration": [[0, 1000], [100, 3000]]}},
            {"id": "lcd.dv", "name": "DV屏", "category": "lcd", "vendor": "T",
             "adapter": "thermalright_lcd", "options": {"resolution": "dv_854x480"}},
            {"id": "lcd.gone", "name": "离屏", "category": "lcd", "vendor": "T",
             "adapter": "thermalright_lcd",
             "options": {"resolution": "warframe_320", "detect": "VID_87AD&PID_70DB"}},
        ]}, ensure_ascii=False), encoding="utf-8")
        orig_present = hardware.present_device_ids
        hardware.present_device_ids = lambda: []
        try:
            mgr = DeviceManager(cfg, auto_resync=False)
            mgr.refresh()

            rgb = mgr.get("rgb.asrock")
            self.assertEqual(mgr.device_detail(rgb), {"led_count": 12})
            self.assertEqual(mgr.online_summary(rgb), "在线 · 12 颗灯珠")

            mgr.set_fan("fan.cpu", strategy="manual", duty=50)
            mgr.refresh()
            fan = mgr.get("fan.cpu")
            self.assertEqual(fan.actual["rpm"], 2000)
            self.assertEqual(mgr.device_detail(fan), {"fan_rpm": 2000})
            self.assertIn("2000 RPM", mgr.online_summary(fan))

            lcd = mgr.get("lcd.dv")
            self.assertTrue(lcd.online)
            self.assertEqual(mgr.device_detail(lcd), {"resolution": "854x480"})
            self.assertEqual(mgr.online_summary(lcd), "在线 · 854x480")

            gone = mgr.get("lcd.gone")
            self.assertFalse(gone.online)
            self.assertEqual(mgr.online_summary(gone), "离线")
        finally:
            hardware.present_device_ids = orig_present

    def test_delete_offline_device_and_block_online(self):
        cfg = self.tmpdir / "mgmt_delete_devices.json"
        cfg.write_text(json.dumps({"devices": [
            {"id": "rgb.online", "name": "在线灯", "category": "rgb", "vendor": "V", "adapter": "virtual"},
            {"id": "lcd.offline", "name": "离线屏", "category": "lcd", "vendor": "T",
             "adapter": "thermalright_lcd",
             "options": {"resolution": "dv_320x240", "detect": "VID_NONEXISTENT_XYZ"}},
        ]}, ensure_ascii=False), encoding="utf-8")
        state_file = ROOT / "runtime" / "state_mgmt_delete_devices.json"
        orig_present = hardware.present_device_ids
        hardware.present_device_ids = lambda: []
        try:
            mgr = DeviceManager(cfg, auto_resync=False)
            mgr.refresh()
            self.assertTrue(mgr.get("rgb.online").online)
            self.assertFalse(mgr.get("lcd.offline").online)
            with self.assertRaises(RuntimeError):
                mgr.delete_device("rgb.online")
            self.assertIn("rgb.online", mgr.statuses)

            st = mgr.delete_device("lcd.offline")
            self.assertEqual(st.descriptor.id, "lcd.offline")
            with self.assertRaises(KeyError):
                mgr.get("lcd.offline")
            saved = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual([d["id"] for d in saved["devices"]], ["rgb.online"])
            reloaded = DeviceManager(cfg, auto_resync=False)
            self.assertNotIn("lcd.offline", reloaded.statuses)
            self.assertIn("rgb.online", reloaded.statuses)
        finally:
            hardware.present_device_ids = orig_present
            try:
                state_file.unlink()
            except OSError:
                pass

    def test_deleted_devices_marker_persists(self):
        cfg = self.tmpdir / "mgmt_marker_devices.json"
        cfg.write_text(json.dumps({"devices": [
            {"id": "rgb.v1", "name": "灯1", "category": "rgb", "vendor": "V", "adapter": "virtual"},
            {"id": "lcd.gone", "name": "自动发现屏", "category": "lcd", "vendor": "T",
             "adapter": "thermalright_lcd", "options": {"resolution": "dv_320x240"}},
        ]}, ensure_ascii=False), encoding="utf-8")
        overrides = cfg.with_name("mgmt_marker_devices_overrides.json")
        overrides.write_text(json.dumps({
            "schema_version": 1, "deleted_devices": ["lcd.gone"], "devices": {},
        }, ensure_ascii=False), encoding="utf-8")
        mgr = DeviceManager(cfg, auto_resync=False)
        self.assertNotIn("lcd.gone", mgr.statuses)
        self.assertIn("rgb.v1", mgr.statuses)
        self.assertIn("lcd.gone", mgr.deleted_devices())
        mgr.set_controllable("rgb.v1", False)
        doc = json.loads(overrides.read_text(encoding="utf-8"))
        self.assertIn("lcd.gone", doc.get("deleted_devices", []))
        self.assertFalse(doc["devices"]["rgb.v1"]["controllable"])

    def test_support_list_and_manager_resolution(self):
        items = support.load_support_list()
        ids = {item["support_id"] for item in items}
        for expected in ("colorful_gpu_neptune", "asrock_argb_header", "asrock_rgb_header",
                         "signalrgb_hid_device", "fancontrol_fan_auto",
                         "thermalright_dynamic_vision", "thermalright_frozen_warframe"):
            self.assertIn(expected, ids)
        for item in items:
            self.assertIn("name", item)
            self.assertIn("category", item)
            self.assertIn("adapter", item)

        support_file = self.tmpdir / "custom_support.json"
        support_file.write_text(json.dumps({"schema_version": 1, "devices": [{
            "support_id": "lib_virtual", "name": "库虚拟设备", "category": "rgb",
            "vendor": "T", "adapter": "virtual", "connection": "Simulation",
            "capabilities": ["rgb"], "options": {"led_count": 9},
        }]}, ensure_ascii=False), encoding="utf-8")
        cfg = self.tmpdir / "lib_devices.json"
        cfg.write_text(json.dumps({"devices": [
            {"id": "rgb.lib", "support_id": "lib_virtual", "options": {"led_count": 4}},
        ]}, ensure_ascii=False), encoding="utf-8")
        mgr = DeviceManager(cfg, support_path=support_file, auto_resync=False)
        st = mgr.get("rgb.lib")
        self.assertEqual(st.descriptor.name, "库虚拟设备")
        self.assertEqual(st.descriptor.adapter, "virtual")
        self.assertEqual(st.descriptor.options["led_count"], 4)
        self.assertEqual(len(mgr.supported_devices()), 1)
        self.assertEqual(mgr.online_summary(st), "在线 · 4 颗灯珠")

    def test_cli_devices_and_support_commands(self):
        from devices.ui.cli import _print_devices, _print_support, build_parser
        ap = build_parser()
        parsed = ap.parse_args(["devices", "rename", "rgb.v1", "新名字"])
        self.assertEqual(parsed.cmd, "devices")
        self.assertEqual(parsed.device_action, "rename")
        self.assertEqual(parsed.device_id, "rgb.v1")
        self.assertEqual(parsed.name, "新名字")
        self.assertEqual(ap.parse_args(["devices"]).device_action, "list")
        parsed_del = ap.parse_args(["devices", "delete", "lcd.offline"])
        self.assertEqual(parsed_del.device_action, "delete")
        self.assertEqual(parsed_del.device_id, "lcd.offline")
        self.assertEqual(ap.parse_args(["support", "--json"]).json, True)

        mgr = DeviceManager(self.cfg)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            _print_devices(mgr, ap.parse_args(["devices", "rename", "rgb.v1", "主灯"]))
        self.assertIn("主灯", buf.getvalue())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = _print_support(as_json=True)
        self.assertEqual(rc, 0)
        doc = json.loads(buf.getvalue())
        self.assertEqual(doc["schema_version"], 1)
        self.assertTrue(any(d["support_id"] == "colorful_gpu_neptune" for d in doc["devices"]))


class TestWebBridgeDeviceManagement(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "web_mgmt_devices.json"
        self.state_file = ROOT / "runtime" / "state_web_mgmt_devices.json"
        try:
            self.state_file.unlink()
        except OSError:
            pass
        self.cfg.write_text(json.dumps({"devices": [
            {"id": "rgb.v1", "name": "虚拟灯", "category": "rgb", "vendor": "V", "adapter": "virtual"},
            {"id": "fan.v1", "name": "虚拟风扇", "category": "fan", "vendor": "V", "adapter": "virtual"},
            {"id": "lcd.v1", "name": "虚拟屏", "category": "lcd", "vendor": "V", "adapter": "virtual"},
        ]}, ensure_ascii=False), encoding="utf-8")
        self.mgr = DeviceManager(self.cfg)

        class DummyApp:
            def __init__(self):
                self.background = False

            def hide_to_background(self):
                self.background = True

            def show_panel(self):
                self.background = False

            def request_exit(self):
                pass

        from devices.ui.web_bridge import WebBridgeServer
        self.app = DummyApp()
        self.server = WebBridgeServer(self.mgr, self.app)

    def tearDown(self):
        self.tmp.cleanup()
        try:
            self.state_file.unlink()
        except OSError:
            pass

    def test_state_contains_management_fields(self):
        data = self.server.state_payload()
        self.assertIn("support", data)
        self.assertEqual(len(data["support"]), 14)
        self.assertTrue(data["support_file"].endswith("device_support.json"))
        dev = next(d for d in data["devices"] if d["id"] == "rgb.v1")
        self.assertIn("controllable", dev)
        self.assertIn("default_name", dev)
        self.assertIn("custom_name", dev)
        self.assertIn("online_summary", dev)
        self.assertIn("led_count", dev)
        self.assertIn("fan_rpm", dev)
        self.assertIn("resolution", dev)
        self.assertTrue(dev["controllable"])
        self.assertFalse(dev["can_delete"])
        self.assertIn("deleted_devices", data)

    def test_dispatch_delete_offline_only(self):
        from devices.ui.web_bridge import WebBridgeServer

        class App:
            def hide_to_background(self): pass
            def show_panel(self): pass
            def request_exit(self): pass

        cfg = Path(self.tmp.name) / "web_mgmt_delete_devices.json"
        cfg.write_text(json.dumps({"devices": [
            {"id": "rgb.v1", "name": "虚拟灯", "category": "rgb", "vendor": "V", "adapter": "virtual"},
            {"id": "lcd.off", "name": "离线屏", "category": "lcd", "vendor": "T",
             "adapter": "thermalright_lcd",
             "options": {"resolution": "dv_320x240", "detect": "VID_NONEXISTENT_XYZ"}},
        ]}, ensure_ascii=False), encoding="utf-8")
        mgr = DeviceManager(cfg, auto_resync=False)
        server = WebBridgeServer(mgr, App())
        orig_present = hardware.present_device_ids
        hardware.present_device_ids = lambda: []
        try:
            state = server.state_payload()
            devs = {d["id"]: d for d in state["devices"]}
            self.assertFalse(devs["rgb.v1"]["can_delete"])
            self.assertTrue(devs["lcd.off"]["can_delete"])
            with self.assertRaises(RuntimeError):
                server.dispatch({"action": "device_delete", "device": "rgb.v1"})
            self.assertIn("rgb.v1", mgr.statuses)
            res = server.dispatch({"action": "device_delete", "device": "lcd.off"})
            self.assertIn("已删除", res["message"])
            self.assertNotIn("lcd.off", mgr.statuses)
            state2 = server.state_payload()
            self.assertNotIn("lcd.off", {d["id"] for d in state2["devices"]})
        finally:
            hardware.present_device_ids = orig_present
            try:
                (ROOT / "runtime" / "state_web_mgmt_delete_devices.json").unlink()
            except OSError:
                pass

    def test_dispatch_control_and_rename(self):
        res = self.server.dispatch({"action": "device_control", "device": "rgb.v1", "controllable": False})
        self.assertEqual(res["controllable"], False)
        self.assertFalse(self.mgr.is_controllable("rgb.v1"))
        with self.assertRaises(RuntimeError):
            self.server.dispatch({"action": "rgb", "device": "rgb.v1", "mode": "static"})
        self.server.dispatch({"action": "device_control", "device": "rgb.v1", "controllable": True})

        res = self.server.dispatch({"action": "device_rename", "device": "rgb.v1", "name": "客厅主灯"})
        self.assertEqual(res["name"], "客厅主灯")
        dev = next(d for d in self.server.state_payload()["devices"] if d["id"] == "rgb.v1")
        self.assertEqual(dev["name"], "客厅主灯")
        self.assertEqual(dev["custom_name"], "客厅主灯")
        self.assertEqual(dev["default_name"], "虚拟灯")

        res = self.server.dispatch({"action": "device_reset_name", "device": "rgb.v1"})
        self.assertEqual(res["name"], "虚拟灯")
        self.assertEqual(self.mgr.custom_name("rgb.v1"), "")


if __name__ == "__main__":
    unittest.main()
