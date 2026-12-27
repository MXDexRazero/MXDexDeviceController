"""ENE DRAM RGB 内存灯控适配器单元测试（无需真实硬件）。"""
from __future__ import annotations

import contextlib
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices import adapters, constants as C
from devices.adapters import ene_dram
from devices.models import DeviceDescriptor


class FakeSmbusBackend:
    """模拟两根 ENE 内存控制器（地址 0x71 / 0x73）的 SMBus 寄存器。"""

    def __init__(self, addresses=(0x71, 0x73), led_count=8):
        self.devices = {}
        self.writes = []
        self.closed = False
        for addr in addresses:
            regs = {}
            name = b"AUDA0-E6K5-0101\x00"
            for i, byte in enumerate(name):
                regs[ene_dram.ENE_REG_DEVICE_NAME + i] = byte
            regs[ene_dram.ENE_REG_CHIP_ID] = 0x68
            regs[ene_dram.ENE_REG_CHIP_ID + 1] = 0x02
            for i, byte in enumerate((0xC3, 0xD5, 0x08, 0x03, 0x00)):
                regs[ene_dram.ENE_REG_FW_VER + i] = byte
            for i, byte in enumerate((0x01, led_count, 0, 0, 0)):
                regs[ene_dram.ENE_REG_LED_CFG + i] = byte
            regs[ene_dram.ENE_REG_CONFIG_LED_COUNT] = led_count
            self.devices[addr] = regs

    def _regs(self, addr):
        if addr not in self.devices:
            raise ene_dram.SmbusError("SMBus 设备无应答")
        return self.devices[addr]

    def read_byte_register(self, addr, register):
        return int(self._regs(addr).get(register, 0)) & 0xFF

    def write_byte_register(self, addr, register, value):
        self._regs(addr)[register] = int(value) & 0xFF
        self.writes.append((addr, register, int(value) & 0xFF))

    def write_bytes(self, addr, register, data):
        regs = self._regs(addr)
        for i, byte in enumerate(data):
            regs[register + i] = int(byte) & 0xFF
        self.writes.append((addr, register, bytes(data)))

    def write_color_buffer(self, addr, register, data):
        self.write_bytes(addr, register, data)

    def read_bytes(self, addr, register, count):
        regs = self._regs(addr)
        return bytes(int(regs.get(register + i, 0)) & 0xFF for i in range(count))

    def set_pointer(self, addr, register):
        self._regs(addr)

    def close(self):
        self.closed = True


class TestEneDramHelpers(unittest.TestCase):
    def test_chip_id_parse(self):
        self.assertEqual(ene_dram.parse_chip_id(b"\x68\x02"), 0x6802)
        self.assertEqual(ene_dram.parse_chip_id(b"\x02\x68"), 0x6802)
        self.assertEqual(ene_dram.parse_chip_id(b"\x70\x35"), 0x3570)
        self.assertEqual(ene_dram.parse_chip_id(b"\x12\x34"), 0x1234)
        self.assertEqual(ene_dram.parse_chip_id(b"\x68"), 0)

    def test_color_buffer_rbg_order_and_brightness(self):
        # 颜色缓冲区顺序为 R,B,G（不是 RGB）
        self.assertEqual(ene_dram.build_color_buffer((0x12, 0x34, 0x56), 2),
                         bytes([0x12, 0x56, 0x34, 0x12, 0x56, 0x34]))
        self.assertEqual(ene_dram.scale_rgb((255, 255, 255), 50), (128, 128, 128))
        self.assertEqual(ene_dram.scale_rgb((255, 255, 255), 0), (0, 0, 0))

    def test_effect_specs(self):
        self.assertFalse(ene_dram.effect_spec(C.RGBMode.STATIC)["animated"])
        self.assertEqual(ene_dram.effect_spec(C.RGBMode.STATIC)["mode"], 1)
        breathing = ene_dram.effect_spec(C.RGBMode.BREATHING)
        self.assertEqual((breathing["mode"], breathing["params"]), (2, [0x8C, 0x8E]))
        rainbow = ene_dram.effect_spec(C.RGBMode.RAINBOW)
        self.assertEqual((rainbow["mode"], rainbow["b3"]), (5, 1))
        wave = ene_dram.effect_spec(C.RGBMode.WAVE)
        self.assertEqual(wave["mode"], 11)

    def test_adapter_registered_and_configured(self):
        registry = adapters.discover()
        self.assertIs(registry.get("ene_dram"), ene_dram.EneDramAdapter)
        devices_doc = json.loads((ROOT / "config" / "devices.json").read_text(encoding="utf-8"))
        support_doc = json.loads((ROOT / "config" / "device_support.json").read_text(encoding="utf-8"))
        support = {item["support_id"]: item for item in support_doc["devices"]}
        item = next(d for d in devices_doc["devices"] if d["id"] == "rgb.memory_dram")
        self.assertEqual(item["adapter"], "ene_dram")
        self.assertEqual(support[item["support_id"]]["adapter"], "ene_dram")


class TestEneDramAdapter(unittest.TestCase):
    def _make_adapter(self, tmp, backend):
        desc = DeviceDescriptor(
            "rgb.memory_dram", "光威 DDR5 内存灯光", C.Category.RGB,
            "Gloway / ENE", "ene_dram")
        ad = ene_dram.EneDramAdapter(desc, {"bridge_dir": tmp, "led_count": 16})
        return ad

    def _patch(self, backend):
        return (
            mock.patch.object(ene_dram, "create_backend", return_value=backend),
            mock.patch.object(ene_dram, "smbus_mutex", return_value=contextlib.nullcontext()),
        )

    def test_connect_discovers_two_modules(self):
        backend = FakeSmbusBackend()
        p1, p2 = self._patch(backend)
        with tempfile.TemporaryDirectory() as tmp, p1, p2:
            ad = self._make_adapter(tmp, backend)
            self.assertTrue(ad.connect())
            self.assertEqual(ad.mode, "real")
            probe = ad.probe()
            self.assertTrue(probe["online"])
            self.assertEqual(probe["module_count"], 2)
            self.assertEqual(probe["led_count"], 16)
            self.assertEqual([m["address"] for m in probe["modules"]], ["0x71", "0x73"])
            self.assertEqual(probe["modules"][0]["chip_id"], "0x6802")
            self.assertEqual(probe["modules"][0]["led_count"], 8)
            self.assertTrue(probe["modules"][0]["has_d5_brightness"])

    def test_apply_static_and_readback(self):
        backend = FakeSmbusBackend()
        p1, p2 = self._patch(backend)
        with tempfile.TemporaryDirectory() as tmp, p1, p2:
            ad = self._make_adapter(tmp, backend)
            ad.connect()
            result = ad.apply_rgb({
                "mode": "static", "color": "#123456", "brightness": 100,
                "speed": 5, "direction": "forward", "led_count": 1,
            })
            self.assertEqual(result["protocol"], "ENE DRAM RGB (SMBus)")
            self.assertEqual(result["module_count"], 2)
            self.assertEqual(result["led_count"], 16)
            expected = bytes([0x12, 0x56, 0x34]) * 8  # R,B,G
            for addr in (0x71, 0x73):
                regs = backend.devices[addr]
                self.assertEqual(regs[ene_dram.ENE_REG_DIRECT], 0)
                self.assertEqual(regs[ene_dram.ENE_REG_MODE], 1)
                self.assertEqual(regs[ene_dram.ENE_REG_BRIGHTNESS], 9)
                color = bytes(regs[ene_dram.ENE_REG_COLORS_EFFECT_V2 + i] for i in range(24))
                self.assertEqual(color, expected)
            rb = ad.readback(C.Category.RGB, {"mode": "static"})
            self.assertTrue(rb["handshake_ok"])
            self.assertEqual(rb["modules"]["0x71"]["color_head"][:6], [0x12, 0x56, 0x34] * 2)
            self.assertEqual(rb["modules"]["0x71"]["mode"], 1)

    def test_apply_static_brightness_scaling(self):
        backend = FakeSmbusBackend()
        p1, p2 = self._patch(backend)
        with tempfile.TemporaryDirectory() as tmp, p1, p2:
            ad = self._make_adapter(tmp, backend)
            ad.connect()
            ad.apply_rgb({"mode": "static", "color": "#FFFFFF", "brightness": 50})
            regs = backend.devices[0x71]
            color = bytes(regs[ene_dram.ENE_REG_COLORS_EFFECT_V2 + i] for i in range(3))
            self.assertEqual(color, bytes([0x80, 0x80, 0x80]))

    def test_apply_off_writes_black_static(self):
        backend = FakeSmbusBackend()
        p1, p2 = self._patch(backend)
        with tempfile.TemporaryDirectory() as tmp, p1, p2:
            ad = self._make_adapter(tmp, backend)
            ad.connect()
            ad.apply_rgb({"mode": "off", "color": "#FFFFFF", "brightness": 100})
            for addr in (0x71, 0x73):
                regs = backend.devices[addr]
                self.assertEqual(regs[ene_dram.ENE_REG_MODE], 1)
                color = bytes(regs[ene_dram.ENE_REG_COLORS_EFFECT_V2 + i] for i in range(24))
                self.assertEqual(color, bytes(24))
            rb = ad.readback(C.Category.RGB, {"mode": "off"})
            self.assertEqual(rb["modules"]["0x71"]["color_head"], [0, 0, 0, 0, 0, 0])

    def test_apply_breathing_starts_software_animation_and_static_stops_it(self):
        backend = FakeSmbusBackend()
        p1, p2 = self._patch(backend)
        with tempfile.TemporaryDirectory() as tmp, p1, p2:
            ad = self._make_adapter(tmp, backend)
            ad.connect()
            try:
                result = ad.apply_rgb({
                    "mode": "breathing", "color": "#FFFFFF", "brightness": 100, "speed": 5,
                })
                self.assertEqual(result["animation"], "software-synced")
                self.assertIsNotNone(ad._anim_thread)
                self.assertTrue(ad._anim_thread.is_alive())
                # 后台线程会逐帧写 0x8160 颜色缓冲并刷新 0x80A0
                deadline = time.time() + 1.0
                frame_writes = []
                while time.time() < deadline:
                    frame_writes = [
                        w for w in backend.writes
                        if w[0] == 0x71 and w[1] == ene_dram.ENE_REG_COLORS_EFFECT_V2
                        and isinstance(w[2], bytes) and len(w[2]) == 24
                    ]
                    if len(frame_writes) >= 2:
                        break
                    time.sleep(0.02)
                self.assertGreaterEqual(len(frame_writes), 2)
                # 切回静态后动画停止并写入目标颜色
                ad.apply_rgb({"mode": "static", "color": "#FFFFFF", "brightness": 100})
                self.assertFalse(ad._anim_active)
                self.assertIsNone(ad._anim_thread)
                regs = backend.devices[0x71]
                self.assertEqual(regs[ene_dram.ENE_REG_MODE], 1)
                color = bytes(regs[ene_dram.ENE_REG_COLORS_EFFECT_V2 + i] for i in range(24))
                self.assertEqual(color, bytes([0xFF] * 24))
            finally:
                ad.disconnect()

    def test_apply_rainbow_animation_and_hardware_persist(self):
        backend = FakeSmbusBackend()
        p1, p2 = self._patch(backend)
        with tempfile.TemporaryDirectory() as tmp, p1, p2:
            ad = self._make_adapter(tmp, backend)
            ad.connect()
            try:
                result = ad.apply_rgb({
                    "mode": "rainbow", "color": "#FFFFFF", "brightness": 80, "speed": 5,
                })
                self.assertEqual(result["animation"], "software-synced")
                self.assertTrue(ad._anim_thread.is_alive())
                # 模拟程序退出时切回硬件彩虹灯效（不依赖主机刷新）
                ad._stop_animation(persist_hardware=True)
                regs = backend.devices[0x73]
                self.assertEqual(regs[ene_dram.ENE_REG_MODE], 5)
                self.assertEqual(regs[ene_dram.ENE_REG_MODE + 2], 1)
                self.assertEqual(regs[ene_dram.ENE_REG_EFFECT_PARAM], 0x1C)
            finally:
                ad.disconnect()

    def test_render_animation_frames_differ_and_keep_rbg(self):
        white = (255, 255, 255)
        b0 = ene_dram.render_animation_frame(C.RGBMode.BREATHING, white, 100, 8, 0.0, 5)
        b1 = ene_dram.render_animation_frame(C.RGBMode.BREATHING, white, 100, 8, 1.0, 5)
        self.assertEqual(len(b0), 24)
        self.assertNotEqual(b0, b1)
        # 呼吸最低点应完全熄灭（亮度归零）
        period = 5.0 - 0.4 * (5 - 1)
        off = ene_dram.render_animation_frame(
            C.RGBMode.BREATHING, white, 100, 8, period * 0.75, 5)
        self.assertEqual(off, bytes(24))
        peak = ene_dram.render_animation_frame(
            C.RGBMode.BREATHING, white, 100, 8, period * 0.25, 5)
        self.assertEqual(peak, bytes([0xFF] * 24))
        # 白色 R=B=G 无法验证通道顺序，用彩色验证 R,B,G 线序
        rb = ene_dram.render_animation_frame(C.RGBMode.STATIC, (0x12, 0x34, 0x56), 100, 2, 0.0)
        self.assertEqual(rb, bytes([0x12, 0x56, 0x34, 0x12, 0x56, 0x34]))
        rainbow = ene_dram.render_animation_frame(C.RGBMode.RAINBOW, white, 100, 8, 0.5, 5)
        self.assertEqual(len(rainbow), 24)
        # 彩虹每颗灯颜色不同
        self.assertNotEqual(rainbow[:3], rainbow[3:6])
        rainbow2 = ene_dram.render_animation_frame(C.RGBMode.RAINBOW, white, 100, 8, 1.0, 5)
        self.assertNotEqual(rainbow, rainbow2)
        wave = ene_dram.render_animation_frame(C.RGBMode.WAVE, (0, 229, 255), 100, 8, 0.4, 5)
        self.assertEqual(len(wave), 24)
        self.assertNotEqual(wave[:3], wave[6:9])
        music = ene_dram.render_animation_frame(C.RGBMode.MUSIC, white, 100, 8, 0.3, 7)
        self.assertEqual(len(music), 24)
        dim = ene_dram.render_animation_frame(C.RGBMode.STATIC, white, 50, 2, 0.0)
        self.assertEqual(dim[:3], bytes([0x80, 0x80, 0x80]))

    def test_bridge_fallback_when_backend_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            desc = DeviceDescriptor(
                "rgb.memory_dram", "光威 DDR5 内存灯光", C.Category.RGB,
                "Gloway / ENE", "ene_dram")
            ad = ene_dram.EneDramAdapter(desc, {"bridge_dir": tmp, "led_count": 16})
            with mock.patch.object(ene_dram, "create_backend", side_effect=OSError("无 SMBus 后端")):
                self.assertTrue(ad.connect())
                self.assertEqual(ad.mode, "bridge")
                probe = ad.probe()
                self.assertEqual(probe["mode"], "bridge")
                self.assertEqual(probe["led_count"], 16)
                ad.apply_rgb({"mode": "static", "color": "#FFFFFF", "brightness": 100})
            saved = json.loads((Path(tmp) / "ene_dram_rgb.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["device"], "rgb.memory_dram")
            rb = ad.readback(C.Category.RGB, {"mode": "static"})
            self.assertTrue(rb["bridge_ack"])

    def test_apply_retries_connect_from_bridge(self):
        backend = FakeSmbusBackend()
        with tempfile.TemporaryDirectory() as tmp:
            desc = DeviceDescriptor(
                "rgb.memory_dram", "光威 DDR5 内存灯光", C.Category.RGB,
                "Gloway / ENE", "ene_dram")
            ad = ene_dram.EneDramAdapter(desc, {"bridge_dir": tmp, "led_count": 16})
            with mock.patch.object(ene_dram, "create_backend", side_effect=OSError("无设备")):
                ad.connect()
            self.assertEqual(ad.mode, "bridge")
            with mock.patch.object(ene_dram, "create_backend", return_value=backend), \
                    mock.patch.object(ene_dram, "smbus_mutex", return_value=contextlib.nullcontext()):
                result = ad.apply_rgb({"mode": "static", "color": "#FFFFFF", "brightness": 100})
            self.assertEqual(ad.mode, "real")
            self.assertEqual(result["protocol"], "ENE DRAM RGB (SMBus)")


if __name__ == "__main__":
    unittest.main()
