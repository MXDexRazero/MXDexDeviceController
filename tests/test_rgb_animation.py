"""整机共享时钟动画与键盘呼吸灯颜色槽测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices import constants as C
from devices import rgb_animation
from devices.adapters import ene_dram, sinowealth_keyboard as sino


class TestSharedRgbAnimation(unittest.TestCase):
    def test_breathing_phase_is_shared_and_reaches_off_and_full(self):
        speed = 10
        period = max(0.8, 5.0 - 0.4 * (speed - 1))
        off = rgb_animation.render_colors(
            C.RGBMode.BREATHING, (255, 0, 0), 100, 3,
            period * 0.75, speed)
        full = rgb_animation.render_colors(
            C.RGBMode.BREATHING, (255, 0, 0), 100, 3,
            period * 0.25, speed)
        self.assertEqual(off, [(0, 0, 0)] * 3)
        self.assertEqual(full, [(255, 0, 0)] * 3)

    def test_ene_frame_uses_shared_renderer_wire_order(self):
        elapsed = 0.3
        frame = ene_dram.render_animation_frame(
            C.RGBMode.BREATHING, (255, 0, 0), 100, 2, elapsed, 5, "forward")
        colors = rgb_animation.render_colors(
            C.RGBMode.BREATHING, (255, 0, 0), 100, 2, elapsed, 5, "forward")
        r, g, b = colors[0]
        self.assertEqual(frame, bytes((r, b, g)) * 2)

    def test_keyboard_breathing_fills_all_color_slots(self):
        cfg = bytearray(128)
        cfg[0x7E:0x80] = sino.MARKER
        ct = bytearray(512)
        new_cfg, new_ct, meta = sino.patch_config_for_target(
            bytes(cfg), bytes(ct),
            {"mode": "breathing", "color": "#FF0000", "brightness": 100, "speed": 5})
        self.assertEqual(meta["effect"], sino.EFFECT_BREATHING)
        start = sino.COLOR_BLOCK_BREATHING
        self.assertEqual(new_ct[start:start + sino.PALETTE_STRIDE], b"\xff\x00\x00" * 7)
        self.assertEqual(new_cfg[sino.OFF_EFFECT], sino.EFFECT_BREATHING)

    def test_wave_colors_validation(self):
        from devices.models import validate_rgb
        t = validate_rgb(mode="wave", color="#FFFFFF",
                         wave_colors=["#ff0000", "#00ff00", "#0000ff"])
        self.assertEqual(t["wave_colors"], ["#FF0000", "#00FF00", "#0000FF"])
        self.assertEqual(validate_rgb(mode="static")["wave_colors"], [])
        self.assertEqual(validate_rgb(wave_colors="#112233,#445566")["wave_colors"],
                         ["#112233", "#445566"])
        with self.assertRaises(ValueError):
            validate_rgb(mode="wave", wave_colors=["#FF0000"] * 9)
        with self.assertRaises(ValueError):
            validate_rgb(mode="wave", wave_colors=["#GGGGGG"])

    def test_wave_multicolor_order_flow_and_single_fallback(self):
        palette = ["#FF0000", "#00FF00", "#0000FF"]
        colors = rgb_animation.render_colors(
            C.RGBMode.WAVE, (255, 0, 0), 100, 12, 0.0, 5, "forward",
            wave_colors=palette)
        self.assertEqual(len(colors), 12)
        self.assertGreater(len({tuple(c) for c in colors}), 3)
        self.assertTrue(any(c[1] > 20 and c[0] < 120 for c in colors))
        self.assertTrue(any(c[2] > 20 and c[0] < 120 for c in colors))
        reordered = rgb_animation.render_colors(
            C.RGBMode.WAVE, (255, 0, 0), 100, 12, 0.0, 5, "forward",
            wave_colors=["#0000FF", "#00FF00", "#FF0000"])
        self.assertNotEqual(colors, reordered)
        flowed = rgb_animation.render_colors(
            C.RGBMode.WAVE, (255, 0, 0), 100, 12, 0.4, 5, "forward",
            wave_colors=palette)
        self.assertNotEqual(colors, flowed)
        single = rgb_animation.render_colors(
            C.RGBMode.WAVE, (255, 0, 0), 100, 4, 0.3, 5, "forward")
        single_palette = rgb_animation.render_colors(
            C.RGBMode.WAVE, (255, 0, 0), 100, 4, 0.3, 5, "forward",
            wave_colors=["#FF0000"])
        self.assertEqual(single, single_palette)

    def test_ene_wave_frame_uses_multicolor_palette(self):
        frame = ene_dram.render_animation_frame(
            C.RGBMode.WAVE, (255, 0, 0), 100, 4, 0.0, 5, "forward",
            wave_colors=["#FF0000", "#00FF00"])
        plain = ene_dram.render_animation_frame(
            C.RGBMode.WAVE, (255, 0, 0), 100, 4, 0.0, 5, "forward")
        self.assertEqual(len(frame), 12)
        self.assertNotEqual(frame, plain)

    def test_custom_led_colors_validation_rendering_and_adapters(self):
        from devices.adapters import asrock_usb, colorful_gpu, sinowealth_keyboard as sino
        from devices.models import validate_rgb
        t = validate_rgb(mode="custom", color="#FFFFFF",
                         led_colors=["#ff0000", "#00ff00", "#0000ff"])
        self.assertEqual(t["led_colors"], ["#FF0000", "#00FF00", "#0000FF"])
        self.assertEqual(validate_rgb(mode="custom")["led_colors"], [])
        with self.assertRaises(ValueError):
            validate_rgb(mode="custom", led_colors=["#FF0000"] * 81)
        with self.assertRaises(ValueError):
            validate_rgb(mode="custom", led_colors=["#ZZZZZZ"])

        colors = rgb_animation.render_colors(
            C.RGBMode.CUSTOM, (255, 255, 255), 100, 4, 0.0, 5, "forward",
            led_colors=["#FF0000", "#00FF00", "#0000FF"])
        self.assertEqual(colors, [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 0, 0)])
        reverse = rgb_animation.render_colors(
            C.RGBMode.CUSTOM, (255, 255, 255), 100, 3, 0.0, 5, "reverse",
            led_colors=["#FF0000", "#00FF00", "#0000FF"])
        self.assertEqual(reverse, [(0, 0, 255), (0, 255, 0), (255, 0, 0)])
        dim = rgb_animation.render_colors(
            C.RGBMode.CUSTOM, (255, 255, 255), 50, 2, 0.0, 5, "forward",
            led_colors=["#FF0000", "#00FF00"])
        self.assertEqual(dim, [(128, 0, 0), (0, 128, 0)])

        frame = ene_dram.render_animation_frame(
            C.RGBMode.CUSTOM, (255, 0, 0), 100, 3, 0.0, 5, "forward",
            led_colors=["#112233", "#445566", "#778899"])
        self.assertEqual(frame, bytes((0x11, 0x33, 0x22, 0x44, 0x66, 0x55, 0x77, 0x99, 0x88)))

        mode, rgb = asrock_usb.map_mode({
            "mode": "custom", "color": "#FFFFFF",
            "led_colors": ["#112233", "#445566"],
        })
        self.assertEqual(mode, asrock_usb.MODE_STATIC)
        self.assertEqual(rgb, (0x11, 0x22, 0x33))
        pkt = colorful_gpu.build_rgb_packet({
            "mode": "custom", "color": "#FFFFFF", "brightness": 100,
            "led_colors": ["#112233", "#445566"],
        })
        from devices.adapters.colorful_gpu import build_direct_packet
        self.assertEqual(pkt, build_direct_packet("#112233", 255))
        cfg = bytearray(128)
        cfg[0x7E:0x80] = sino.MARKER
        ct = bytearray(512)
        new_cfg, new_ct, meta = sino.patch_config_for_target(
            bytes(cfg), bytes(ct),
            {"mode": "custom", "color": "#FFFFFF", "brightness": 100, "speed": 5,
             "led_colors": ["#112233", "#445566"]})
        self.assertEqual(meta["effect"], sino.EFFECT_SOLID)
        self.assertEqual(new_ct[sino.COLOR_BLOCK_SOLID:sino.COLOR_BLOCK_SOLID + 3],
                         b"\x11\x22\x33")


if __name__ == "__main__":
    unittest.main()
