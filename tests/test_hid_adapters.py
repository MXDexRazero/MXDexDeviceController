"""HID 直控适配器单元测试（无需真实硬件）。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices import adapters, constants as C
from devices.adapters import asrock_usb, logitech_lightspeed as logi, sinowealth_keyboard as sino
from devices.models import DeviceDescriptor


class TestAdapterDiscovery(unittest.TestCase):
    def test_new_real_adapters_registered(self):
        registry = adapters.discover()
        self.assertIs(registry.get("asrock_polychrome_usb"), asrock_usb.AsrockPolychromeUsbAdapter)
        self.assertIs(registry.get("sinowealth_keyboard"), sino.SinowealthKeyboardAdapter)
        self.assertIs(registry.get("logitech_lightspeed"), logi.LogitechG502Adapter)

    def test_devices_json_uses_real_adapters(self):
        devices_doc = json.loads((ROOT / "config" / "devices.json").read_text(encoding="utf-8"))
        support_doc = json.loads((ROOT / "config" / "device_support.json").read_text(encoding="utf-8"))
        support = {item["support_id"]: item for item in support_doc["devices"]}
        by_id = {item["id"]: item for item in devices_doc["devices"]}
        expected = {
            "rgb.asrock_addr1": "asrock_polychrome_usb",
            "rgb.asrock_addr2": "asrock_polychrome_usb",
            "rgb.asrock_addr3": "asrock_polychrome_usb",
            "rgb.asrock_rgb1": "asrock_polychrome_usb",
            "rgb.monka_k100": "sinowealth_keyboard",
            "rgb.g502_ls": "logitech_lightspeed",
        }
        for dev_id, adapter_name in expected.items():
            item = by_id[dev_id]
            self.assertEqual(item["adapter"], adapter_name)
            entry = support[item["support_id"]]
            self.assertEqual(entry["adapter"], adapter_name)
        self.assertEqual(by_id["rgb.asrock_rgb1"]["options"]["zones"], [0, 4])


class TestAsrockUsbProtocol(unittest.TestCase):
    def test_zone_packet_layout(self):
        pkt = asrock_usb.build_zone_packet(2, asrock_usb.MODE_STATIC, 0xE0, (0xFF, 0x00, 0x88), rgswap=False)
        self.assertEqual(len(pkt), 65)
        self.assertEqual(pkt[0], 0x00)
        self.assertEqual(pkt[1], 0x10)
        self.assertEqual(pkt[3], 2)
        self.assertEqual(pkt[4], 0x01)
        self.assertEqual((pkt[5], pkt[6], pkt[7]), (0x00, 0xFF, 0x88))  # 未交换时 G/R/B
        self.assertEqual(pkt[8], 0xE0)
        self.assertEqual(pkt[9], 0xFF)
        swapped = asrock_usb.build_zone_packet(4, asrock_usb.MODE_OFF, 0, (0x11, 0x22, 0x33), rgswap=True)
        self.assertEqual((swapped[5], swapped[6], swapped[7]), (0x11, 0x22, 0x33))

    def test_request_packets(self):
        header = asrock_usb.build_header_request(0x02)
        self.assertEqual((header[1], header[3]), (0x14, 0x02))
        zone_req = asrock_usb.build_zone_request(7)
        self.assertEqual((zone_req[1], zone_req[3]), (0x11, 7))
        commit = asrock_usb.build_commit_packet()
        self.assertEqual(commit[1], 0x12)
        for pkt in (header, zone_req, commit):
            self.assertEqual(len(pkt), 65)

    def test_mode_and_speed_mapping(self):
        self.assertEqual(asrock_usb.map_mode({"mode": "static", "color": "#FFFFFF"})[0], asrock_usb.MODE_STATIC)
        self.assertEqual(asrock_usb.map_mode({"mode": "off"})[0], asrock_usb.MODE_OFF)
        self.assertEqual(asrock_usb.map_mode({"mode": "breathing"})[0], asrock_usb.MODE_BREATHING)
        self.assertEqual(asrock_usb.map_mode({"mode": "rainbow"})[0], asrock_usb.MODE_RAINBOW)
        self.assertEqual(asrock_usb.map_mode({"mode": "wave"})[0], asrock_usb.MODE_WAVE)
        self.assertEqual(asrock_usb.map_mode({"mode": "music"})[0], asrock_usb.MODE_MUSIC)
        self.assertEqual(asrock_usb.map_mode({"mode": "follow"})[0], asrock_usb.MODE_STATIC)
        self.assertEqual(asrock_usb.speed_to_byte(1), 0xFF)
        self.assertEqual(asrock_usb.speed_to_byte(10), 0x00)
        self.assertTrue(0x00 <= asrock_usb.speed_to_byte(5) <= 0xFF)

    def test_bridge_fallback_writes_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            desc = DeviceDescriptor("rgb.asrock", "华擎", C.Category.RGB, "ASRock", "asrock_polychrome_usb")
            ad = asrock_usb.AsrockPolychromeUsbAdapter(
                desc, {"bridge_dir": tmp, "zone": 2, "header": "ADDR_LED1", "led_count": 12})
            with mock.patch.object(asrock_usb, "get_controller", return_value=None):
                self.assertTrue(ad.connect())
                self.assertEqual(ad.mode, "bridge")
                result = ad.apply_rgb({"mode": "static", "color": "#FFFFFF", "brightness": 100})
            self.assertEqual(result["color"], "#FFFFFF")
            saved = json.loads((Path(tmp) / "asrock_rgb.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["device"], "rgb.asrock")
            self.assertTrue((Path(tmp) / "sync_color.txt").exists())

    def test_apply_retries_and_switches_to_real(self):
        class FakeCtrl:
            led_counts = [1, 0, 12, 0, 0, 0, 0, 0]
            avail_mask = 0x04
            rgswap_mask = 0xFF

            def __init__(self):
                self.writes = []

            def available_zones(self):
                return [2]

            def rgswap(self, zone):
                return False

            def write_zone(self, zone, mode_byte, speed_byte, rgb):
                self.writes.append((zone, mode_byte, speed_byte, tuple(rgb)))
                return True

        with tempfile.TemporaryDirectory() as tmp:
            desc = DeviceDescriptor("rgb.asrock", "华擎", C.Category.RGB, "ASRock", "asrock_polychrome_usb")
            ad = asrock_usb.AsrockPolychromeUsbAdapter(
                desc, {"bridge_dir": tmp, "zone": 2, "header": "ADDR_LED1", "led_count": 12})
            with mock.patch.object(asrock_usb, "get_controller", return_value=None):
                ad.connect()
                self.assertEqual(ad.mode, "bridge")
            fake = FakeCtrl()
            with mock.patch.object(asrock_usb, "get_controller", return_value=fake):
                result = ad.apply_rgb({"mode": "static", "color": "#FFFFFF", "brightness": 100})
            self.assertEqual(ad.mode, "real")
            self.assertEqual(result["protocol"], "ASRock Polychrome USB HID")
            self.assertEqual(fake.writes[0][0], 2)
            self.assertEqual(fake.writes[0][1], asrock_usb.MODE_STATIC)
            self.assertEqual(fake.writes[0][3], (255, 255, 255))


class TestSinowealthProtocol(unittest.TestCase):
    def _cfg(self):
        cfg = bytearray(sino.CFG_LEN)
        cfg[0x7E:0x80] = sino.MARKER
        return cfg

    def _ct(self):
        return bytearray(sino.CT_LEN)

    def test_command_packet_layout(self):
        pkt = sino.build_command_packet(0x84, 0x80)
        self.assertEqual(len(pkt), 520)
        self.assertEqual(pkt[0], 0x06)
        self.assertEqual(pkt[1], 0x84)
        self.assertEqual(pkt[4], 0x01)
        self.assertEqual((pkt[6], pkt[7]), (0x80, 0x00))

    def test_levels(self):
        self.assertEqual(sino.brightness_to_level(0), 0)
        self.assertEqual(sino.brightness_to_level(100), 9)
        self.assertEqual(sino.speed_to_level(1), 0)
        self.assertEqual(sino.speed_to_level(10), 4)

    def test_patch_static(self):
        cfg, ct, meta = sino.patch_config_for_target(
            self._cfg(), self._ct(), {"mode": "static", "color": "#FF8000", "brightness": 100})
        self.assertEqual(cfg[sino.OFF_EFFECT], sino.EFFECT_SOLID)
        self.assertEqual(cfg[sino.OFF_LIGHT_TYPE], 0)
        self.assertEqual(cfg[sino.SOLID_ENTRY], 9)
        self.assertEqual(cfg[sino.SOLID_ENTRY + 1], 0)
        self.assertEqual(cfg[0x7E:0x80], sino.MARKER)
        self.assertEqual(ct[sino.COLOR_BLOCK_SOLID:sino.COLOR_BLOCK_SOLID + 3], b"\xff\x80\x00")
        self.assertEqual(meta["effect"], sino.EFFECT_SOLID)

    def test_patch_off_and_breathing_and_rainbow(self):
        cfg, ct, meta = sino.patch_config_for_target(
            self._cfg(), self._ct(), {"mode": "off"})
        self.assertEqual(cfg[sino.OFF_EFFECT], sino.EFFECT_OFF)
        self.assertIsNone(ct)
        self.assertEqual(meta["effect_name"], "off")

        cfg, ct, meta = sino.patch_config_for_target(
            self._cfg(), self._ct(), {"mode": "breathing", "color": "#112233", "speed": 10, "brightness": 50})
        self.assertEqual(cfg[sino.OFF_EFFECT], sino.EFFECT_BREATHING)
        self.assertEqual(cfg[sino.BREATHING_ENTRY + 1], (4 << 4))
        self.assertEqual(ct[sino.COLOR_BLOCK_BREATHING:sino.COLOR_BLOCK_BREATHING + 3], b"\x11\x22\x33")
        self.assertEqual(meta["effect_name"], "breathing")

        cfg, ct, meta = sino.patch_config_for_target(
            self._cfg(), self._ct(), {"mode": "rainbow", "brightness": 100, "speed": 5})
        self.assertEqual(cfg[sino.OFF_EFFECT], sino.EFFECT_RAINBOW)
        self.assertIsNone(ct)
        self.assertEqual(cfg[0x3A], 9)
        self.assertEqual(cfg[0x3B] & 0x0F, 0x07)
        self.assertEqual(meta["effect_name"], "rainbow")

    def test_patch_rejects_missing_marker(self):
        cfg = self._cfg()
        cfg[0x7E] = 0x00
        with self.assertRaises(ValueError):
            sino.patch_config_for_target(bytes(cfg), self._ct(), {"mode": "static"})

    def test_bridge_fallback_when_no_device(self):
        with tempfile.TemporaryDirectory() as tmp:
            desc = DeviceDescriptor("rgb.k100", "K100", C.Category.RGB, "Monka", "sinowealth_keyboard")
            ad = sino.SinowealthKeyboardAdapter(desc, {"bridge_dir": tmp, "led_count": 99})
            with mock.patch.object(sino._hid, "IS_WINDOWS", False):
                self.assertTrue(ad.connect())
                self.assertEqual(ad.mode, "bridge")
                ad.apply_rgb({"mode": "static", "color": "#FFFFFF"})
            saved = json.loads((Path(tmp) / "signalrgb_devices.json").read_text(encoding="utf-8"))
            self.assertIn("rgb.k100", saved)


class TestLogitechProtocol(unittest.TestCase):
    def test_fap_packet(self):
        pkt = logi.build_fap_packet(1, 7, logi.CMD_SET_EFFECT, bytes([0xAA] * 20))
        self.assertEqual(len(pkt), 20)
        self.assertEqual((pkt[0], pkt[1], pkt[2], pkt[3]), (0x11, 1, 7, 0x30))
        self.assertEqual(len(pkt[4:]), 16)

    def test_sw_ctl_packet(self):
        on = logi.build_sw_ctl_packet(1, 7, True)
        self.assertEqual(on[3], 0x80)
        self.assertEqual((on[4], on[5]), (1, 1))
        off = logi.build_sw_ctl_packet(1, 7, False)
        self.assertEqual((off[4], off[5]), (0, 0))

    def test_set_effect_packet_direct_and_spectrum(self):
        direct = logi.build_set_effect_packet(1, 7, 0, 1, logi.MODE_DIRECT, (0xFF, 0x80, 0x00), 100, 5)
        self.assertEqual((direct[3], direct[4], direct[5]), (0x30, 0, 1))
        self.assertEqual(tuple(direct[6:9]), (0xFF, 0x80, 0x00))
        self.assertEqual(direct[16], 0)
        spectrum = logi.build_set_effect_packet(1, 7, 0, 2, logi.MODE_SPECTRUM, (0, 0, 0), 60, 10)
        self.assertEqual(spectrum[13], 60)
        breathing = logi.build_set_effect_packet(1, 7, 0, 3, logi.MODE_BREATHING, (0, 0, 0), 80, 1)
        self.assertEqual(breathing[12], 80)

    def test_speed_mapping(self):
        self.assertEqual(logi.logitech_speed(1), 0xC8)
        self.assertEqual(logi.logitech_speed(10), 0x0A)

    def test_parse_responses(self):
        root = bytearray(20)
        root[0], root[1], root[2], root[3], root[4] = 0x11, 1, 0, 0x01, 7
        self.assertEqual(logi.parse_root_feature(bytes(root), 1), 7)
        self.assertEqual(logi.parse_root_feature(bytes(root), 2), 0)
        self.assertEqual(logi.parse_root_feature(b"\x11\x01\x00", 1), 0)

        info = bytearray(20)
        info[0], info[4], info[5], info[6], info[7] = 0x11, 0, 0x00, 0x02, 4
        parsed = logi.parse_zone_info(bytes(info), 0)
        self.assertEqual(parsed, {"zone": 0, "location": 2, "fx_count": 4})
        self.assertIsNone(logi.parse_zone_info(bytes(info), 1))

        ctrl = bytearray(20)
        ctrl[0], ctrl[4], ctrl[5], ctrl[6], ctrl[7], ctrl[10], ctrl[11] = (
            0x11, 0, 1, 0x00, 0x03, 0x00, 0x64)
        parsed_ctrl = logi.parse_fx_control(bytes(ctrl), 0, 1)
        self.assertEqual(parsed_ctrl, {"index": 1, "mode": 3, "speed": 100})
        self.assertIsNone(logi.parse_fx_control(bytes(ctrl), 0, 2))

    def test_bridge_fallback_when_no_receiver(self):
        with tempfile.TemporaryDirectory() as tmp:
            desc = DeviceDescriptor("rgb.g502", "G502", C.Category.RGB, "Logitech", "logitech_lightspeed")
            ad = logi.LogitechG502Adapter(desc, {"bridge_dir": tmp, "led_count": 2})
            with mock.patch.object(logi, "get_receiver", return_value=None):
                self.assertTrue(ad.connect())
                self.assertEqual(ad.mode, "bridge")
                ad.apply_rgb({"mode": "static", "color": "#FFFFFF"})
            saved = json.loads((Path(tmp) / "signalrgb_devices.json").read_text(encoding="utf-8"))
            self.assertIn("rgb.g502", saved)

    def test_apply_retries_and_switches_to_real(self):
        class FakeRec:
            slot = 1
            feature_index = 7
            handle = 123
            zones = [{
                "zone": 0, "location": 1,
                "fx": [{"index": 0, "mode": 0}, {"index": 1, "mode": 1}],
            }]
            find_fx = staticmethod(logi._LogitechReceiver.find_fx)

            def __init__(self):
                self.sent = []

            def _transact(self, slot, feature_index, command, data=b"", timeout_ms=350):
                self.sent.append((slot, feature_index, command))
                return b"\x11\x01\x07" + bytes([command]) + b"\x00" * 16

        with tempfile.TemporaryDirectory() as tmp:
            desc = DeviceDescriptor("rgb.g502", "G502", C.Category.RGB, "Logitech", "logitech_lightspeed")
            ad = logi.LogitechG502Adapter(desc, {"bridge_dir": tmp, "led_count": 2})
            with mock.patch.object(logi, "get_receiver", return_value=None):
                ad.connect()
                self.assertEqual(ad.mode, "bridge")
            fake = FakeRec()
            with mock.patch.object(logi, "get_receiver", return_value=fake):
                result = ad.apply_rgb({"mode": "static", "color": "#FFFFFF", "brightness": 100})
            self.assertEqual(ad.mode, "real")
            self.assertEqual(result["protocol"], "Logitech HID++ 0x8070")
            commands = [item[2] for item in fake.sent]
            self.assertIn(logi.CMD_SET_SW_CTL, commands)
            self.assertIn(logi.CMD_SET_EFFECT, commands)


if __name__ == "__main__":
    unittest.main()
