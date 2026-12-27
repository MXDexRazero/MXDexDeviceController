"""GPU 超频调校（NVML + 提权助手 + 安全回滚 + 面板/CLI）单元测试（无需真实硬件）。"""
from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices import constants as C, gpu_oc
from devices.adapters.nvidia_gpu_oc import NvidiaGpuOcAdapter
from devices.core import DeviceManager
from devices.models import (
    DeviceDescriptor,
    compute_gpu_fan_speed,
    validate_gpu_oc,
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestGpuValidation(unittest.TestCase):
    def test_defaults(self):
        t = validate_gpu_oc()
        self.assertEqual(t["core_offset"], 0)
        self.assertEqual(t["mem_offset"], 0)
        self.assertEqual(t["voltage"], 100)
        self.assertEqual(t["power_limit"], 100)
        self.assertEqual(t["temp_limit"], C.GPU_OC_TEMP_DEFAULT)
        self.assertEqual(t["safety_seconds"], C.GPU_OC_SAFETY_DEFAULT)
        self.assertEqual(t["fan_mode"], "auto")
        self.assertEqual(t["fan_speed"], C.GPU_OC_FAN_SPEED_DEFAULT)
        self.assertFalse(t["fan_stop"])
        self.assertEqual(t["fan_curve"], C.GPU_OC_FAN_CURVE_DEFAULT)

    def test_ranges_and_types(self):
        t = validate_gpu_oc(core_offset=-500, mem_offset=3000, voltage=150, power_limit=150,
                            temp_limit=95, safety_seconds=0, fan_mode="curve",
                            fan_speed=0, fan_stop=True,
                            fan_curve=[[30, 0], [90, 100]])
        self.assertEqual(t["core_offset"], -500)
        self.assertEqual(t["mem_offset"], 3000)
        self.assertEqual(t["fan_curve"], [[30, 0], [90, 100]])
        for bad in (
            {"core_offset": 501}, {"core_offset": -501}, {"core_offset": "abc"},
            {"mem_offset": 3001}, {"mem_offset": -1001},
            {"voltage": 49}, {"voltage": 151},
            {"power_limit": 49}, {"power_limit": 151},
            {"temp_limit": 59}, {"temp_limit": 96},
            {"safety_seconds": -1}, {"safety_seconds": 121},
            {"fan_mode": "turbo"}, {"fan_speed": 101}, {"fan_speed": -1},
            {"fan_curve": [[50, 30]]},
            {"fan_curve": [[50, 30]] * 9},
            {"fan_curve": [[60, 30], [55, 40]]},
            {"fan_curve": [[60, 30], [60, 40]]},
            {"fan_curve": [[10, 30], [60, 40]]},
            {"fan_curve": [[60, 30], [70, 110]]},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_gpu_oc(**bad)

    def test_fan_speed_computation(self):
        curve = [[45, 0], [60, 40], [80, 100]]
        self.assertIsNone(compute_gpu_fan_speed(validate_gpu_oc(fan_mode="auto"), 50))
        # 手动 + 未开启停转：最低 30%
        manual = validate_gpu_oc(fan_mode="manual", fan_speed=0)
        self.assertEqual(compute_gpu_fan_speed(manual, 50), C.GPU_OC_FAN_MIN_SPIN)
        self.assertEqual(compute_gpu_fan_speed(validate_gpu_oc(fan_mode="manual", fan_speed=65), 50), 65)
        # 手动 + 开启停转：允许 0%
        self.assertEqual(compute_gpu_fan_speed(
            validate_gpu_oc(fan_mode="manual", fan_speed=0, fan_stop=True), 50), 0)
        # 自定义曲线：未开启停转时最低 30%
        c_off = validate_gpu_oc(fan_mode="curve", fan_curve=curve, fan_stop=False)
        self.assertEqual(compute_gpu_fan_speed(c_off, 40), 30)
        self.assertEqual(compute_gpu_fan_speed(c_off, 60), 40)
        self.assertEqual(compute_gpu_fan_speed(c_off, 70), 70)
        self.assertEqual(compute_gpu_fan_speed(c_off, 85), 100)
        # 自定义曲线 + 停转：低温 0%
        c_on = validate_gpu_oc(fan_mode="curve", fan_curve=curve, fan_stop=True)
        self.assertEqual(compute_gpu_fan_speed(c_on, 40), 0)
        self.assertEqual(compute_gpu_fan_speed(c_on, 50), 13)
        self.assertEqual(compute_gpu_fan_speed(c_on, 70), 70)


class TestGpuController(unittest.TestCase):
    def _controller(self):
        return gpu_oc.GpuOcController(gpu_oc.SimulatedNvmlBackend())

    def test_apply_and_revert(self):
        c = self._controller()
        target = validate_gpu_oc(core_offset=150, mem_offset=500, power_limit=110, temp_limit=88,
                                 fan_mode="curve", fan_stop=True, fan_curve=[[45, 0], [60, 40], [80, 100]])
        st = c.apply(target)
        self.assertEqual(st["core_clock"], 2490 + 150)
        self.assertEqual(st["mem_clock"], 10501 + 500)
        self.assertEqual(st["power_limit_w"], 220.0)
        self.assertEqual(st["temp_limit"], 88)
        self.assertEqual(st["fan_speed"], 0)          # 模拟温度 38°C + 停转开启 → 0%
        self.assertEqual(st["fan_policy"], "manual")
        back = c.revert()
        self.assertEqual(back["core_clock"], 2490)
        self.assertEqual(back["mem_clock"], 10501)
        self.assertEqual(back["power_limit_w"], 200.0)
        self.assertEqual(back["temp_limit"], 84)
        self.assertEqual(back["fan_speed"], 30)
        self.assertEqual(back["fan_policy"], "auto")

    def test_rejects_unsupported_voltage_and_driver_ranges(self):
        c = self._controller()
        with self.assertRaises(ValueError) as ctx:
            c.apply({**validate_gpu_oc(), "voltage": 110})
        self.assertIn("电压", str(ctx.exception))
        with self.assertRaises(ValueError):
            c.apply({**validate_gpu_oc(), "power_limit": 120})      # 模拟卡 50..115%
        with self.assertRaises(ValueError):
            c.apply({**validate_gpu_oc(), "temp_limit": 60})        # 模拟卡 65..88°C
        with self.assertRaises(ValueError):
            c.apply({**validate_gpu_oc(), "core_offset": 600})      # 模拟卡 ±500 MHz
        # 失败不应改变硬件状态
        st = c.state()
        self.assertEqual((st["core_offset"], st["mem_offset"], st["power_limit_w"]), (0, 0, 200.0))

    def test_failed_apply_rolls_back(self):
        class FailingBackend(gpu_oc.SimulatedNvmlBackend):
            def set_temp_limit_c(self, temp_c):
                if int(temp_c) == 88:
                    raise RuntimeError("驱动拒绝设置温度上限")
                super().set_temp_limit_c(temp_c)

        c = gpu_oc.GpuOcController(FailingBackend())
        with self.assertRaises(RuntimeError):
            c.apply(validate_gpu_oc(core_offset=120, mem_offset=300, power_limit=110, temp_limit=88))
        st = c.state()
        self.assertEqual(st["core_offset"], 0)
        self.assertEqual(st["mem_offset"], 0)
        self.assertEqual(st["power_limit_w"], 200.0)
        self.assertEqual(st["temp_limit"], 84)

    def test_permission_error_translated(self):
        class DeniedBackend(gpu_oc.SimulatedNvmlBackend):
            def set_clock_offsets(self, core_mhz, mem_mhz):
                raise gpu_oc.NvmlError(4, "设置时钟偏移")

        c = gpu_oc.GpuOcController(DeniedBackend())
        with self.assertRaises(PermissionError) as ctx:
            c.apply(validate_gpu_oc(core_offset=50))
        self.assertIn("管理员权限", str(ctx.exception))

    def test_only_changed_knobs_written(self):
        calls = []

        class PartialBackend(gpu_oc.SimulatedNvmlBackend):
            def read_state(self):
                st = super().read_state()
                st["power_supported"] = False
                st["temp_supported"] = False
                return st

            def set_power_limit_mw(self, mw):
                calls.append(("power", mw))
                raise gpu_oc.NvmlError(3, "设置功耗上限")

            def set_temp_limit_c(self, t):
                calls.append(("temp", t))
                raise gpu_oc.NvmlError(3, "设置温度上限")

            def set_clock_offsets(self, core_mhz, mem_mhz):
                calls.append(("clock", core_mhz, mem_mhz))
                super().set_clock_offsets(core_mhz, mem_mhz)

        c = gpu_oc.GpuOcController(PartialBackend())
        # 仅调整核心偏移：功耗/温度保持默认，不应触发驱动不支持的写入
        st = c.apply(validate_gpu_oc(core_offset=80, safety_seconds=0))
        self.assertEqual((st["core_offset"], st["power_limit_w"], st["temp_limit"]), (80, 200.0, 84))
        self.assertIn(("clock", 80, 0), calls)
        self.assertFalse(any(k in ("power", "temp") for k, *_ in calls))
        # 显式改动不支持的项应给出明确错误（而不是笼统的 NVML 错误）
        with self.assertRaises(ValueError):
            c.apply(validate_gpu_oc(power_limit=110, safety_seconds=0))
        with self.assertRaises(ValueError):
            c.apply(validate_gpu_oc(temp_limit=86, safety_seconds=0))
        # 恢复默认：仅回写与基线不同的时钟偏移
        calls.clear()
        back = c.revert()
        self.assertEqual(back["core_offset"], 0)
        self.assertEqual(calls, [("clock", 0, 0)])

    def test_fan_manual_and_auto(self):
        c = self._controller()
        st = c.apply(validate_gpu_oc(fan_mode="manual", fan_speed=55))
        self.assertEqual((st["fan_speed"], st["fan_policy"]), (55, "manual"))
        st = c.apply(validate_gpu_oc(fan_mode="auto"))
        self.assertEqual((st["fan_speed"], st["fan_policy"]), (30, "auto"))
        st = c.set_fan_speed(72)
        self.assertEqual((st["fan_speed"], st["fan_policy"]), (72, "manual"))


class TestGpuAdapterSimulated(unittest.TestCase):
    def _adapter(self, **options):
        desc = DeviceDescriptor("gpu.sim", "模拟 GPU", C.Category.GPU, "NVIDIA", "nvidia_gpu_oc")
        ad = NvidiaGpuOcAdapter(desc, options={"simulate": True, **options})
        ad.connect()
        return ad

    def test_apply_pending_confirm_and_reset(self):
        ad = self._adapter()
        logs = []
        ad.log_callback = lambda level, msg: logs.append((level, msg))
        try:
            p = ad.probe()
            self.assertTrue(p["online"])
            self.assertEqual(p["mode"], "simulated")
            self.assertTrue(p["writable"])
            self.assertFalse(p["applied"])
            target = validate_gpu_oc(core_offset=100, mem_offset=400, power_limit=105, temp_limit=86,
                                     safety_seconds=30)
            a = ad.apply_gpu(target)
            self.assertTrue(a["pending"])
            self.assertTrue(a["applied"])
            self.assertEqual(a["safety_seconds"], 30)
            self.assertGreater(a["pending_remaining"], 20)
            self.assertEqual(a["core_clock"], 2590)
            self.assertEqual(a["mem_clock"], 10901)
            self.assertEqual(a["power_limit_w"], 210.0)
            self.assertEqual(a["temp_limit"], 86)
            c = ad.confirm_gpu()
            self.assertFalse(c["pending"])
            self.assertTrue(c["applied"])
            self.assertIn(("OK", "超频设置已确认保留"), logs)
            with self.assertRaises(ValueError):
                ad.confirm_gpu()
            r = ad.revert_gpu()
            self.assertFalse(r["applied"])
            self.assertEqual(r["core_clock"], 2490)
            self.assertEqual(r["power_limit_w"], 200.0)
            self.assertEqual(r["temp_limit"], 84)
        finally:
            ad.disconnect()

    def test_safety_timeout_auto_reverts(self):
        ad = self._adapter()
        logs = []
        ad.log_callback = lambda level, msg: logs.append((level, msg))
        try:
            a = ad.apply_gpu(validate_gpu_oc(core_offset=200, mem_offset=600, power_limit=110,
                                             temp_limit=88, safety_seconds=1))
            self.assertTrue(a["pending"])
            time.sleep(1.3)
            p = ad.probe()
            self.assertFalse(p["pending"])
            self.assertFalse(p["applied"])
            self.assertEqual(p["core_offset"], 0)
            self.assertEqual(p["mem_offset"], 0)
            self.assertEqual(p["power_limit_w"], 200.0)
            self.assertEqual(p["temp_limit"], 84)
            self.assertIn("自动恢复默认", p["notice"])
            self.assertGreater(p["notice_at"], 0)
            self.assertTrue(any(lvl == "WARN" and "自动恢复默认" in msg for lvl, msg in logs))
        finally:
            ad.disconnect()

    def test_zero_safety_marks_applied_immediately(self):
        ad = self._adapter()
        try:
            a = ad.apply_gpu(validate_gpu_oc(core_offset=50, safety_seconds=0))
            self.assertFalse(a["pending"])
            self.assertTrue(a["applied"])
            self.assertEqual(a["core_clock"], 2540)
            r = ad.revert_gpu()
            self.assertEqual(r["core_clock"], 2490)
        finally:
            ad.disconnect()

    def test_reapply_replaces_previous_target(self):
        ad = self._adapter()
        try:
            ad.apply_gpu(validate_gpu_oc(core_offset=100, mem_offset=200, temp_limit=88,
                                         safety_seconds=30))
            a = ad.apply_gpu(validate_gpu_oc(core_offset=60, mem_offset=100, temp_limit=86,
                                             safety_seconds=0))
            self.assertFalse(a["pending"])
            self.assertEqual(a["core_clock"], 2550)
            self.assertEqual(a["mem_clock"], 10601)
            self.assertEqual(a["temp_limit"], 86)
            self.assertEqual(a["applied_target"]["core_offset"], 60)
        finally:
            ad.disconnect()

    def test_curve_mode_software_loop(self):
        ad = self._adapter(fan_curve_interval=0.15)
        try:
            a = ad.apply_gpu(validate_gpu_oc(safety_seconds=0, fan_mode="curve", fan_stop=True,
                                             fan_curve=[[50, 0], [80, 100]]))
            self.assertEqual((a["fan_speed"], a["fan_policy"]), (0, "manual"))
            time.sleep(0.5)
            st = ad.probe()
            self.assertEqual(st["fan_speed"], 0)     # 模拟温度 38°C 低于 50°C → 停转
            ad.revert_gpu()
        finally:
            ad.disconnect()


class TestGpuHelper(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_file, self.orig_log = gpu_oc.GPU_HELPER_FILE, gpu_oc.GPU_HELPER_LOG
        gpu_oc.GPU_HELPER_FILE = Path(self.tmp.name) / "gpu_oc_helper.json"
        gpu_oc.GPU_HELPER_LOG = Path(self.tmp.name) / "gpu_oc_helper.log"

    def tearDown(self):
        gpu_oc.GPU_HELPER_FILE, gpu_oc.GPU_HELPER_LOG = self.orig_file, self.orig_log
        self.tmp.cleanup()

    def test_helper_rpc_roundtrip(self):
        if not gpu_oc.IS_WIN:
            self.skipTest("提权助手仅 Windows")
        port = _free_port()
        token = "unit-test-token"
        thread = threading.Thread(
            target=gpu_oc.run_gpu_helper, args=(port, token),
            kwargs={"backend_factory": gpu_oc.SimulatedNvmlBackend}, daemon=True)
        thread.start()
        info = {"port": port, "token": token}
        try:
            deadline = time.time() + 5
            while time.time() < deadline and not gpu_oc.helper_ping(info, 0.3):
                time.sleep(0.05)
            self.assertTrue(gpu_oc.helper_ping(info, 0.5))
            self.assertTrue(gpu_oc.GPU_HELPER_FILE.exists())
            state = gpu_oc.read_helper_state()
            self.assertEqual(int(state["port"]), port)
            self.assertEqual(int(state["pid"]), __import__("os").getpid())
            client = gpu_oc.GpuHelperClient(info)
            probe = client.rpc("probe")["state"]
            self.assertEqual(probe["core_clock"], 2490)
            target = validate_gpu_oc(core_offset=80, mem_offset=300, power_limit=105, temp_limit=87)
            st = client.rpc("apply", target=target)["state"]
            self.assertEqual((st["core_offset"], st["mem_offset"]), (80, 300))
            self.assertEqual(st["power_limit_w"], 210.0)
            self.assertEqual(st["temp_limit"], 87)
            st = client.rpc("fan_speed", speed=64)["state"]
            self.assertEqual((st["fan_speed"], st["fan_policy"]), (64, "manual"))
            with self.assertRaises(ValueError):
                client.rpc("apply", target={**target, "power_limit": 120})
            st = client.rpc("revert")["state"]
            self.assertEqual((st["core_offset"], st["mem_offset"], st["power_limit_w"], st["temp_limit"]),
                             (0, 0, 200.0, 84))
            # 错误 token 被拒绝
            with self.assertRaises(PermissionError):
                gpu_oc.GpuHelperClient({"port": port, "token": "wrong"}).rpc("probe")
            with self.assertRaises(ValueError):
                client.rpc("no_such_op")
        finally:
            try:
                gpu_oc.GpuHelperClient(info).rpc("shutdown", timeout=2.0)
            except Exception:  # noqa: BLE001
                pass
            thread.join(timeout=4.0)
        self.assertFalse(thread.is_alive())

    def test_ensure_helper_without_launch_requires_admin(self):
        if gpu_oc.is_elevated():
            self.skipTest("当前已提权，跳过")
        with self.assertRaises(PermissionError):
            gpu_oc.ensure_gpu_helper(allow_launch=False)


class TestGpuManagerAndBridge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "test_gpu_devices.json"
        self.cfg.write_text(json.dumps({"devices": [
            {"id": "rgb.v1", "name": "虚拟灯", "category": "rgb", "vendor": "V", "adapter": "virtual"},
            {"id": "gpu.sim", "name": "模拟 GPU", "category": "gpu", "vendor": "NVIDIA",
             "adapter": "nvidia_gpu_oc", "options": {"simulate": True}},
        ]}, ensure_ascii=False), encoding="utf-8")
        self.mgr = DeviceManager(self.cfg)

        class DummyApp:
            def hide_to_background(self): pass
            def show_panel(self): pass
            def request_exit(self): pass

        from devices.ui.web_bridge import WebBridgeServer
        self.server = WebBridgeServer(self.mgr, DummyApp())

    def tearDown(self):
        try:
            self.mgr.shutdown()
            self.server.httpd.server_close()
        except Exception:  # noqa: BLE001
            pass
        self.tmp.cleanup()
        state = ROOT / "runtime" / "state_test_gpu_devices.json"
        if state.exists():
            state.unlink()

    def test_manager_apply_confirm_reset(self):
        self.assertEqual(self.mgr.summary()["by_category"], {"rgb": 1, "fan": 0, "lcd": 0, "gpu": 1})
        st = self.mgr.set_gpu("gpu.sim", core_offset=120, mem_offset=400, power_limit=110,
                              temp_limit=88, safety_seconds=20, fan_mode="manual", fan_speed=60)
        self.assertTrue(st.actual["pending"])
        self.assertEqual(st.actual["core_clock"], 2610)
        self.assertIn("待确认", self.mgr.online_summary(st))
        self.assertEqual(self.mgr.device_detail(st)["gpu_core_offset"], 120)
        st = self.mgr.confirm_gpu("gpu.sim")
        self.assertFalse(st.actual["pending"])
        self.assertTrue(st.actual["applied"])
        self.assertIn("核心 +120", self.mgr.online_summary(st))
        # 场景预设只作用于 rgb/fan/lcd，不覆盖 GPU 超频
        self.mgr.apply_preset("quiet")
        self.assertEqual(self.mgr.get("gpu.sim").target["core_offset"], 120)
        st = self.mgr.reset_gpu("gpu.sim")
        self.assertEqual(st.target["core_offset"], 0)
        self.assertFalse(st.actual["applied"])
        self.assertEqual(st.actual["core_clock"], 2490)

    def test_manager_errors_keep_online(self):
        with self.assertRaises(ValueError):
            self.mgr.set_gpu("gpu.sim", core_offset=999)
        self.assertTrue(self.mgr.get("gpu.sim").online)
        with self.assertRaises(ValueError):
            self.mgr.set_gpu("rgb.v1", core_offset=10)
        with self.assertRaises(KeyError):
            self.mgr.set_gpu("not.exist", core_offset=10)
        with self.assertRaises(ValueError):
            self.mgr.confirm_gpu("gpu.sim")
        with self.assertRaises(ValueError):
            self.mgr.confirm_gpu("rgb.v1")
        with self.assertRaises(ValueError):
            self.mgr.reset_gpu("rgb.v1")

    def test_web_bridge_gpu_actions_and_payloads(self):
        data = self.server.state_payload()
        self.assertTrue(data["gpu_control"]["has_device"])
        self.assertTrue(data["gpu_control"]["writable"])
        self.assertIn("gpu_core_offset", data["ranges"])
        self.assertEqual(data["gpu_oc"]["device"], "gpu.sim")
        stats = self.server.stats_payload()
        self.assertTrue(stats["gpu_oc"]["online"])
        res = self.server.dispatch({
            "action": "gpu_oc", "device": "gpu.sim", "core_offset": 100, "mem_offset": 500,
            "power_limit": 105, "temp_limit": 88, "safety_seconds": 15,
            "fan_mode": "manual", "fan_speed": 55,
        })
        self.assertTrue(res["pending"])
        self.assertIn("确认保留", res["message"])
        self.assertIn("15 秒", res["message"])
        self.assertEqual(res["actual"]["core_clock"], 2590)
        self.assertEqual(res["actual"]["fan_speed"], 55)
        stats = self.server.stats_payload()
        self.assertTrue(stats["gpu_oc"]["state"]["pending"])
        self.assertGreater(stats["gpu_oc"]["state"]["pending_remaining"], 0)
        res = self.server.dispatch({"action": "gpu_oc_confirm", "device": "gpu.sim"})
        self.assertIn("已确认保留", res["message"])
        self.assertFalse(res["actual"]["pending"])
        res = self.server.dispatch({"action": "gpu_oc_reset", "device": "gpu.sim"})
        self.assertIn("已恢复默认设置", res["message"])
        self.assertEqual(res["actual"]["core_clock"], 2490)
        with self.assertRaises(ValueError):
            self.server.dispatch({"action": "gpu_oc", "device": "gpu.sim", "core_offset": 900})
        with self.assertRaises(ValueError):
            self.server.dispatch({"action": "gpu_oc_confirm"})


class TestGpuConfigAndUi(unittest.TestCase):
    def test_default_config_and_support(self):
        devices = json.loads((ROOT / "config" / "devices.json").read_text(encoding="utf-8"))["devices"]
        gpu_items = [d for d in devices if d.get("category") == "gpu"]
        self.assertEqual(len(gpu_items), 1)
        item = gpu_items[0]
        self.assertEqual(item["id"], "gpu.oc_nvidia")
        self.assertEqual(item["adapter"], "nvidia_gpu_oc")
        support = json.loads((ROOT / "config" / "device_support.json").read_text(encoding="utf-8"))
        by_id = {s["support_id"]: s for s in support["devices"]}
        self.assertEqual(by_id[item["support_id"]]["category"], "gpu")
        self.assertEqual(by_id[item["support_id"]]["adapter"], "nvidia_gpu_oc")
        self.assertIn("gpu", support["status_schema"])

    def test_adapter_registered(self):
        from devices import adapters
        reg = adapters.discover()
        self.assertIn("nvidia_gpu_oc", reg)
        self.assertIn("gpu_oc", reg["nvidia_gpu_oc"].capabilities)

    def test_webui_has_gpu_page(self):
        html = (ROOT / "devices" / "ui" / "webui" / "index.html").read_text(encoding="utf-8")
        for needle in ('data-view="gpu_oc"', 'id="view-gpu_oc"', 'id="gpu-core"', 'id="gpu-mem"',
                       'id="gpu-voltage"', 'id="gpu-power"', 'id="gpu-temp"', 'id="gpu-safety"',
                       'id="gpu-confirm-btn"', 'id="gpu-fan-stop"', 'id="gpu-fan-curve-canvas"',
                       "function applyGpuOc()", "function confirmGpuOc()", "function resetGpuOc()",
                       "gpu:'gpu_overclock'"):
            self.assertIn(needle, html)

    def test_cli_parser(self):
        from devices.ui.cli import build_parser
        ap = build_parser()
        args = ap.parse_args(["gpu", "gpu.oc_nvidia", "--core", "150", "--mem", "500",
                              "--power", "110", "--temp", "88", "--safety", "20",
                              "--fan-mode", "manual", "--fan-speed", "60", "--fan-stop"])
        self.assertEqual(args.cmd, "gpu")
        self.assertEqual((args.core, args.mem, args.power, args.temp, args.safety), (150, 500, 110, 88, 20))
        self.assertEqual((args.fan_mode, args.fan_speed, args.fan_stop), ("manual", 60, True))
        self.assertTrue(ap.parse_args(["gpu", "gpu.oc_nvidia", "--confirm"]).confirm)
        self.assertTrue(ap.parse_args(["gpu", "gpu.oc_nvidia", "--reset"]).reset)
        helper = ap.parse_args(["gpu-oc-helper", "--port", "1234", "--token", "abc"])
        self.assertEqual((helper.cmd, helper.port, helper.token), ("gpu-oc-helper", 1234, "abc"))


if __name__ == "__main__":
    unittest.main()
