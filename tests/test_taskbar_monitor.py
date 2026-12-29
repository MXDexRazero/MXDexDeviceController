"""任务栏监控（仿七彩虹 iGC）单元测试：格式化、图标状态、布局裁剪、偏好与面板桥接。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices import preferences
from devices.core import DeviceManager
from devices.ui.taskbar_monitor import (
    build_item_texts,
    compute_free_ranges,
    compute_icon_state,
    format_bytes_rate,
    format_cpu_segment,
    format_disk_io_segment,
    format_disk_temp_segment,
    format_disk_usage_segment,
    format_gpu_segment,
    format_memory_segment,
    format_network_segment,
    format_taskbar_segments,
    format_taskbar_text,
    plan_taskbar_layout,
    render_icon_argb,
    right_click_passthrough_enabled,
)


SAMPLE = {
    "cpu_clock_ghz": 5.22, "cpu_temp": 43.3, "cpu_usage": 19.2,
    "gpu_clock": 2550, "gpu_temp": 29.4, "gpu_usage": 41,
    "mem_used_gb": 17.5, "mem_temp": 31.2, "mem_percent": 56,
    "net_up_bps": 12 * 1024 + 512, "net_down_bps": 2.5 * 1024 * 1024,
    "disk_read_bps": 120 * 1024 * 1024, "disk_write_bps": 45.5 * 1024 * 1024,
    "disk_temp": 41.2, "disk_usage": 42.4,
}
ALL_ORDER = list(preferences.TASKBAR_DEFAULT_ORDER)
ALL_ENABLED = {key: True for key in ALL_ORDER}


class TestTaskbarFormatting(unittest.TestCase):
    def test_matches_igc_style(self):
        self.assertEqual(format_cpu_segment(SAMPLE), "处理器: P5.22GHz 43°C 19%")
        self.assertEqual(format_gpu_segment(SAMPLE), "显卡: 2550MHz 29°C 41%")
        self.assertEqual(format_memory_segment(SAMPLE), "内存: 17.5GB 31°C 56%")
        text = format_taskbar_text(SAMPLE, {"show_cpu": True, "show_gpu": True, "show_memory": True})
        self.assertEqual(
            text,
            "处理器: P5.22GHz 43°C 19%   显卡: 2550MHz 29°C 41%   内存: 17.5GB 31°C 56%",
        )

    def test_missing_values_and_partial_options(self):
        text = format_taskbar_text({}, {"show_cpu": True, "show_gpu": False, "show_memory": True})
        self.assertIn("处理器: --GHz --°C --%", text)
        self.assertNotIn("显卡", text)
        self.assertIn("内存: --GB --°C --%", text)
        self.assertEqual(len(format_taskbar_segments({}, {"show_cpu": False, "show_gpu": False,
                                                          "show_memory": False})), 0)

    def test_cpu_clock_mhz_fallback(self):
        self.assertEqual(format_cpu_segment({"cpu_clock_mhz": 5120, "cpu_temp": 40, "cpu_usage": 5}),
                         "处理器: P5.12GHz 40°C 5%")

    def test_new_display_items(self):
        self.assertEqual(format_bytes_rate(512), "512B/s")
        self.assertEqual(format_bytes_rate(1536), "1.5KB/s")
        self.assertEqual(format_bytes_rate(2.5 * 1024 * 1024), "2.50MB/s")
        self.assertEqual(format_bytes_rate(None), "--")
        self.assertEqual(format_network_segment(SAMPLE), "实时网速: ↑12.5KB/s ↓2.50MB/s")
        self.assertEqual(format_disk_io_segment(SAMPLE), "硬盘: 读120.00MB/s 写45.50MB/s")
        self.assertEqual(format_disk_temp_segment(SAMPLE), "硬盘温度: 41°C")
        self.assertEqual(format_disk_usage_segment(SAMPLE), "硬盘占用: 42%")
        self.assertEqual(format_network_segment({}), "实时网速: ↑-- ↓--")
        self.assertEqual(format_disk_temp_segment({}), "硬盘温度: --°C")

    def test_custom_order_and_enabled_items(self):
        options = {
            "order": ["disk_temp", "network", "cpu", "gpu", "memory",
                      "disk_io", "disk_usage"],
            "items": {"cpu": True, "gpu": False, "memory": True, "network": True,
                      "disk_io": False, "disk_temp": True, "disk_usage": False},
        }
        items = build_item_texts(SAMPLE, options)
        self.assertEqual([i["key"] for i in items],
                         ["disk_temp", "network", "cpu", "memory"])
        self.assertEqual([i["label"] for i in items],
                         ["硬盘温度", "实时网速", "处理器", "内存"])
        text = format_taskbar_text(SAMPLE, options)
        self.assertLess(text.index("硬盘温度"), text.index("实时网速"))
        self.assertLess(text.index("实时网速"), text.index("处理器"))
        self.assertNotIn("显卡", text)

    def test_order_fills_missing_and_ignores_unknown(self):
        items = build_item_texts({}, {"items": {"cpu": True, "network": True},
                                      "order": ["network", "bogus", "network"]})
        self.assertEqual([i["key"] for i in items], ["network", "cpu"])


class TestTaskbarIconState(unittest.TestCase):
    def test_cpu_temperature_thresholds(self):
        for value, level in ((30, 0), (50, 0), (50.1, 1), (51, 1), (75, 1), (75.1, 2), (99, 2)):
            state = compute_icon_state({"cpu_temp": value}, {"icon_metric": "cpu_temp"})
            self.assertEqual((state["letter"], state["level"]), ("C", level), value)
        missing = compute_icon_state({}, {"icon_metric": "cpu_temp"})
        self.assertEqual((missing["letter"], missing["level"], missing["value"]), ("C", 0, None))

    def test_metric_categories_and_letters(self):
        cases = [
            ("cpu_usage", {"cpu_usage": 80}, "C"),
            ("gpu_temp", {"gpu_temp": 60}, "G"),
            ("gpu_usage", {"gpu_usage": 20}, "G"),
            ("mem_temp", {"mem_temp": 78}, "M"),
            ("mem_usage", {"mem_percent": 55}, "M"),
            ("disk_temp", {"disk_temp": 40}, "S"),
            ("disk_usage", {"disk_usage": 90}, "S"),
        ]
        for metric, stats, letter in cases:
            state = compute_icon_state(stats, {"icon_metric": metric})
            self.assertEqual(state["letter"], letter, metric)
            self.assertEqual(state["metric"], metric)
        self.assertEqual(compute_icon_state({"mem_percent": 78}, {"icon_metric": "mem_usage"})["level"], 2)
        self.assertEqual(compute_icon_state({"disk_temp": 76}, {"icon_metric": "disk_temp"})["level"], 2)
        self.assertEqual(compute_icon_state({"gpu_temp": 55}, {"icon_metric": "gpu_temp"})["level"], 1)

    def test_render_icon_pixels_and_level_colors(self):
        if sys.platform != "win32":
            self.skipTest("仅 Windows 提供 GDI 图标渲染")
        for level in (0, 1, 2):
            pix = render_icon_argb("C", level, 20)
            self.assertEqual(len(pix), 20 * 20 * 4)
            alphas = [pix[i * 4 + 3] for i in range(20 * 20)]
            self.assertGreater(max(alphas), 240)
            self.assertEqual(alphas[0], 0)  # 圆角外透明
        def avg(level):
            pix = render_icon_argb("G", level, 16)
            n = 16 * 16
            return tuple(sum(pix[i * 4 + c] for i in range(n)) / n for c in range(3))
        blue, orange, red = avg(0), avg(1), avg(2)
        # BGRA 预乘：蓝档蓝色分量高，橙档红/绿高，红档红高蓝低
        self.assertGreater(blue[0], blue[2])
        self.assertGreater(orange[2], orange[0])
        self.assertGreater(red[2], red[0])


class TestTaskbarLayout(unittest.TestCase):
    def test_compute_free_ranges(self):
        self.assertEqual(compute_free_ranges(2560, [(906, 1478), (2123, 2560)], 6),
                         [(0, 900), (1484, 2117)])
        self.assertEqual(compute_free_ranges(100, [], 6), [(0, 100)])
        self.assertEqual(compute_free_ranges(100, [(0, 100)], 6), [])
        self.assertEqual(compute_free_ranges(100, [(40, 60)], 0), [(0, 40), (60, 100)])

    def _items(self, n=3, width=140):
        text = "x" * (width // 7)
        return [{"key": f"k{i}", "label": f"L{i}", "text": text} for i in range(n)]

    def test_plan_full_fit(self):
        items = self._items(2)
        plan = plan_taskbar_layout(items, lambda t: len(t) * 7, 500, 20, 9, 9, 7)
        self.assertTrue(plan["fits"])
        self.assertEqual(plan["state"], "ok")
        self.assertEqual(len(plan["visible"]), 2)
        self.assertEqual(plan["dropped"], [])
        self.assertLessEqual(plan["width"], 500)

    def test_plan_reduces_trailing_items_keeping_order(self):
        items = self._items(4)
        # 每项宽 140（len 20*7），分隔符 21，图标区 9+20+9=38，gap 7
        text_cap = 300 - 38 - 7  # 255：第一项 140 可放，第二项 140+21 超出
        plan = plan_taskbar_layout(items, lambda t: len(t) * 7, 300, 20, 9, 9, 7)
        self.assertTrue(plan["fits"])
        self.assertEqual(plan["state"], "reduced")
        self.assertEqual([i["key"] for i in plan["visible"]], ["k0"])
        self.assertEqual([i["key"] for i in plan["dropped"]], ["k1", "k2", "k3"])
        self.assertLessEqual(plan["width"], 300)
        self.assertEqual(plan["text_width"], 140)
        self.assertLessEqual(text_cap, 255)

    def test_plan_hides_when_no_item_or_icon_fits(self):
        items = self._items(3)
        plan = plan_taskbar_layout(items, lambda t: len(t) * 7, 120, 20, 9, 9, 7)
        self.assertFalse(plan["fits"])
        self.assertEqual(plan["state"], "hidden_space")
        self.assertEqual(plan["reason"], "space")
        self.assertEqual(plan["visible"], [])
        self.assertEqual(len(plan["dropped"]), 3)
        tiny = plan_taskbar_layout(items, lambda t: len(t) * 7, 20, 20, 9, 9, 7)
        self.assertFalse(tiny["fits"])
        self.assertEqual(tiny["state"], "hidden_space")
        self.assertGreater(tiny["required_width"], 20)

    def test_plan_icon_only_when_no_items_enabled(self):
        plan = plan_taskbar_layout([], lambda t: len(t) * 7, 80, 20, 9, 9, 7)
        self.assertTrue(plan["fits"])
        self.assertEqual(plan["state"], "ok")
        self.assertEqual(plan["visible"], [])
        self.assertEqual(plan["width"], 38)


class TestTaskbarPreferences(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig = preferences.PREFERENCES_FILE
        preferences.PREFERENCES_FILE = Path(self.tmp.name) / "preferences.json"

    def tearDown(self):
        preferences.PREFERENCES_FILE = self.orig
        self.tmp.cleanup()

    def test_defaults_and_persistence(self):
        cfg = preferences.taskbar_monitor()
        self.assertFalse(cfg["enabled"])
        self.assertTrue(cfg["show_cpu"] and cfg["show_gpu"] and cfg["show_memory"])
        self.assertEqual(cfg["order"], list(preferences.TASKBAR_DEFAULT_ORDER))
        self.assertEqual(cfg["font_family"], "Microsoft YaHei UI")
        self.assertEqual(cfg["font_size"], 14)
        self.assertFalse(cfg["font_bold"] or cfg["font_italic"])
        self.assertEqual(cfg["icon_metric"], "cpu_temp")
        self.assertTrue(preferences.set_taskbar_monitor(True))
        self.assertFalse(preferences.set_taskbar_option("show_gpu", False))
        self.assertTrue(preferences.set_taskbar_option("show_memory", True))
        data = json.loads(preferences.PREFERENCES_FILE.read_text(encoding="utf-8"))
        saved = data["taskbar_monitor"]
        self.assertTrue(saved["enabled"])
        self.assertEqual(saved["items"]["cpu"], True)
        self.assertEqual(saved["items"]["gpu"], False)
        self.assertEqual(saved["items"]["memory"], True)
        self.assertEqual(saved["items"]["network"], False)
        self.assertEqual(saved["order"], list(preferences.TASKBAR_DEFAULT_ORDER))
        with self.assertRaises(ValueError):
            preferences.set_taskbar_option("unknown", True)
        # 再次保存/加载不会丢失通知与虚拟设备设置
        preferences.set_virtual_devices(False)
        self.assertTrue(preferences.taskbar_monitor()["enabled"])
        self.assertFalse(preferences.virtual_devices_enabled())

    def test_new_item_order_font_icon_settings(self):
        self.assertTrue(preferences.set_taskbar_item("network", True))
        self.assertTrue(preferences.set_taskbar_item("disk_temp", True))
        with self.assertRaises(ValueError):
            preferences.set_taskbar_item("bogus", True)
        order = preferences.set_taskbar_order(
            ["network", "disk_temp", "cpu", "bad", "network", "gpu"])
        self.assertEqual(order[:3], ["network", "disk_temp", "cpu"])
        self.assertEqual(len(order), len(preferences.TASKBAR_DEFAULT_ORDER))
        self.assertEqual(preferences.taskbar_monitor()["order"], order)
        with self.assertRaises(ValueError):
            preferences.set_taskbar_order("network,cpu")
        font = preferences.set_taskbar_font(family="Consolas", size=18, bold=True, italic=True)
        self.assertEqual(font, {"font_family": "Consolas", "font_size": 18,
                                "font_bold": True, "font_italic": True})
        with self.assertRaises(ValueError):
            preferences.set_taskbar_font(size=99)
        with self.assertRaises(ValueError):
            preferences.set_taskbar_font(size=12.5)
        with self.assertRaises(ValueError):
            preferences.set_taskbar_font(family="")
        self.assertEqual(preferences.set_taskbar_font(bold=False)["font_bold"], False)
        self.assertEqual(preferences.taskbar_monitor()["font_family"], "Consolas")
        self.assertEqual(preferences.set_taskbar_icon_metric("disk_temp"), "disk_temp")
        with self.assertRaises(ValueError):
            preferences.set_taskbar_icon_metric("nope")
        saved = json.loads(preferences.PREFERENCES_FILE.read_text(encoding="utf-8"))["taskbar_monitor"]
        self.assertEqual(saved["icon_metric"], "disk_temp")
        self.assertEqual(saved["font_size"], 18)

    def test_right_click_passthrough_default_and_persistence(self):
        cfg = preferences.taskbar_monitor()
        self.assertTrue(cfg["right_click_passthrough"])
        self.assertFalse(preferences.set_taskbar_right_click_passthrough(False))
        self.assertFalse(preferences.taskbar_monitor()["right_click_passthrough"])
        saved = json.loads(preferences.PREFERENCES_FILE.read_text(encoding="utf-8"))["taskbar_monitor"]
        self.assertFalse(saved["right_click_passthrough"])
        # 旧配置未包含该字段时默认开启透传
        preferences.PREFERENCES_FILE.write_text(json.dumps({
            "taskbar_monitor": {"enabled": True},
        }), encoding="utf-8")
        self.assertTrue(preferences.taskbar_monitor()["right_click_passthrough"])
        self.assertTrue(preferences.set_taskbar_right_click_passthrough(True))

    def test_right_click_passthrough_helper(self):
        self.assertTrue(right_click_passthrough_enabled(None))
        self.assertTrue(right_click_passthrough_enabled({}))
        self.assertTrue(right_click_passthrough_enabled({"right_click_passthrough": True}))
        self.assertFalse(right_click_passthrough_enabled({"right_click_passthrough": False}))

    def test_ignores_invalid_stored_values(self):
        preferences.PREFERENCES_FILE.write_text(json.dumps({
            "taskbar_monitor": {
                "enabled": "yes", "show_gpu": 0, "junk": 1,
                "font_size": 999, "font_bold": 1, "icon_metric": "bad",
                "order": ["gpu", "gpu", "bad"],
            },
        }), encoding="utf-8")
        cfg = preferences.taskbar_monitor()
        self.assertTrue(cfg["enabled"])
        self.assertFalse(cfg["show_gpu"])
        self.assertTrue(cfg["show_cpu"])
        self.assertEqual(cfg["font_size"], 14)
        self.assertTrue(cfg["font_bold"])
        self.assertEqual(cfg["icon_metric"], "cpu_temp")
        self.assertEqual(cfg["order"][0], "gpu")
        self.assertEqual(len(cfg["order"]), len(preferences.TASKBAR_DEFAULT_ORDER))

    def test_taskbar_merged_into_feature_switches(self):
        self.assertIn("taskbar_monitor", preferences.FEATURE_OPTIONS)
        self.assertFalse(preferences.feature_enabled("taskbar_monitor"))
        self.assertFalse(preferences.features()["taskbar_monitor"])
        self.assertTrue(preferences.set_feature("taskbar_monitor", True))
        self.assertTrue(preferences.taskbar_monitor()["enabled"])
        self.assertTrue(preferences.feature_enabled("taskbar_monitor"))
        self.assertTrue(preferences.features()["taskbar_monitor"])
        self.assertFalse(preferences.set_taskbar_monitor(False))
        self.assertFalse(preferences.feature_enabled("taskbar_monitor"))
        # 保存文件内 features 与 taskbar_monitor.enabled 保持一致
        data = json.loads(preferences.PREFERENCES_FILE.read_text(encoding="utf-8"))
        self.assertFalse(data["features"]["taskbar_monitor"])
        preferences.set_taskbar_monitor(True)
        data = json.loads(preferences.PREFERENCES_FILE.read_text(encoding="utf-8"))
        self.assertTrue(data["features"]["taskbar_monitor"])


class TestTaskbarWebBridge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_pref = preferences.PREFERENCES_FILE
        preferences.PREFERENCES_FILE = Path(self.tmp.name) / "preferences.json"
        cfg = Path(self.tmp.name) / "devices_taskbar.json"
        cfg.write_text(json.dumps({"devices": [
            {"id": "rgb.v1", "name": "虚拟灯", "category": "rgb", "vendor": "V", "adapter": "virtual"},
        ]}, ensure_ascii=False), encoding="utf-8")
        self.mgr = DeviceManager(cfg, auto_resync=False)
        sync_calls = []
        fake_layout = {"state": "ok", "reason": "", "available_width": 640,
                       "required_width": 560, "visible_items": ["cpu", "gpu", "memory"],
                       "dropped_items": [], "dropped_labels": []}

        class FakeTaskbar:
            def is_running(self):
                return True

            def layout_info(self):
                return dict(fake_layout)

        class FakeApp:
            taskbar = FakeTaskbar()

            def sync_taskbar(self):
                sync_calls.append("sync")

            def sync_taskbar_options(self):
                sync_calls.append("options")

        self.sync_calls = sync_calls
        self.app = FakeApp()
        from devices.ui.web_bridge import WebBridgeServer
        self.server = WebBridgeServer(self.mgr, self.app)

    def tearDown(self):
        preferences.PREFERENCES_FILE = self.orig_pref
        for name in ("state_devices_taskbar.json",):
            try:
                (ROOT / "runtime" / name).unlink()
            except OSError:
                pass
        self.tmp.cleanup()

    def test_state_payload_contains_taskbar(self):
        data = self.server.state_payload()
        tb = data["taskbar_monitor"]
        self.assertFalse(tb["enabled"])
        self.assertTrue(tb["running"])
        self.assertIn("处理器:", tb["preview"])
        self.assertEqual([o["key"] for o in tb["items"]], list(preferences.TASKBAR_DEFAULT_ORDER))
        items = {o["key"]: o["enabled"] for o in tb["items"]}
        self.assertTrue(items["cpu"] and items["gpu"] and items["memory"])
        self.assertFalse(items["network"] or items["disk_io"] or items["disk_temp"])
        self.assertEqual(tb["font"]["size"], 14)
        self.assertEqual(tb["font"]["family"], "Microsoft YaHei UI")
        self.assertIn("Microsoft YaHei UI", tb["font_families"])
        self.assertEqual(tb["icon"]["letter"], "C")
        self.assertTrue(tb["right_click_passthrough"])
        self.assertIn("cpu_temp", [m["key"] for m in tb["icon_metrics"]])
        self.assertEqual(tb["layout"]["state"], "disabled")
        feat = {o["key"]: o["enabled"] for o in data["features"]["options"]}
        self.assertIn("taskbar_monitor", feat)
        self.assertFalse(feat["taskbar_monitor"])
        self.assertFalse(data["features"]["enabled"]["taskbar_monitor"])

    def test_dispatch_taskbar_actions(self):
        res = self.server.dispatch({"action": "taskbar_monitor", "enable": True})
        self.assertTrue(res["enabled"])
        self.assertIn("已开启", res["message"])
        self.assertEqual(self.sync_calls[-1], "sync")
        res = self.server.dispatch({"action": "taskbar_option", "key": "show_gpu", "enable": False})
        self.assertFalse(res["enabled"])
        self.assertEqual(res["key"], "gpu")
        self.assertIn("显卡", res["message"])
        self.assertEqual(self.sync_calls[-1], "options")
        with self.assertRaises(ValueError):
            self.server.dispatch({"action": "taskbar_option", "key": "bad", "enable": True})
        data = self.server.state_payload()
        self.assertTrue(data["taskbar_monitor"]["enabled"])
        items = {o["key"]: o["enabled"] for o in data["taskbar_monitor"]["items"]}
        self.assertFalse(items["gpu"])
        self.assertNotIn("显卡:", data["taskbar_monitor"]["preview"])

        res = self.server.dispatch({"action": "taskbar_item", "key": "network", "enable": True})
        self.assertTrue(res["enabled"])
        self.assertIn("实时网速", res["message"])
        self.assertEqual(self.sync_calls[-1], "options")
        res = self.server.dispatch({"action": "taskbar_order",
                                    "order": ["network", "disk_temp", "cpu", "gpu", "memory",
                                              "disk_io", "disk_usage"]})
        self.assertEqual(res["order"][:3], ["network", "disk_temp", "cpu"])
        self.assertEqual(self.sync_calls[-1], "options")
        res = self.server.dispatch({"action": "taskbar_font", "family": "Consolas",
                                    "size": 16, "bold": True, "italic": True})
        self.assertEqual(res["font"]["font_family"], "Consolas")
        self.assertEqual(res["font"]["font_size"], 16)
        self.assertTrue(res["font"]["font_bold"] and res["font"]["font_italic"])
        res = self.server.dispatch({"action": "taskbar_icon", "metric": "disk_temp"})
        self.assertEqual(res["metric"], "disk_temp")
        self.assertEqual(res["letter"], "S")
        data = self.server.state_payload()
        tb = data["taskbar_monitor"]
        self.assertTrue(tb["preview"].startswith("实时网速:"))
        self.assertEqual(tb["order"][:2], ["network", "disk_temp"])
        self.assertEqual(tb["font"]["family"], "Consolas")
        self.assertEqual(tb["font"]["size"], 16)
        self.assertEqual(tb["icon"]["metric"], "disk_temp")
        self.assertEqual(tb["icon"]["letter"], "S")
        self.assertEqual(tb["layout"]["state"], "ok")

        res = self.server.dispatch({"action": "taskbar_right_click", "enable": False})
        self.assertFalse(res["enabled"])
        self.assertIn("右键菜单已开启", res["message"])
        self.assertEqual(self.sync_calls[-1], "options")
        self.assertFalse(self.server.state_payload()["taskbar_monitor"]["right_click_passthrough"])
        self.assertFalse(preferences.taskbar_monitor()["right_click_passthrough"])
        res = self.server.dispatch({"action": "taskbar_right_click", "enable": True})
        self.assertTrue(res["enabled"])
        self.assertIn("右键菜单已关闭", res["message"])
        self.assertTrue(self.server.state_payload()["taskbar_monitor"]["right_click_passthrough"])

        res = self.server.dispatch({"action": "taskbar_monitor", "enable": False})
        self.assertFalse(res["enabled"])
        self.assertIn("已关闭", res["message"])
        # 功能开关与任务栏监控共享同一开关键，并触发任务栏同步
        res = self.server.dispatch({"action": "feature", "key": "taskbar_monitor", "enable": True})
        self.assertTrue(res["enabled"])
        self.assertIn("任务栏监控", res["message"])
        self.assertEqual(self.sync_calls[-1], "sync")
        self.assertTrue(preferences.taskbar_monitor()["enabled"])
        state = self.server.state_payload()
        self.assertTrue(state["taskbar_monitor"]["enabled"])
        self.assertTrue(state["features"]["enabled"]["taskbar_monitor"])


if __name__ == "__main__":
    unittest.main()
