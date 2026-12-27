"""RGB 硬件接管监测与拿回控制权单元测试（无需真实硬件）。"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices import constants as C
from devices import rgb_takeover


class FakeAdapter:
    def __init__(self, name, taken=False, reason=""):
        self.name = name
        self.taken = taken
        self.reason = reason
        self.applied = []

    def takeover_state(self, target):
        return {"supported": True, "taken_over": bool(self.taken),
                "reason": self.reason if self.taken else ""}

    def apply_rgb(self, target):
        self.applied.append(dict(target))
        self.taken = False
        return dict(target)

    def readback(self, category, target):
        return dict(target)


class FakeManager:
    def __init__(self, entries):
        self.statuses = {}
        self.adapter_map = {}
        self.set_calls = []
        for device_id, name, adapter_name, target, adapter in entries:
            desc = SimpleNamespace(
                id=device_id, name=name, adapter=adapter_name,
                category=C.Category.RGB, hardware_id="TEST")
            status = SimpleNamespace(
                descriptor=desc, target=dict(target), mode="real", online=True,
                actual={}, telemetry={}, last_error="")
            self.statuses[device_id] = status
            self.adapter_map[device_id] = adapter

    def list_devices(self, category=None):
        items = list(self.statuses.values())
        if category is not None:
            items = [s for s in items if s.descriptor.category == category]
        return items

    def is_controllable(self, device_id):
        return True

    def get(self, device_id):
        return self.statuses[device_id]

    def set_rgb(self, device_id, **params):
        self.set_calls.append((device_id, dict(params)))
        st = self.statuses[device_id]
        adapter = self.adapter_map[device_id]
        st.actual = adapter.apply_rgb(params)
        st.target = dict(params)
        return st


class TestRgbTakeoverDetect(unittest.TestCase):
    def _target(self):
        return {"mode": "static", "color": "#FFFFFF", "brightness": 100,
                "speed": 5, "direction": "forward", "led_count": 12}

    def test_inactive_when_no_takeover(self):
        gpu = FakeAdapter("colorful_gpu_v1")
        mgr = FakeManager([
            ("rgb.gpu", "显卡", "colorful_gpu_v1", self._target(), gpu),
        ])
        snap = rgb_takeover.detect(mgr, processes=[])
        self.assertFalse(snap["active"])
        self.assertEqual(snap["devices"], [])
        self.assertEqual(snap["message"], "")

    def test_hardware_state_mismatch_reports_device(self):
        adapter = FakeAdapter("asrock_polychrome_usb", taken=True,
                              reason="灯区 2 模式 4（预期 1）")
        mgr = FakeManager([
            ("rgb.asrock", "华擎主板 ARGB", "asrock_polychrome_usb", self._target(), adapter),
        ])
        snap = rgb_takeover.detect(mgr, processes=[])
        self.assertTrue(snap["active"])
        self.assertEqual(snap["devices"][0]["id"], "rgb.asrock")
        self.assertIn("灯区 2 模式 4", snap["devices"][0]["reason"])
        self.assertIn("华擎主板 ARGB", snap["message"])
        self.assertTrue(snap["signature"])

    def test_known_process_marks_matching_hardware(self):
        gpu = FakeAdapter("colorful_gpu_v1")
        memory = FakeAdapter("ene_dram")
        board = FakeAdapter("asrock_polychrome_usb")
        mgr = FakeManager([
            ("rgb.gpu", "显卡", "colorful_gpu_v1", self._target(), gpu),
            ("rgb.memory", "内存灯条", "ene_dram", self._target(), memory),
            ("rgb.board", "主板灯区", "asrock_polychrome_usb", self._target(), board),
        ])
        procs = [{"pid": 4321, "name": "iGameCenter.exe"}]
        snap = rgb_takeover.detect(mgr, processes=procs)
        self.assertTrue(snap["active"])
        ids = {d["id"] for d in snap["devices"]}
        self.assertEqual(ids, {"rgb.gpu", "rgb.memory"})
        self.assertEqual(snap["processes"][0]["label"], "七彩虹 iGameCenter")
        self.assertEqual(snap["processes"][0]["pid"], 4321)
        self.assertIn("七彩虹 iGameCenter", snap["message"])
        self.assertIn("拿回灯光控制权", snap["message"])

    def test_signalrgb_matches_all_real_rgb_adapters(self):
        board = FakeAdapter("asrock_polychrome_usb")
        keyboard = FakeAdapter("sinowealth_keyboard")
        mgr = FakeManager([
            ("rgb.board", "主板", "asrock_polychrome_usb", self._target(), board),
            ("rgb.kbd", "键盘", "sinowealth_keyboard", self._target(), keyboard),
        ])
        procs = [{"pid": 99, "name": "SignalRGB.exe"}]
        snap = rgb_takeover.detect(mgr, processes=procs)
        self.assertTrue(snap["active"])
        self.assertEqual({d["id"] for d in snap["devices"]}, {"rgb.board", "rgb.kbd"})
        self.assertEqual(snap["processes"][0]["label"], "SignalRGB")

    def test_lghub_only_matches_logitech(self):
        mouse = FakeAdapter("logitech_lightspeed")
        board = FakeAdapter("asrock_polychrome_usb")
        mgr = FakeManager([
            ("rgb.mouse", "鼠标", "logitech_lightspeed", self._target(), mouse),
            ("rgb.board", "主板", "asrock_polychrome_usb", self._target(), board),
        ])
        snap = rgb_takeover.detect(mgr, processes=[{"pid": 7, "name": "lghub.exe"}])
        self.assertTrue(snap["active"])
        self.assertEqual([d["id"] for d in snap["devices"]], ["rgb.mouse"])

    def test_skips_virtual_bridge_and_offline_devices(self):
        adapter = FakeAdapter("colorful_gpu_v1", taken=True, reason="x")
        mgr = FakeManager([
            ("rgb.gpu", "显卡", "colorful_gpu_v1", self._target(), adapter),
        ])
        mgr.statuses["rgb.gpu"].mode = "bridge"
        self.assertFalse(rgb_takeover.detect(mgr, processes=[])["active"])
        mgr.statuses["rgb.gpu"].mode = "real"
        mgr.statuses["rgb.gpu"].online = False
        self.assertFalse(rgb_takeover.detect(mgr, processes=[])["active"])

    def test_bridge_mode_gpu_detects_igamecenter_service_process(self):
        gpu = FakeAdapter("colorful_gpu_v1")
        mgr = FakeManager([
            ("rgb.gpu", "显卡", "colorful_gpu_v1", self._target(), gpu),
        ])
        mgr.statuses["rgb.gpu"].mode = "bridge"
        procs = [
            {"pid": 6384, "name": "iGameCenter.Service.exe"},
            {"pid": 27548, "name": "iGameCenter.PresentMon.exe"},
        ]
        snap = rgb_takeover.detect(mgr, processes=procs)
        self.assertTrue(snap["active"])
        self.assertEqual([d["id"] for d in snap["devices"]], ["rgb.gpu"])
        labels = {p["label"] for p in snap["processes"]}
        self.assertIn("七彩虹 iGameCenter 服务", labels)
        self.assertIn("七彩虹 iGameCenter", labels)
        self.assertIn("拿回灯光控制权", snap["message"])

    def test_conflicting_processes_match_igamecenter_service_components(self):
        procs = [
            {"pid": 6384, "name": "iGameCenter.Service.exe"},
            {"pid": 27548, "name": "iGameCenter.PresentMon.exe"},
            {"pid": 1, "name": "explorer.exe"},
        ]
        matched = rgb_takeover.conflicting_processes("colorful_gpu_v1", procs)
        self.assertEqual({m["pid"] for m in matched}, {6384, 27548})
        self.assertEqual({m["label"] for m in matched},
                         {"七彩虹 iGameCenter 服务", "七彩虹 iGameCenter"})


class TestRgbTakeoverReclaim(unittest.TestCase):
    def _target(self):
        return {"mode": "static", "color": "#FF0000", "brightness": 80,
                "speed": 5, "direction": "forward", "led_count": 12}

    def test_reclaim_stops_process_and_reapplies_lighting(self):
        adapter = FakeAdapter("colorful_gpu_v1", taken=True, reason="灯效被改写")
        mgr = FakeManager([
            ("rgb.gpu", "显卡", "colorful_gpu_v1", self._target(), adapter),
        ])
        procs = [{"pid": 555, "name": "iGameCenter.exe"}]
        with mock.patch.object(rgb_takeover, "list_processes",
                               side_effect=[procs, procs, [], []]), \
                mock.patch.object(rgb_takeover, "_terminate_processes",
                                  return_value=([{"pid": 555, "name": "igamecenter.exe",
                                                  "label": "七彩虹 iGameCenter"}], [])):
            # 重新应用后硬件恢复为目标状态，第二遍 detect 判定未接管
            def fake_set_rgb(device_id, **params):
                mgr.set_calls.append((device_id, dict(params)))
                adapter.taken = False
                return mgr.statuses[device_id]
            mgr.set_rgb = fake_set_rgb
            res = rgb_takeover.reclaim(mgr)
        self.assertTrue(res["reclaimed"])
        self.assertEqual(res["reapplied"], ["rgb.gpu"])
        self.assertFalse(res["still_active"])
        self.assertEqual(mgr.set_calls[0][1]["color"], "#FF0000")
        self.assertIn("已结束占用程序", res["message"])
        self.assertIn("已重新应用", res["message"])
        self.assertIn("灯光控制权已拿回", res["message"])

    def test_reclaim_uses_latched_snapshot_even_if_fresh_detect_inactive(self):
        adapter = FakeAdapter("colorful_gpu_v1")
        adapter.reclaim_control = mock.Mock()
        mgr = FakeManager([
            ("rgb.gpu", "显卡", "colorful_gpu_v1", self._target(), adapter),
        ])
        snapshot = {"active": True, "signature": "stale-sig",
                    "devices": [{"id": "rgb.gpu", "name": "显卡",
                                 "adapter": "colorful_gpu_v1", "reason": "被改写"}],
                    "processes": [], "message": "接管"}
        with mock.patch.object(rgb_takeover, "list_processes", return_value=[]), \
                mock.patch.object(rgb_takeover, "_terminate_processes",
                                  return_value=([], [])):
            res = rgb_takeover.reclaim(mgr, snapshot=snapshot)
        self.assertTrue(res["reclaimed"])
        self.assertEqual(res["reapplied"], ["rgb.gpu"])
        adapter.reclaim_control.assert_called_once()
        self.assertEqual(mgr.set_calls[0][1]["color"], "#FF0000")
        self.assertIn("已重新应用", res["message"])
        self.assertIn("灯光控制权已拿回", res["message"])

    def test_reclaim_when_not_active(self):
        adapter = FakeAdapter("colorful_gpu_v1")
        mgr = FakeManager([
            ("rgb.gpu", "显卡", "colorful_gpu_v1", self._target(), adapter),
        ])
        with mock.patch.object(rgb_takeover, "list_processes", return_value=[]):
            res = rgb_takeover.reclaim(mgr)
        self.assertFalse(res["reclaimed"])
        self.assertFalse(res["still_active"])
        self.assertIn("当前未检测到", res["message"])

    def test_stop_conflicting_services_targets_igamecenter(self):
        with mock.patch.object(rgb_takeover, "_stop_service", return_value=True) as fn:
            stopped = rgb_takeover.stop_conflicting_services(timeout=0.1)
        self.assertEqual(stopped, ["iGameCenterService"])
        fn.assert_called_once_with("iGameCenterService", timeout=0.1)

    def test_kill_all_conflicting_processes_stops_services_first(self):
        calls = []
        procs = [{"pid": 6384, "name": "iGameCenter.Service.exe"}]

        def fake_kill(pid):
            calls.append(("kill", pid))
            return True

        def fake_list():
            return procs if not any(c[0] == "kill" for c in calls) else []

        with mock.patch.object(
                rgb_takeover, "stop_conflicting_services",
                side_effect=lambda *a, **k: calls.append(("stop_service", None)) or ["iGameCenterService"]), \
                mock.patch.object(rgb_takeover, "list_processes", side_effect=fake_list), \
                mock.patch.object(rgb_takeover, "_terminate_pid", side_effect=fake_kill):
            ok = rgb_takeover.kill_all_conflicting_processes(timeout=0.3)
        self.assertTrue(ok)
        self.assertEqual(calls[0][0], "stop_service")
        self.assertIn(("kill", 6384), calls)


class TestRgbTakeoverLatch(unittest.TestCase):
    def _app(self):
        from devices.ui.web_panel import WebPanelApp
        import threading
        app = WebPanelApp.__new__(WebPanelApp)
        app._rgb_takeover_lock = threading.Lock()
        app._rgb_takeover_state = None
        app._rgb_takeover_notified = ""
        app.mgr = SimpleNamespace(_log=mock.Mock())
        app.tray = SimpleNamespace(tip=mock.Mock())
        app.show_panel = mock.Mock()
        return app

    def test_active_state_stays_until_user_handles(self):
        from devices.ui.web_panel import WebPanelApp
        app = self._app()
        active = {"active": True, "devices": [{"id": "rgb.gpu", "name": "显卡",
                                               "reason": "被改写"}],
                  "processes": [], "signature": "sig-1", "message": "被接管"}
        inactive = {"active": False, "devices": [], "processes": [],
                    "signature": "", "message": ""}
        WebPanelApp._apply_rgb_takeover_snapshot(app, active, notify=False)
        self.assertTrue(app.rgb_takeover_snapshot()["active"])
        # 后续扫描瞬时恢复正常也不自动清除，保持显示到用户处理
        WebPanelApp._apply_rgb_takeover_snapshot(app, inactive, notify=True)
        self.assertTrue(app.rgb_takeover_snapshot()["active"])
        # 用户点击按钮处理后刷新监测才清除
        with mock.patch.object(rgb_takeover, "detect", return_value=inactive):
            WebPanelApp.refresh_rgb_takeover(app)
        self.assertFalse(app.rgb_takeover_snapshot()["active"])


class TestColorfulGpuTakeover(unittest.TestCase):
    def test_handshake_retry_avoids_transient_false_positive(self):
        from devices.adapters import colorful_gpu
        from devices.models import DeviceDescriptor

        desc = DeviceDescriptor("rgb.gpu", "GPU", C.Category.RGB,
                                "Colorful", "colorful_gpu_v1")
        adapter = colorful_gpu.ColorfulV1GpuAdapter(desc, {})
        nvapi = mock.Mock()
        nvapi.handshake.side_effect = [(False, b""), (True, b"\xaa\xef\x81")]
        adapter._nvapi = nvapi
        with mock.patch.object(colorful_gpu.time, "sleep"):
            res = adapter.takeover_state({})
        self.assertFalse(res["taken_over"])
        self.assertEqual(nvapi.handshake.call_count, 2)

    def test_reclaim_control_reinitializes_session(self):
        from devices.adapters import colorful_gpu
        from devices.models import DeviceDescriptor

        desc = DeviceDescriptor("rgb.gpu", "GPU", C.Category.RGB,
                                "Colorful", "colorful_gpu_v1")
        adapter = colorful_gpu.ColorfulV1GpuAdapter(desc, {})
        old = mock.Mock()
        adapter._nvapi = old
        new = mock.Mock()
        new.handshake.return_value = (True, b"\xaa\xef\x81")
        new.subsys = 0x13007377
        new.dev_id = 0x2786
        adapter._mode = "bridge"
        with mock.patch.object(colorful_gpu, "_NvapiI2C", return_value=new):
            adapter.reclaim_control()
        self.assertIs(adapter._nvapi, new)
        new.handshake.assert_called_once()
        self.assertEqual(adapter._protocol, "v2")
        self.assertEqual(adapter.mode, "real")
        self.assertEqual(adapter._probe_data.get("protocol"), "V2")

    def test_v2_streams_frames_continuously_and_stops(self):
        from devices.adapters import colorful_gpu
        from devices.models import DeviceDescriptor

        desc = DeviceDescriptor("rgb.gpu", "GPU", C.Category.RGB,
                                "Colorful", "colorful_gpu_v1")
        adapter = colorful_gpu.ColorfulV1GpuAdapter(desc, {})
        nv = mock.Mock()
        nv.handshake.return_value = (True, b"\xaa\xef\x81")
        nv.write_packet.side_effect = lambda pkt: pkt
        adapter._nvapi = nv
        adapter._protocol = "v2"
        adapter.apply_rgb({"mode": "breathing", "color": "#FFFFFF",
                           "brightness": 100, "speed": 5,
                           "direction": "forward", "led_count": 1})
        self.assertTrue(adapter._v2_thread is not None and adapter._v2_thread.is_alive())
        time.sleep(0.12)
        adapter.disconnect()
        self.assertGreaterEqual(nv.write_packet.call_count, 3)
        self.assertTrue(adapter._v2_thread is None)


class TestRgbTakeoverBridge(unittest.TestCase):
    def test_web_bridge_takeover_action_and_payload(self):
        from devices.ui.web_bridge import WebBridgeServer

        server = WebBridgeServer(None, None)
        fake = {"active": True, "devices": [{"id": "rgb.gpu", "name": "显卡",
                                             "reason": "被改写"}],
                "processes": [{"pid": 1, "name": "igamecenter.exe",
                               "label": "七彩虹 iGameCenter"}],
                "signature": "sig", "message": "检测到 RGB 硬件被其他程序接管",
                "checked_at": 1.0}
        with mock.patch.object(rgb_takeover, "reclaim",
                               return_value={"reclaimed": True, "message": "已拿回灯光控制权",
                                             "still_active": False}) as fn:
            res = server.dispatch({"action": "rgb_takeover"})
        fn.assert_called_once()
        self.assertEqual(res["message"], "已拿回灯光控制权")
        with mock.patch.object(rgb_takeover, "detect", return_value=fake):
            self.assertEqual(server.takeover_payload(), fake)

    def test_web_bridge_passes_latched_snapshot_to_reclaim(self):
        from devices.ui.web_bridge import WebBridgeServer

        snapshot = {"active": True, "signature": "sig-latched",
                    "devices": [{"id": "rgb.gpu", "name": "显卡",
                                 "adapter": "colorful_gpu_v1", "reason": "被改写"}],
                    "processes": [], "message": "接管"}
        refreshed = []

        class App:
            def rgb_takeover_snapshot(self):
                return dict(snapshot)

            def refresh_rgb_takeover(self, clear=True):
                refreshed.append(clear)
                return {"active": False}

        server = WebBridgeServer(None, App())
        with mock.patch.object(rgb_takeover, "reclaim",
                               return_value={"reclaimed": True, "message": "已拿回",
                                             "still_active": False}) as fn:
            res = server.dispatch({"action": "rgb_takeover"})
        self.assertEqual(fn.call_args.kwargs.get("snapshot"), snapshot)
        self.assertEqual(res["message"], "已拿回")
        self.assertEqual(refreshed, [True])


if __name__ == "__main__":
    unittest.main()
