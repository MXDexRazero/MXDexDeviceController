"""音乐律动音频采集设置、频段分析、节拍渲染与 Web 接口测试。"""
from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices import audio_capture, constants as C, preferences, rgb_animation


class FakeReactor:
    def __init__(self, snapshot=None):
        self._snapshot = snapshot or {
            "level": 0.0,
            "settings": dict(C.RGB_MUSIC_DEFAULTS),
        }
        self.applied = []
        self.started = False

    def snapshot(self):
        return dict(self._snapshot)

    def status(self):
        return {"state": "running", "running": True, "error": "", "level": 0.5,
                "bands": {}, "selected_band": "bass", "detected_band": "bass",
                "capture_mode": "device", "source_label": "测试输出设备"}

    def apply_settings(self, settings, start=False):
        self.applied.append((dict(settings), bool(start)))
        return dict(settings)

    def ensure_started(self):
        self.started = True

    def stop(self):
        self.started = False

    def is_running(self):
        return self.started


class TestMusicPreferences(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig = preferences.PREFERENCES_FILE
        preferences.PREFERENCES_FILE = Path(self._tmp.name) / "preferences.json"

    def tearDown(self):
        preferences.PREFERENCES_FILE = self._orig
        self._tmp.cleanup()

    def test_defaults_and_roundtrip(self):
        self.assertEqual(preferences.music_settings(), C.RGB_MUSIC_DEFAULTS)
        saved = preferences.set_music_settings(
            source_type="program", source_id="1234", band="bass",
            color_mode="rainbow", min_brightness=15, max_brightness=85)
        self.assertEqual(saved["source_type"], "program")
        self.assertEqual(saved["source_id"], "1234")
        self.assertEqual(saved["band"], "bass")
        self.assertEqual(saved["color_mode"], "rainbow")
        self.assertEqual(saved["min_brightness"], 15)
        self.assertEqual(saved["max_brightness"], 85)
        self.assertEqual(preferences.music_settings(), saved)
        raw = json.loads(preferences.PREFERENCES_FILE.read_text(encoding="utf-8"))
        self.assertEqual(raw["music"]["color_mode"], "rainbow")
        # 部分更新保留未提供字段
        updated = preferences.set_music_settings(min_brightness=20)
        self.assertEqual(updated["source_id"], "1234")
        self.assertEqual(updated["max_brightness"], 85)

    def test_invalid_values_rejected(self):
        with self.assertRaises(ValueError):
            preferences.set_music_settings(band="unknown")
        with self.assertRaises(ValueError):
            preferences.set_music_settings(color_mode="unknown")
        with self.assertRaises(ValueError):
            preferences.set_music_settings(source_type="unknown")
        with self.assertRaises(ValueError):
            preferences.set_music_settings(source_type="program", source_id="")
        with self.assertRaises(ValueError):
            preferences.set_music_settings(min_brightness=90, max_brightness=20)
        with self.assertRaises(ValueError):
            preferences.set_music_settings(max_brightness=120)

    def test_invalid_saved_music_falls_back(self):
        preferences.PREFERENCES_FILE.write_text(json.dumps({
            "music": {"source_type": "bad", "band": "bad", "color_mode": "bad",
                      "min_brightness": 200, "max_brightness": -5},
        }), encoding="utf-8")
        settings = preferences.music_settings()
        self.assertEqual(settings["source_type"], "device")
        self.assertEqual(settings["band"], "auto")
        self.assertEqual(settings["color_mode"], "single")
        self.assertTrue(0 <= settings["min_brightness"] <= settings["max_brightness"] <= 100)


class TestBandAnalyzer(unittest.TestCase):
    SR = 48000
    N = 1024

    def _tone(self, freq, amp=0.5):
        return [amp * math.sin(2.0 * math.pi * freq * i / self.SR) for i in range(self.N)]

    def test_auto_detects_bass_pulses_and_beat_rises_falls(self):
        analyzer = audio_capture.BandAnalyzer(self.SR, self.N)
        peak = 0.0
        quiet = 1.0
        for frame in range(60):
            if frame % 15 < 2:
                result = analyzer.process(self._tone(100, 0.8), "auto")
                peak = max(peak, result["level"])
            else:
                result = analyzer.process([0.0] * self.N, "auto")
                if frame % 15 >= 10:
                    quiet = min(quiet, result["level"])
        self.assertEqual(result["detected_band"], "bass")
        self.assertGreater(peak, 0.8)
        self.assertLess(quiet, 0.25)

    def test_tone_selected_band_and_gated_other_bands(self):
        analyzer = audio_capture.BandAnalyzer(self.SR, self.N)
        for _ in range(8):
            result = analyzer.process(self._tone(440, 0.5), "low_mid")
        self.assertGreater(result["bands"]["low_mid"], 0.5)
        self.assertEqual(result["bands"]["high"], 0.0)
        self.assertGreater(result["level"], 0.5)
        # 显式选择不存在能量的高频段：电平应接近 0
        analyzer2 = audio_capture.BandAnalyzer(self.SR, self.N)
        for _ in range(8):
            result2 = analyzer2.process(self._tone(440, 0.5), "high")
        self.assertEqual(result2["band_value"], 0.0)
        self.assertLess(result2["level"], 0.05)

    def test_explicit_band_selects_requested(self):
        analyzer = audio_capture.BandAnalyzer(self.SR, self.N)
        result = analyzer.process(self._tone(1000, 0.5), "mid")
        self.assertEqual(result["selected_band"], "mid")
        self.assertGreater(result["bands"]["mid"], 0.5)


class TestMusicReactor(unittest.TestCase):
    def test_feed_samples_updates_level_and_stops(self):
        reactor = audio_capture.MusicReactor()
        reactor.apply_settings({"min_brightness": 10, "max_brightness": 90,
                                "band": "bass", "color_mode": "single"}, start=False)
        sr = 48000
        samples = [0.8 * math.sin(2 * math.pi * 120 * i / sr) for i in range(1024 * 30)]
        snap = reactor.feed_samples(samples, sr)
        self.assertGreater(snap["level"], 0.5)
        self.assertEqual(snap["settings"]["min_brightness"], 10)
        self.assertEqual(snap["settings"]["max_brightness"], 90)
        reactor.stop()
        self.assertLess(reactor.snapshot()["level"], 0.05)

    def test_normalize_music_settings_clamps_and_swaps(self):
        normalized = audio_capture.normalize_music_settings({
            "source_type": "bad", "band": "nope", "color_mode": "nope",
            "min_brightness": 120, "max_brightness": 30,
        })
        self.assertEqual(normalized["source_type"], "device")
        self.assertEqual(normalized["band"], "auto")
        self.assertEqual(normalized["color_mode"], "single")
        self.assertEqual(normalized["min_brightness"], 30)
        self.assertEqual(normalized["max_brightness"], 100)


class TestMusicRender(unittest.TestCase):
    def _render(self, snapshot, mode=C.RGBMode.MUSIC, led_count=4, elapsed=0.0,
                speed=5, direction="forward", color=(255, 0, 0)):
        reactor = FakeReactor(snapshot)
        with mock.patch.object(audio_capture, "get_reactor", return_value=reactor):
            return rgb_animation.render_colors(
                mode, color, 100, led_count, elapsed, speed, direction)

    def test_single_color_between_min_and_max(self):
        settings = {"color_mode": "single", "min_brightness": 10,
                    "max_brightness": 90, "band": "auto"}
        dark = self._render({"level": 0.0, "settings": settings})
        mid = self._render({"level": 0.5, "settings": settings})
        full = self._render({"level": 1.0, "settings": settings})
        self.assertEqual(dark, [(26, 0, 0)] * 4)      # 10% * 255 = 25.5 -> 26
        self.assertEqual(mid, [(128, 0, 0)] * 4)      # 50% * 255 = 127.5 -> 128
        self.assertEqual(full, [(230, 0, 0)] * 4)     # 90% * 255 = 229.5 -> 230

    def test_rainbow_mode_has_distinct_hues_and_level_scaling(self):
        settings = {"color_mode": "rainbow", "min_brightness": 0,
                    "max_brightness": 100, "band": "auto"}
        off = self._render({"level": 0.0, "settings": settings})
        self.assertEqual(off, [(0, 0, 0)] * 4)
        colors = self._render({"level": 1.0, "settings": settings}, elapsed=0.4)
        self.assertGreater(len({tuple(c) for c in colors}), 1)
        self.assertTrue(all(max(c) > 200 for c in colors))


class TestWavePaletteManagement(unittest.TestCase):
    def test_manager_preserves_wave_colors_across_modes(self):
        from devices.core import DeviceManager
        tmp = tempfile.TemporaryDirectory()
        state = ROOT / "runtime" / "state_unittest_wave_cfg.json"
        try:
            cfg = Path(tmp.name) / "unittest_wave_cfg.json"
            cfg.write_text(json.dumps({"devices": [
                {"id": "rgb.v1", "name": "v1", "category": "rgb",
                 "vendor": "V", "adapter": "virtual"},
            ]}), encoding="utf-8")
            mgr = DeviceManager(cfg)
            mgr.set_rgb("rgb.v1", mode="wave", color="#FFFFFF",
                        wave_colors=["#FF0000", "#00FF00", "#0000FF"])
            self.assertEqual(mgr.get("rgb.v1").target["wave_colors"],
                             ["#FF0000", "#00FF00", "#0000FF"])
            mgr.set_rgb("rgb.v1", mode="static", color="#112233")
            self.assertEqual(mgr.get("rgb.v1").target["wave_colors"],
                             ["#FF0000", "#00FF00", "#0000FF"])
            mgr.set_rgb("rgb.v1", mode="wave", color="#FFFFFF",
                        wave_colors=["#0000FF", "#FF0000"])
            self.assertEqual(mgr.get("rgb.v1").target["wave_colors"],
                             ["#0000FF", "#FF0000"])
            mgr.shutdown()
        finally:
            if state.exists():
                state.unlink()
            tmp.cleanup()

    def test_asrock_native_wave_uses_first_palette_color(self):
        from devices.adapters import asrock_usb
        mode, rgb = asrock_usb.map_mode({
            "mode": "wave", "color": "#FFFFFF",
            "wave_colors": ["#112233", "#445566"],
        })
        self.assertEqual(mode, asrock_usb.MODE_WAVE)
        self.assertEqual(rgb, (0x11, 0x22, 0x33))

    def test_sync_rgb_all_auto_led_count_per_device(self):
        from devices.core import DeviceManager
        from types import SimpleNamespace
        mgr_fake = DeviceManager.__new__(DeviceManager)
        statuses = {}
        for dev_id, provider, leds in (
            ("rgb.a", "virtual", 16),
            ("rgb.b", "logitech_lightspeed", 2),
        ):
            statuses[dev_id] = SimpleNamespace(
                descriptor=SimpleNamespace(id=dev_id, adapter=provider),
                target={
                    "mode": "static", "color": "#FFFFFF", "brightness": 100,
                    "speed": 5, "direction": "forward", "led_count": leds,
                    "wave_colors": [], "led_colors": [],
                },
            )
        mgr_fake.statuses = statuses
        mgr_fake.list_devices = lambda category=None: list(statuses.values())
        mgr_fake.is_controllable = lambda device_id: True
        calls = []
        mgr_fake.set_rgb = lambda device_id, **params: calls.append((device_id, params))
        with mock.patch.object(preferences, "feature_enabled", return_value=True):
            mgr_fake.sync_rgb_all(mode="custom", brightness=80, led_count=80,
                                  led_colors=["#FF0000", "#00FF00"])
        by_id = {dev_id: params for dev_id, params in calls}
        self.assertEqual(by_id["rgb.a"]["led_count"], 16)
        self.assertEqual(by_id["rgb.b"]["led_count"], 2)
        self.assertEqual(by_id["rgb.a"]["mode"], "custom")
        self.assertEqual(by_id["rgb.b"]["mode"], "custom")
        self.assertEqual(by_id["rgb.a"]["led_colors"], ["#FF0000", "#00FF00"])

    def test_webui_all_target_auto_led_count_markup(self):
        html = (ROOT / "devices" / "ui" / "webui" / "index.html").read_text(encoding="utf-8")
        for needle in (
            'id="rgb-leds-auto"', 'value="自动" readonly disabled',
            "function updateRgbLedCountMode()", "function rgbAutoLedCount()",
            "if(prefix!=='demo' && rgbIsAllTarget()) return rgbAutoLedCount();",
            "const isAll = device==='all';",
            "if(!isAll) p.led_count=+$('rgb-leds').value;",
            "auto.value='自动';",
        ):
            self.assertIn(needle, html)

    def test_gpu_probe_reports_38_leds_in_bridge_for_v2_hardware(self):
        from devices.adapters.colorful_gpu import ColorfulV1GpuAdapter
        from devices.models import DeviceDescriptor
        desc = DeviceDescriptor(
            "rgb.gpu", "GPU", C.Category.RGB, "Colorful", "colorful_gpu_v1",
            hardware_id="PCI\\VEN_10DE&DEV_2786&SUBSYS_13007377")
        ad = ColorfulV1GpuAdapter(desc, {"protocol": "auto"})
        self.assertEqual(ad._mode, "bridge")
        self.assertEqual(ad.probe()["led_count"], C.GPU_V2_LED_COUNT)
        desc_v1 = DeviceDescriptor(
            "rgb.gpu1", "GPU1", C.Category.RGB, "Colorful", "colorful_gpu_v1",
            hardware_id="PCI\\VEN_10DE&DEV_2786&SUBSYS_15007377")
        ad1 = ColorfulV1GpuAdapter(desc_v1, {"protocol": "auto", "led_count": 5})
        self.assertEqual(ad1.probe()["led_count"], 5)

    def test_webui_wave_editor_markup(self):
        html = (ROOT / "devices" / "ui" / "webui" / "index.html").read_text(encoding="utf-8")
        for needle in (
            'id="rgb-wave-panel"', 'id="rgb-wave-list"', 'id="demo-wave-panel"',
            'id="demo-wave-list"', "function renderWaveEditor(", "function waveMoveColor(",
            "function waveAddColor(", "wave_colors",
        ):
            self.assertIn(needle, html)

    def test_music_panel_single_line_layout(self):
        html = (ROOT / "devices" / "ui" / "webui" / "index.html").read_text(encoding="utf-8")
        for needle in (
            ".music-panel .field>label{white-space:nowrap}",
            ".music-panel #music-source-hint,.music-panel #music-detected,.music-panel .music-status{white-space:nowrap",
            '<label>音乐采集源</label>',
            '<label>跟随频段</label>',
            "const bandLabels=MUSIC_BAND_LABELS;",
            "const musicRainbow = isMusic && musicForm && musicForm.color_mode==='rainbow';",
        ):
            self.assertIn(needle, html)

    def test_custom_led_mode_management_and_ui(self):
        from devices.core import DeviceManager
        from types import SimpleNamespace
        html = (ROOT / "devices" / "ui" / "webui" / "index.html").read_text(encoding="utf-8")
        for needle in (
            'id="rgb-custom-panel"', 'id="rgb-custom-list"', 'id="demo-custom-panel"',
            'id="demo-custom-list"', "function renderCustomEditor(", "function customFillRainbow(",
            "led_colors",
        ):
            self.assertIn(needle, html)
        self.assertIn("let detectedRaw = (rd.led_count != null && Number(rd.led_count) > 0)", html)
        self.assertIn("if(detectedRaw <= 1 && targetLed > 1) detectedRaw = targetLed;", html)
        self.assertIn("custom:'逐灯自定义'", html)

        # 整机同步（all）时显卡适配器不得把 custom 模式回退成 rainbow
        mgr_fake = DeviceManager.__new__(DeviceManager)
        st_gpu = SimpleNamespace(
            descriptor=SimpleNamespace(id="rgb.gpu", adapter="colorful_gpu_v1"),
            target={
                "mode": "static", "color": "#FFFFFF", "brightness": 100,
                "speed": 5, "direction": "forward", "led_count": 12,
                "wave_colors": [], "led_colors": [],
            },
        )
        mgr_fake.statuses = {"rgb.gpu": st_gpu}
        mgr_fake.list_devices = lambda category=None: [st_gpu]
        mgr_fake.is_controllable = lambda device_id: True
        calls = []
        mgr_fake.set_rgb = lambda device_id, **params: calls.append((device_id, params))
        with mock.patch.object(preferences, "feature_enabled", return_value=True):
            mgr_fake.sync_rgb_all(mode="custom", led_colors=["#FF0000", "#00FF00"])
        self.assertEqual(calls[0][1]["mode"], "custom")
        self.assertEqual(calls[0][1]["led_colors"], ["#FF0000", "#00FF00"])

        tmp = tempfile.TemporaryDirectory()
        state = ROOT / "runtime" / "state_unittest_custom_cfg.json"
        try:
            cfg = Path(tmp.name) / "unittest_custom_cfg.json"
            cfg.write_text(json.dumps({"devices": [
                {"id": "rgb.v1", "name": "v1", "category": "rgb",
                 "vendor": "V", "adapter": "virtual"},
            ]}), encoding="utf-8")
            mgr = DeviceManager(cfg)
            mgr.set_rgb("rgb.v1", mode="custom", color="#FFFFFF",
                        led_colors=["#FF0000", "#00FF00", "#0000FF"])
            target = mgr.get("rgb.v1").target
            self.assertEqual(target["mode"], "custom")
            self.assertEqual(target["led_colors"], ["#FF0000", "#00FF00", "#0000FF"])
            mgr.set_rgb("rgb.v1", mode="static", color="#112233")
            self.assertEqual(mgr.get("rgb.v1").target["led_colors"],
                             ["#FF0000", "#00FF00", "#0000FF"])
            mgr.shutdown()
        finally:
            if state.exists():
                state.unlink()
            tmp.cleanup()


class TestMusicBridge(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig = preferences.PREFERENCES_FILE
        preferences.PREFERENCES_FILE = Path(self._tmp.name) / "preferences.json"
        from devices.ui.web_bridge import WebBridgeServer
        self.server = WebBridgeServer(None, None)
        self.reactor = FakeReactor()
        self.sources = {
            "devices": [{"id": "dev-1", "name": "扬声器", "is_default": True}],
            "programs": [{"id": "4321", "pid": 4321, "name": "MusicApp",
                          "state": "active", "playing": True,
                          "device_id": "dev-1", "device_name": "扬声器"}],
        }

    def tearDown(self):
        preferences.PREFERENCES_FILE = self._orig
        self._tmp.cleanup()

    def test_payload_and_actions(self):
        with mock.patch.object(audio_capture, "get_reactor", return_value=self.reactor), \
                mock.patch.object(audio_capture, "list_audio_sources",
                                  return_value=self.sources), \
                mock.patch.object(audio_capture, "is_available", return_value=True):
            payload = self.server.music_payload(include_lists=True)
            self.assertEqual(payload["devices"], self.sources["devices"])
            self.assertEqual(payload["programs"], self.sources["programs"])
            self.assertEqual(payload["settings"], C.RGB_MUSIC_DEFAULTS)
            self.assertEqual(payload["status"]["state"], "running")
            band_values = [b["value"] for b in payload["bands"]]
            self.assertIn("auto", band_values)
            self.assertIn("bass", band_values)
            color_values = [c["value"] for c in payload["color_modes"]]
            self.assertEqual(color_values, ["single", "rainbow"])

            result = self.server.dispatch({
                "action": "music_settings", "source_type": "program",
                "source_id": "4321", "band": "high", "color_mode": "rainbow",
                "min_brightness": 10, "max_brightness": 80,
            })
            saved = preferences.music_settings()
            self.assertEqual(saved["source_type"], "program")
            self.assertEqual(saved["source_id"], "4321")
            self.assertEqual(saved["band"], "high")
            self.assertEqual(saved["color_mode"], "rainbow")
            self.assertEqual(saved["min_brightness"], 10)
            self.assertEqual(saved["max_brightness"], 80)
            self.assertEqual(self.reactor.applied[-1][0], saved)
            self.assertTrue(self.reactor.applied[-1][1])
            self.assertIn("music", result)
            self.assertIn("message", result)

            refreshed = self.server.dispatch({"action": "music_refresh"})
            self.assertIn("devices", refreshed["music"])
            self.assertIn("programs", refreshed["music"])
            live = self.server.music_live_payload()
            self.assertTrue(live["ok"])
            self.assertIn("settings", live)
            self.assertIn("status", live)
            self.assertNotIn("devices", live)

    def test_program_source_requires_valid_pid(self):
        with mock.patch.object(audio_capture, "get_reactor", return_value=self.reactor):
            with self.assertRaises(ValueError):
                self.server.dispatch({
                    "action": "music_settings", "source_type": "program",
                    "source_id": "not-a-pid",
                })


if __name__ == "__main__":
    unittest.main()
