"""无线设备电池电量模块单元测试（无需真实硬件）。"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices import battery
from devices.battery import (
    WirelessBatteryMonitor,
    build_compx_frame,
    decode_compx_battery,
    decode_compx_identity,
    decode_gamebuds_status,
    decode_logitech_battery,
    li_ion_percent,
    normalize_gamebuds_frame,
)

# 本机实测抓包
COMPX_IDENTITY_CAPTURE = bytes.fromhex("130501000a03000000014e000010000000000085")
COMPX_BATTERY_CAPTURE = bytes.fromhex("134a0100026411000000000000000000000000d5")
LOGITECH_VOLTAGE_CAPTURE = bytes.fromhex("0f5c00")  # G502 LIGHTSPEED: 3932 mV，未接外接电源
GAMEBUDS_STATUS_CAPTURE = bytes.fromhex(
    "00b0010102020000010100001e01000000000000000000000000000000000000000000000000000000000100000000000000000000000000000000000000000000"
)


def compx_reply(level: int = 76, flags: int = 0x01, *, cmd: int = 0x4A, packets: int = 1,
                index: int = 0, trailer: int | None = None) -> bytes:
    r = bytearray(20)
    r[0], r[1], r[2], r[3], r[4] = 0x13, cmd, packets, index, 2
    r[5], r[6] = level, flags
    r[19] = (sum(r[:19]) & 0xFF) if trailer is None else trailer
    return bytes(r)


def gamebuds_frame(left_state: int, right_state: int, left: int, right: int,
                   extra: bytes = b"", prefix: bool = True) -> bytes:
    payload = bytearray(64)
    payload[0] = 0xB0
    payload[1] = 0x01
    payload[2] = 0x01
    payload[3], payload[4], payload[5], payload[6] = left_state, right_state, left, right
    payload[7:7 + len(extra)] = extra
    return (b"\x00" if prefix else b"") + bytes(payload)


class TestCompxKeyboardProtocol(unittest.TestCase):
    def test_request_frame_checksum(self):
        self.assertEqual(build_compx_frame(0x4A, 0), bytes.fromhex("134a00000000000000000000000000000000005d"))
        self.assertEqual(build_compx_frame(0x4A, 1)[19], 0x5E)
        self.assertEqual(build_compx_frame(0x05, 1)[:3], b"\x13\x05\x01")

    def test_live_capture_decode(self):
        self.assertEqual(decode_compx_battery(COMPX_BATTERY_CAPTURE),
                         {"percent": 100, "charging": True, "flags": 0x11})
        self.assertEqual(decode_compx_identity(COMPX_IDENTITY_CAPTURE), [0x03, 0, 0, 0, 0x01, 0x4E])

    def test_charging_flags(self):
        self.assertEqual(decode_compx_battery(compx_reply(76, 0x01))["charging"], False)
        self.assertEqual(decode_compx_battery(compx_reply(54, 0x10))["charging"], True)
        self.assertEqual(decode_compx_battery(compx_reply(54, 0x11))["charging"], True)
        self.assertEqual(decode_compx_battery(compx_reply(54, 0x00))["charging"], False)

    def test_rejects_non_replies(self):
        self.assertIsNone(decode_compx_battery(build_compx_frame(0x4A, 0)))  # 回显
        self.assertIsNone(decode_compx_battery(compx_reply(50, 0x01, packets=2, trailer=0x00)))  # 校验和错误
        self.assertIsNone(decode_compx_battery(compx_reply(0, 0x01)))
        self.assertIsNone(decode_compx_battery(compx_reply(101, 0x01)))
        self.assertIsNone(decode_compx_battery(compx_reply(50, 0x01, cmd=0x0A)))
        self.assertIsNone(decode_compx_battery(b"\x13\x4a\x00"))

    def test_mchose_zero_trailer_accepted(self):
        # MCHOSE 风格单包帧：trailer 留 0，byte2=1 / byte3=0
        parsed = decode_compx_battery(compx_reply(90, 0x00, packets=1, index=0, trailer=0))
        self.assertEqual(parsed["percent"], 90)

    def test_identity_rejects_bad_frame(self):
        bad = bytearray(COMPX_IDENTITY_CAPTURE)
        bad[19] ^= 0xFF
        self.assertIsNone(decode_compx_identity(bytes(bad)))
        self.assertIsNone(decode_compx_identity(build_compx_frame(0x05, 1)))


class TestLogitechHidppProtocol(unittest.TestCase):
    def test_voltage_curve(self):
        self.assertEqual(li_ion_percent(4500), 100)
        self.assertEqual(li_ion_percent(4186), 100)
        self.assertEqual(li_ion_percent(3932), 71)
        self.assertEqual(li_ion_percent(3859), 60)
        self.assertEqual(li_ion_percent(3500), 0)
        self.assertEqual(li_ion_percent(3000), 0)

    def test_voltage_feature_decode(self):
        parsed = decode_logitech_battery(0x1001, LOGITECH_VOLTAGE_CAPTURE)
        self.assertEqual(parsed["voltage_mv"], 3932)
        self.assertEqual(parsed["percent"], 71)
        self.assertFalse(parsed["charging"])
        self.assertFalse(parsed["full"])
        self.assertFalse(parsed["external_power"])
        # extPower + chargeStatus=0 -> 充电中
        charging = decode_logitech_battery(0x1001, bytes([0x0F, 0x5C, 0x80]))
        self.assertTrue(charging["charging"])
        self.assertFalse(charging["full"])
        # extPower + chargeStatus=1 -> 已充满（不再算充电中）
        full = decode_logitech_battery(0x1001, bytes([0x10, 0x00, 0x81]))
        self.assertTrue(full["full"])
        self.assertFalse(full["charging"])
        # extPower + chargeStatus=2 -> 接通电源但停止充电
        stopped = decode_logitech_battery(0x1001, bytes([0x0F, 0x5C, 0x82]))
        self.assertTrue(stopped["external_power"])
        self.assertFalse(stopped["charging"])
        self.assertFalse(stopped["full"])

    def test_battery_status_and_unified_decode(self):
        status = decode_logitech_battery(0x1000, bytes([85, 0, 0]))
        self.assertEqual((status["percent"], status["charging"], status["full"]), (85, False, False))
        charging = decode_logitech_battery(0x1000, bytes([85, 0, 1]))
        self.assertTrue(charging["charging"])
        full = decode_logitech_battery(0x1000, bytes([0, 0, 3]))
        self.assertEqual((full["percent"], full["full"], full["charging"]), (100, True, False))

        unified = decode_logitech_battery(0x1004, bytes([60, 0, 1]))
        self.assertEqual((unified["percent"], unified["charging"], unified["full"]), (60, True, False))
        unified_full = decode_logitech_battery(0x1004, bytes([60, 0, 3]))
        self.assertTrue(unified_full["full"])
        self.assertFalse(unified_full["charging"])
        grade = decode_logitech_battery(0x1004, bytes([0, 0x04, 1]))
        self.assertEqual(grade["percent"], 60)

    def test_rejects_invalid_payloads(self):
        self.assertIsNone(decode_logitech_battery(0x1001, bytes([0x00, 0x00, 0x00])))  # 0 mV 非法
        self.assertIsNone(decode_logitech_battery(0x1001, bytes([0xFF, 0xFF, 0x00])))  # 超出 5000 mV
        self.assertIsNone(decode_logitech_battery(0x1001, bytes([0x0F, 0x5C])))
        self.assertIsNone(decode_logitech_battery(0x9999, bytes([1, 2, 3])))


class TestSteelSeriesGameBudsProtocol(unittest.TestCase):
    def test_normalize_report_prefix(self):
        self.assertEqual(len(GAMEBUDS_STATUS_CAPTURE), 65)
        self.assertEqual(GAMEBUDS_STATUS_CAPTURE[0], 0x00)
        payload = normalize_gamebuds_frame(GAMEBUDS_STATUS_CAPTURE)
        self.assertEqual(payload[0], 0xB0)
        self.assertEqual(len(payload), 64)
        self.assertEqual(normalize_gamebuds_frame(payload), payload)

    def test_live_capture_disconnected(self):
        parsed = decode_gamebuds_status(GAMEBUDS_STATUS_CAPTURE)
        self.assertIsNotNone(parsed)
        self.assertIsNone(parsed["percent"])
        self.assertEqual(parsed["status"], "disconnected")
        self.assertEqual(parsed["status_text"], "未连接")
        self.assertFalse(parsed["online"])
        self.assertEqual([p["percent"] for p in parsed["parts"]], [None, None])
        self.assertEqual([p["state_text"] for p in parsed["parts"]], ["未连接", "未连接"])
        self.assertEqual(parsed["anc_text"], "")
        # 不再向用户输出任何佩戴状态字段/文案
        self.assertNotIn("佩戴", parsed["status_text"])
        for part in parsed["parts"]:
            self.assertNotIn("佩戴", part["state_text"])
            self.assertNotIn("state", part)
            self.assertNotIn("state_name", part)

    def test_both_buds_connected(self):
        frame = gamebuds_frame(3, 3, 78, 80, extra=bytes([0x0A, 0x03, 0x02]))
        parsed = decode_gamebuds_status(frame)
        self.assertEqual(parsed["percent"], 78)
        self.assertEqual(parsed["status"], "connected")
        self.assertEqual(parsed["status_text"], "已连接")
        self.assertTrue(parsed["online"])
        self.assertEqual([p["percent"] for p in parsed["parts"]], [78, 80])
        self.assertEqual([p["state_text"] for p in parsed["parts"]], ["已连接", "已连接"])
        self.assertEqual(parsed["anc_text"], "主动降噪")
        # 无报告 ID 前缀（Linux hidraw 原始帧）同样可解析
        self.assertEqual(decode_gamebuds_status(normalize_gamebuds_frame(frame)), parsed)

    def test_one_bud_connected(self):
        parsed = decode_gamebuds_status(gamebuds_frame(3, 1, 55, 0))
        self.assertEqual(parsed["percent"], 55)
        self.assertEqual(parsed["status"], "connected")
        self.assertEqual(parsed["status_text"], "已连接")
        self.assertTrue(parsed["online"])
        left, right = parsed["parts"]
        self.assertEqual((left["percent"], left["state_text"]), (55, "已连接"))
        self.assertEqual((right["percent"], right["state_text"]), (None, "未连接"))
        both_case = decode_gamebuds_status(gamebuds_frame(1, 1, 0, 0))
        self.assertIsNone(both_case["percent"])
        self.assertEqual(both_case["status"], "disconnected")
        self.assertEqual(both_case["status_text"], "未连接")
        self.assertFalse(both_case["online"])

    def test_out_of_case_levels(self):
        parsed = decode_gamebuds_status(gamebuds_frame(2, 2, 5, 9))
        self.assertEqual(parsed["percent"], 5)
        self.assertEqual(parsed["status"], "connected")
        self.assertEqual([p["percent"] for p in parsed["parts"]], [5, 9])
        self.assertEqual(parsed["parts"][0]["state_text"], "已连接")
        zero = decode_gamebuds_status(gamebuds_frame(2, 2, 0, 0))
        self.assertIsNone(zero["percent"])
        self.assertEqual(zero["status"], "disconnected")
        self.assertEqual(zero["status_text"], "未连接")
        # 超过 100 的电量视为无效，仅采用另一只耳机
        bad = decode_gamebuds_status(gamebuds_frame(3, 3, 150, 80))
        self.assertEqual((bad["parts"][0]["percent"], bad["parts"][1]["percent"]), (None, 80))
        self.assertEqual([p["state_text"] for p in bad["parts"]], ["未连接", "已连接"])
        self.assertEqual(bad["percent"], 80)
        self.assertEqual(bad["status_text"], "已连接")

    def test_monitor_connected_and_disconnected_online_counts(self):
        frame = {"v": gamebuds_frame(1, 1, 0, 0)}

        def probe(entry, runtime):
            parsed = decode_gamebuds_status(frame["v"])
            return {"ok": True, "present": True, **parsed}

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "wireless.json"
            cfg.write_text(json.dumps({"devices": [
                {"id": "bat.buds", "name": "寒冰豆", "kind": "headset", "protocol": "steelseries_gamebuds"}
            ]}), encoding="utf-8")
            mon = WirelessBatteryMonitor(cfg, probes={"steelseries_gamebuds": probe},
                                         idle_provider=lambda: 0.0)
            snap = mon.poll()
            d = snap["devices"][0]
            self.assertEqual((d["status"], d["status_text"], d["connection_mode"]), ("disconnected", "未连接", "wireless"))
            self.assertTrue(d["present"])
            self.assertFalse(d["online"])
            self.assertIsNone(d["percent"])
            self.assertEqual(snap["summary"]["online"], 0)
            self.assertEqual(snap["alerts"], [])
            # 耳机变为已连接（上报有效电量）→ 计入在线并显示左右耳电量
            frame["v"] = gamebuds_frame(3, 3, 78, 80)
            snap = mon.poll()
            d = snap["devices"][0]
            self.assertEqual((d["status"], d["status_text"]), ("connected", "已连接"))
            self.assertTrue(d["online"])
            self.assertEqual(d["percent"], 78)
            self.assertEqual(snap["summary"]["online"], 1)
            self.assertEqual([p["percent"] for p in d["parts"]], [78, 80])

    def test_rejects_other_reports(self):
        self.assertIsNone(decode_gamebuds_status(bytes([0x00, 0xB5, 0x01, 0x01, 0x01, 0x01, 0x00])))
        self.assertIsNone(decode_gamebuds_status(bytes([0xB0, 0x01, 0x01])))
        self.assertIsNone(decode_gamebuds_status(b""))

    def test_case_battery_decode(self):
        # 本机充电盒实测应答（65 字节，含前导报告 ID 0x00）：0xB7 64 64 2D 01 01 01 01 01 ...
        capture = bytes.fromhex("00b764642d0101010101") + b"\x00" * 55
        self.assertEqual(len(capture), 65)
        self.assertEqual(battery.decode_gamebuds_case_battery(capture), {"percent": 45})
        # 无报告 ID 前缀（Linux hidraw 原始帧）同样可解析
        self.assertEqual(battery.decode_gamebuds_case_battery(capture[1:]), {"percent": 45})
        # payload[3] = 0xFF 视为未知；0xB0 / 短帧不是充电盒电量应答
        unknown = bytearray(capture)
        unknown[4] = 0xFF
        self.assertIsNone(battery.decode_gamebuds_case_battery(bytes(unknown)))
        self.assertIsNone(battery.decode_gamebuds_case_battery(bytes([0x00, 0xB0, 0x01, 0x01, 0x2D])))
        self.assertIsNone(battery.decode_gamebuds_case_battery(bytes([0x00, 0xB7, 0x64])))
        self.assertIsNone(battery.decode_gamebuds_case_battery(b""))

    def test_case_probe_unplugged_when_missing(self):
        with mock.patch.object(battery._hid, "find_hid", return_value=None):
            res = battery._probe_gamebuds_case({"options": {}}, {})
        self.assertFalse(res["ok"])
        self.assertFalse(res["present"])
        self.assertIn("充电盒", res["error"])


class TestBatteryMonitor(unittest.TestCase):
    def _write_config(self, tmp: str, entries) -> Path:
        path = Path(tmp) / "wireless.json"
        path.write_text(json.dumps({"devices": entries}), encoding="utf-8")
        return path

    def test_poll_summary_and_snapshot_cache(self):
        calls = {"k": 0, "m": 0}

        def fake_k(entry, runtime):
            calls["k"] += 1
            return {"ok": True, "present": True, "online": True, "percent": 18, "charging": False,
                    "status": "discharging", "status_text": "使用中（2.4G 接收器）",
                    "model": "03 00 00 00 01 4E"}

        def fake_m(entry, runtime):
            calls["m"] += 1
            return {"ok": True, "present": True, "online": True, "percent": 71, "charging": False,
                    "full": False, "status": "discharging", "status_text": "使用中（2.4G）",
                    "voltage_mv": 3932, "protocol_label": "HID++ 0x1001 Battery Voltage"}

        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._write_config(tmp, [
                {"id": "bat.k", "name": "键盘", "kind": "keyboard", "protocol": "compx_by"},
                {"id": "bat.m", "name": "鼠标", "kind": "mouse", "protocol": "logitech_hidpp"},
            ])
            mon = WirelessBatteryMonitor(cfg, probes={"compx_by": fake_k, "logitech_hidpp": fake_m},
                                         idle_provider=lambda: 0.0)
            snap = mon.poll()
            self.assertEqual(snap["summary"], {"total": 2, "online": 2, "charging": 0, "low": 1})
            k, m = snap["devices"]
            self.assertEqual((k["percent"], k["online"], k["model"]), (18, True, "03 00 00 00 01 4E"))
            self.assertEqual((m["percent"], m["voltage_mv"], m["voltage"]), (71, 3932, "3.93 V"))
            self.assertEqual(m["protocol_label"], "HID++ 0x1001 Battery Voltage")
            json.dumps(snap, ensure_ascii=False)

            self.assertEqual((calls["k"], calls["m"]), (1, 1))
            cached = mon.snapshot(force=False, max_age=999)
            self.assertEqual(cached["devices"][1]["percent"], 71)
            self.assertEqual((calls["k"], calls["m"]), (1, 1))
            mon.snapshot(force=True)
            self.assertEqual((calls["k"], calls["m"]), (2, 2))

    def test_asleep_and_unplugged_retention(self):
        mode = {"v": "ok"}

        def probe(entry, runtime):
            if mode["v"] == "ok":
                return {"ok": True, "present": True, "online": True, "percent": 66,
                        "charging": False, "status": "discharging", "status_text": "使用中"}
            if mode["v"] == "asleep":
                return {"ok": False, "present": True, "error": "未响应"}
            return {"ok": False, "present": False, "error": "未找到接收器"}

        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._write_config(tmp, [{"id": "bat.m", "name": "鼠标", "protocol": "logitech_hidpp"}])
            mon = WirelessBatteryMonitor(cfg, probes={"logitech_hidpp": probe}, idle_provider=lambda: 0.0)
            self.assertTrue(mon.poll()["devices"][0]["online"])

            mode["v"] = "asleep"
            asleep = mon.poll()["devices"][0]
            self.assertFalse(asleep["online"])
            self.assertTrue(asleep["stale"])
            self.assertEqual(asleep["percent"], 66)
            self.assertEqual(asleep["status"], "asleep")
            self.assertIn("上次读数", asleep["status_text"])
            self.assertIn("未响应", asleep["error"])
            self.assertEqual(mon.poll()["summary"]["online"], 0)

            mode["v"] = "unplugged"
            gone = mon.poll()["devices"][0]
            self.assertFalse(gone["present"])
            self.assertFalse(gone["online"])
            self.assertFalse(gone["stale"])
            self.assertIsNone(gone["percent"])
            self.assertEqual(gone["status"], "unplugged")

    def test_first_failure_without_last_good(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._write_config(tmp, [{"id": "bat.k", "name": "键盘", "protocol": "compx_by"}])
            mon = WirelessBatteryMonitor(
                cfg, probes={"compx_by": lambda e, r: {"ok": False, "present": True, "error": "休眠"}},
                idle_provider=lambda: 0.0)
            d = mon.poll()["devices"][0]
            self.assertEqual((d["status"], d["online"], d["stale"], d["percent"]), ("offline", False, False, None))
            self.assertEqual(d["error"], "休眠")

    def test_idle_skips_keyboard_query(self):
        idle = {"v": 0.0}
        calls = {"n": 0}

        def probe(entry, runtime):
            calls["n"] += 1
            return {"ok": True, "present": True, "online": True, "percent": 55,
                    "charging": False, "status": "discharging", "status_text": "使用中"}

        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._write_config(tmp, [{"id": "bat.k", "name": "键盘", "protocol": "compx_by"}])
            mon = WirelessBatteryMonitor(cfg, probes={"compx_by": probe}, idle_provider=lambda: idle["v"])
            mon.poll()
            self.assertEqual(calls["n"], 1)
            idle["v"] = battery.IDLE_SKIP_SECONDS + 1
            snap = mon.poll()
            self.assertEqual(calls["n"], 1)
            self.assertEqual(snap["devices"][0]["percent"], 55)
            idle["v"] = 0.0
            mon.poll()
            self.assertEqual(calls["n"], 2)

    def test_unknown_protocol_and_probe_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._write_config(tmp, [
                {"id": "bat.x", "name": "X", "protocol": "nope"},
                {"id": "bat.y", "name": "Y", "protocol": "compx_by"},
            ])

            def boom(entry, runtime):
                raise RuntimeError("boom")

            mon = WirelessBatteryMonitor(cfg, probes={"compx_by": boom}, idle_provider=lambda: 0.0)
            snap = mon.poll()
            unknown, broken = snap["devices"]
            self.assertEqual(unknown["status"], "error")
            self.assertIn("未知电池协议", unknown["error"])
            self.assertEqual(broken["status"], "unplugged")
            self.assertIn("boom", broken["error"])
            json.dumps(snap, ensure_ascii=False)

    def test_missing_config_falls_back_to_default_devices(self):
        missing = Path(tempfile.gettempdir()) / "mxdex_missing_wireless_devices_zzz.json"
        if missing.exists():
            missing.unlink()
        mon = WirelessBatteryMonitor(missing)
        self.assertEqual([e["id"] for e in mon.devices()],
                         ["bat.monka_k100", "bat.logitech_g502", "bat.steelseries_gamebuds"])
        buds = [e for e in mon.devices() if e["id"] == "bat.steelseries_gamebuds"][0]
        self.assertEqual((buds["case"]["vid"], buds["case"]["pid"]), ("0x1038", "0x230C"))


class TestBatteryIntegration(unittest.TestCase):
    def test_project_config_lists_wireless_devices(self):
        doc = json.loads((ROOT / "config" / "wireless_devices.json").read_text(encoding="utf-8"))
        self.assertEqual([d["id"] for d in doc["devices"]],
                         ["bat.monka_k100", "bat.logitech_g502", "bat.steelseries_gamebuds"])
        self.assertEqual({d["protocol"] for d in doc["devices"]},
                         {"compx_by", "logitech_hidpp", "steelseries_gamebuds"})
        by_id = {d["id"]: d for d in doc["devices"]}
        self.assertEqual(by_id["bat.monka_k100"]["wired"]["vid"], "0x258A")
        self.assertEqual(by_id["bat.monka_k100"]["wired"]["pid"], "0x010C")
        self.assertEqual(by_id["bat.logitech_g502"]["wired"]["vid"], "0x046D")
        self.assertEqual(by_id["bat.logitech_g502"]["wired"]["pid"], "0xC08D")
        buds = by_id["bat.steelseries_gamebuds"]
        self.assertNotIn("wired", buds)
        case = buds["case"]
        self.assertEqual((case["vid"], case["pid"], case["label"]), ("0x1038", "0x230C", "充电盒"))
        self.assertIn("USB", case["unplugged_text"])
        self.assertEqual(case["options"]["usage_page"], "0xFFC0")
        self.assertNotIn("bat.steelseries_gamebuds_case", by_id)

    def test_web_bridge_payload_and_refresh_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "test_battery_bridge_devices.json"
            cfg.write_text(json.dumps({"devices": [
                {"id": "rgb.v1", "name": "虚拟灯", "category": "rgb", "vendor": "V", "adapter": "virtual"},
            ]}), encoding="utf-8")
            from devices.core import DeviceManager
            from devices.ui.web_bridge import WebBridgeServer
            mgr = DeviceManager(cfg)

            class DummyApp:
                def hide_to_background(self): pass

            server = WebBridgeServer(mgr, DummyApp())
            fake = {
                "updated_at": 1700000000.0,
                "devices": [{"id": "bat.t", "name": "测试设备", "percent": 50,
                             "charging": False, "status": "discharging"}],
                "summary": {"total": 1, "online": 1, "charging": 0, "low": 0},
            }
            try:
                with mock.patch.object(battery, "snapshot", return_value=fake) as snap:
                    data = server.state_payload()
                    self.assertEqual(data["wireless_batteries"], fake)
                    snap.assert_called_with()
                    res = server.dispatch({"action": "battery_refresh"})
                    self.assertIn("无线设备电量已刷新", res["message"])
                    self.assertIn("1/1", res["message"])
                    self.assertEqual(res["batteries"], fake)
                    snap.assert_called_with(force=True)
            finally:
                server.httpd.server_close()
                state = ROOT / "runtime" / "state_test_battery_bridge_devices.json"
                if state.exists():
                    state.unlink()

    def test_cli_battery_command(self):
        from devices.ui.cli import _print_battery, build_parser
        ap = build_parser()
        args = ap.parse_args(["battery", "--json"])
        self.assertEqual(args.cmd, "battery")
        self.assertTrue(args.json)
        fake = {
            "updated_at": 1700000000.0,
            "devices": [
                {"id": "bat.m", "name": "测试鼠标", "status_text": "使用中（2.4G）", "percent": 71,
                 "charging": False, "connection": "LIGHTSPEED", "updated_at": 1700000000.0,
                 "parts": [], "voltage_mv": 3932, "voltage": "3.93 V"},
                {"id": "bat.b", "name": "测试耳机", "status_text": "已连接", "percent": 78,
                 "charging": None, "connection": "2.4G", "updated_at": 1700000000.0,
                 "parts": [{"label": "左耳", "percent": 78, "state_text": "已连接"},
                           {"label": "右耳", "percent": 80, "state_text": "已连接"}],
                 "case": {"label": "充电盒", "percent": 48, "status_text": "充电中",
                          "stale": False}},
            ],
            "summary": {"total": 2, "online": 2, "charging": 0, "low": 0},
        }
        with mock.patch.object(battery, "snapshot", return_value=fake) as snap:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = _print_battery(False)
            self.assertEqual(rc, 0)
            text = buf.getvalue()
            self.assertIn("测试鼠标", text)
            self.assertIn("71%", text)
            self.assertIn("3.93 V", text)
            self.assertIn("左耳: 78%", text)
            self.assertIn("充电盒 48%", text)
            self.assertIn("充电中", text)
            snap.assert_called_with(force=True)

            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(_print_battery(True), 0)
            self.assertEqual(json.loads(buf.getvalue()), fake)

    def test_webui_has_battery_page(self):
        html = (ROOT / "devices" / "ui" / "webui" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-view="battery"', html)
        self.assertIn('id="view-battery"', html)
        self.assertIn('id="battery-grid"', html)
        self.assertIn("function renderBatteries()", html)
        self.assertIn("battery_refresh", html)
        self.assertIn("renderBatteries();", html)
        self.assertIn('id="battery-alerts"', html)
        self.assertIn('id="nav-battery-dot"', html)
        self.assertIn("function renderBatteryAlerts(wb)", html)
        self.assertIn("badge.wired", html)
        self.assertIn("connection_text", html)
        self.assertIn("有线连接（USB）", html)
        self.assertIn("badge.connected", html)
        self.assertIn("badge.disconnected", html)
        self.assertIn("connected:['connected','已连接']", html)
        self.assertIn("disconnected:['disconnected','未连接']", html)
        self.assertIn("case:'充电盒'", html)
        self.assertIn("bc-case", html)
        self.assertIn("d.case", html)
        self.assertIn("bcc-val", html)
        self.assertIn("low-batt-warning", html)
        self.assertIn("low-batt-critical", html)
        self.assertIn("low-batt-repeat", html)
        self.assertIn("saveLowBatterySettings", html)
        self.assertIn("low_battery_settings", html)
        self.assertIn("低于 3% 时升级为严重不足提醒并每 5 分钟重复弹出一次", html)
        self.assertNotIn("低于 5% 时升级为严重不足提醒", html)
        self.assertIn("unplugged:['unplugged','未接入']", html)
        self.assertNotIn("未佩戴", html)
        self.assertNotIn("not_worn", html)


class TestLowBatteryNotifications(unittest.TestCase):
    def _config(self, tmp: str, entries) -> Path:
        path = Path(tmp) / "wireless.json"
        path.write_text(json.dumps({"devices": entries}), encoding="utf-8")
        return path

    def test_low_battery_level_thresholds(self):
        self.assertIsNone(battery.low_battery_level(None))
        self.assertIsNone(battery.low_battery_level(10))          # 不低于 10% 不提醒
        self.assertEqual(battery.low_battery_level(9), "warning")
        self.assertEqual(battery.low_battery_level(4), "warning")
        self.assertEqual(battery.low_battery_level(3), "warning")  # 3% 仍为低于 10% 档（未低于 3%）
        self.assertEqual(battery.low_battery_level(2), "critical")
        self.assertEqual(battery.low_battery_level(0), "critical")
        self.assertIsNone(battery.low_battery_level(9, charging=True))
        self.assertIsNone(battery.low_battery_level(2, charging=True))
        # 自定义阈值
        self.assertEqual(battery.low_battery_level(14, warning=15, critical=8), "warning")
        self.assertEqual(battery.low_battery_level(7, warning=15, critical=8), "critical")
        self.assertIsNone(battery.low_battery_level(15, warning=15, critical=8))

    def test_alert_message_and_headset_detail(self):
        device = {
            "id": "bat.buds", "name": "赛睿寒冰豆", "percent": 8, "charging": None,
            "parts": [{"label": "左耳", "percent": 8}, {"label": "右耳", "percent": 40}],
        }
        warn = battery.build_battery_alert(device, "warning", 100.0)
        self.assertEqual((warn["level"], warn["threshold"], warn["percent"], warn["device_id"]),
                         ("warning", 10, 8, "bat.buds"))
        self.assertEqual(warn["time"], 100.0)
        self.assertIsNone(warn["repeat_minutes"])
        self.assertIn("已低于 10%", warn["message"])
        self.assertIn("左耳 8%", warn["message"])
        self.assertNotIn("右耳 40%", warn["message"])
        crit = battery.build_battery_alert(
            {**device, "percent": 2, "parts": [{"label": "左耳", "percent": 2}]}, "critical", 101.0)
        self.assertEqual(crit["threshold"], 3)
        self.assertEqual((crit["warning_threshold"], crit["critical_threshold"], crit["repeat_minutes"]),
                         (10, 3, 5))
        self.assertIn("已低于 3%", crit["message"])
        self.assertIn("左耳 2%", crit["message"])
        self.assertIn("立即充电", crit["message"])
        custom = battery.build_battery_alert(
            {**device, "percent": 6}, "critical", 102.0, warning=15, critical=8, repeat_minutes=7)
        self.assertEqual((custom["threshold"], custom["repeat_minutes"]), (8, 7))
        self.assertIn("已低于 8%", custom["message"])

    def test_monitor_alert_lifecycle(self):
        state = {"pct": 30, "charging": False}
        clock = {"now": 1000.0}

        def probe(entry, runtime):
            return {"ok": True, "present": True, "online": True, "percent": state["pct"],
                    "charging": state["charging"],
                    "status": "charging" if state["charging"] else "discharging",
                    "status_text": "测试", "parts": []}

        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._config(tmp, [{"id": "bat.m", "name": "测试鼠标", "protocol": "logitech_hidpp"}])
            mon = WirelessBatteryMonitor(cfg, probes={"logitech_hidpp": probe}, idle_provider=lambda: 0.0,
                                         settings_provider=lambda: {"warning_percent": 10,
                                                                    "critical_percent": 3,
                                                                    "repeat_minutes": 5},
                                         time_provider=lambda: clock["now"])
            self.assertEqual(mon.poll()["alerts"], [])
            self.assertEqual(mon.consume_alerts(), [])

            # 跌破 10% -> warning，只提醒一次
            state["pct"] = 9
            snap = mon.poll()
            self.assertEqual(len(snap["alerts"]), 1)
            alert = snap["alerts"][0]
            self.assertEqual((alert["level"], alert["threshold"], alert["percent"]), ("warning", 10, 9))
            self.assertEqual(alert["time"], 1000.0)
            self.assertEqual(snap["thresholds"], {"warning": 10, "critical": 3, "repeat_minutes": 5})
            self.assertEqual(snap["devices"][0]["alert_level"], "warning")
            self.assertIn("低于 10%", snap["devices"][0]["alert_text"])
            pending = mon.consume_alerts()
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["level"], "warning")
            self.assertEqual(mon.consume_alerts(), [])
            self.assertEqual(len(mon.active_alerts()), 1)

            # 同等级持续期间不重复提醒（即使超过 5 分钟，warning 也只提醒一次）
            clock["now"] = 1300.0
            state["pct"] = 7
            snap = mon.poll()
            self.assertEqual(snap["devices"][0]["percent"], 7)
            self.assertEqual(snap["devices"][0]["alert_level"], "warning")
            self.assertEqual(snap["alerts"][0]["time"], 1000.0)
            self.assertEqual(len(snap["alerts"]), 1)
            self.assertEqual(mon.consume_alerts(), [])

            # 跌破 3% -> 升级 critical，立即提醒
            clock["now"] = 1301.0
            state["pct"] = 2
            snap = mon.poll()
            self.assertEqual(snap["alerts"][0]["level"], "critical")
            self.assertEqual(snap["alerts"][0]["threshold"], 3)
            self.assertEqual(snap["alerts"][0]["time"], 1301.0)
            self.assertEqual(snap["devices"][0]["alert_level"], "critical")
            self.assertIn("低于 3%", snap["devices"][0]["alert_text"])
            self.assertEqual([a["level"] for a in mon.consume_alerts()], ["critical"])

            # critical 持续期间：5 分钟内不重复，满 5 分钟再次弹出
            state["pct"] = 1
            clock["now"] = 1600.9
            mon.poll()
            self.assertEqual(mon.consume_alerts(), [])
            clock["now"] = 1601.0
            snap = mon.poll()
            self.assertEqual(snap["devices"][0]["percent"], 1)
            self.assertEqual(snap["alerts"][0]["time"], 1601.0)
            self.assertEqual([a["level"] for a in mon.consume_alerts()], ["critical"])
            clock["now"] = 1800.0
            mon.poll()
            self.assertEqual(mon.consume_alerts(), [])
            clock["now"] = 1901.0
            mon.poll()
            self.assertEqual(len(mon.consume_alerts()), 1)

            # 充电中不提醒并复位
            state["charging"] = True
            snap = mon.poll()
            self.assertEqual(snap["alerts"], [])
            self.assertIsNone(snap["devices"][0]["alert_level"])
            self.assertEqual(mon.consume_alerts(), [])

            # 拔线后仍低于 3% -> 重新提醒
            state["charging"] = False
            clock["now"] = 2000.0
            snap = mon.poll()
            self.assertEqual(snap["alerts"][0]["level"], "critical")
            self.assertEqual(len(mon.consume_alerts()), 1)

            # 电量回升 -> 复位，之后再次跌破会重新提醒
            state["pct"] = 15
            snap = mon.poll()
            self.assertEqual(snap["alerts"], [])
            self.assertIsNone(snap["devices"][0]["alert_level"])
            state["pct"] = 8
            snap = mon.poll()
            self.assertEqual(snap["alerts"][0]["level"], "warning")
            self.assertEqual(len(mon.consume_alerts()), 1)

    def test_monitor_custom_thresholds_and_repeat_interval(self):
        state = {"pct": 14}
        clock = {"now": 500.0}

        def probe(entry, runtime):
            return {"ok": True, "present": True, "online": True, "percent": state["pct"],
                    "charging": False, "status": "discharging", "status_text": "测试", "parts": []}

        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._config(tmp, [{"id": "bat.m", "name": "测试鼠标", "protocol": "logitech_hidpp"}])
            mon = WirelessBatteryMonitor(
                cfg, probes={"logitech_hidpp": probe}, idle_provider=lambda: 0.0,
                settings_provider=lambda: {"warning_percent": 15, "critical_percent": 8,
                                           "repeat_minutes": 1},
                time_provider=lambda: clock["now"])
            snap = mon.poll()
            self.assertEqual(snap["alerts"][0]["level"], "warning")
            self.assertEqual(snap["alerts"][0]["threshold"], 15)
            self.assertIn("已低于 15%", snap["alerts"][0]["message"])
            self.assertEqual(snap["thresholds"], {"warning": 15, "critical": 8, "repeat_minutes": 1})
            mon.consume_alerts()

            state["pct"] = 7
            clock["now"] = 520.0
            snap = mon.poll()
            self.assertEqual(snap["alerts"][0]["level"], "critical")
            self.assertEqual(snap["alerts"][0]["threshold"], 8)
            self.assertEqual(snap["alerts"][0]["repeat_minutes"], 1)
            self.assertIn("已低于 8%", snap["alerts"][0]["message"])
            self.assertEqual(len(mon.consume_alerts()), 1)

            clock["now"] = 579.0
            mon.poll()
            self.assertEqual(mon.consume_alerts(), [])
            clock["now"] = 580.0
            snap = mon.poll()
            self.assertEqual(snap["alerts"][0]["time"], 580.0)
            self.assertEqual(len(mon.consume_alerts()), 1)

    def test_stale_low_battery_keeps_alert_without_repeat(self):
        state = {"ok": True}

        def probe(entry, runtime):
            if state["ok"]:
                return {"ok": True, "present": True, "online": True, "percent": 2,
                        "charging": False, "status": "discharging", "status_text": "使用中"}
            return {"ok": False, "present": True, "error": "休眠"}

        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._config(tmp, [{"id": "bat.m", "name": "测试鼠标", "protocol": "logitech_hidpp"}])
            mon = WirelessBatteryMonitor(cfg, probes={"logitech_hidpp": probe}, idle_provider=lambda: 0.0)
            self.assertEqual(mon.poll()["alerts"][0]["level"], "critical")
            mon.consume_alerts()
            state["ok"] = False
            snap = mon.poll()
            device = snap["devices"][0]
            self.assertEqual((device["status"], device["stale"]), ("asleep", True))
            self.assertEqual(device["alert_level"], "critical")
            self.assertEqual(len(snap["alerts"]), 1)
            self.assertEqual(snap["alerts"][0]["level"], "critical")
            self.assertEqual(mon.consume_alerts(), [])  # 沿用上次低电量读数，不重复提醒

    def test_preferences_notification_option(self):
        from devices import preferences
        self.assertIn("battery_low", preferences.NOTIFICATION_OPTIONS)
        orig = preferences.PREFERENCES_FILE
        with tempfile.TemporaryDirectory() as tmp:
            preferences.PREFERENCES_FILE = Path(tmp) / "preferences.json"
            try:
                self.assertFalse(preferences.notification_option_enabled("battery_low"))
                self.assertTrue(preferences.set_notification_option("battery_low", True))
                self.assertTrue(preferences.notification_option_enabled("battery_low"))
                self.assertTrue(preferences.notifications_enabled())
                self.assertFalse(preferences.set_notification_option("battery_low", False))
                self.assertFalse(preferences.notifications_enabled())
            finally:
                preferences.PREFERENCES_FILE = orig

    def test_low_battery_settings_persist_and_validate(self):
        from devices import preferences
        orig = preferences.PREFERENCES_FILE
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "preferences.json"
            preferences.PREFERENCES_FILE = path
            try:
                self.assertEqual(preferences.low_battery_settings(),
                                 {"warning_percent": 10, "critical_percent": 3, "repeat_minutes": 5})
                updated = preferences.set_low_battery_settings(
                    warning_percent=15, critical_percent=4, repeat_minutes=10)
                self.assertEqual(updated, {"warning_percent": 15, "critical_percent": 4,
                                           "repeat_minutes": 10})
                self.assertEqual(preferences.low_battery_settings(), updated)
                # 修改通知开关不会丢失低电量参数
                preferences.set_notification_option("battery_low", True)
                self.assertEqual(preferences.low_battery_settings(), updated)
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(saved["low_battery"], updated)
                # 只更新部分字段时其余沿用当前值
                self.assertEqual(
                    preferences.set_low_battery_settings(repeat_minutes=7),
                    {"warning_percent": 15, "critical_percent": 4, "repeat_minutes": 7})
                # 非法参数抛出中文错误
                with self.assertRaises(ValueError):
                    preferences.set_low_battery_settings(warning_percent=10, critical_percent=10,
                                                         repeat_minutes=5)
                with self.assertRaises(ValueError):
                    preferences.set_low_battery_settings(warning_percent=10, critical_percent=12,
                                                         repeat_minutes=5)
                with self.assertRaises(ValueError):
                    preferences.set_low_battery_settings(warning_percent=0)
                with self.assertRaises(ValueError):
                    preferences.set_low_battery_settings(repeat_minutes=0)
                with self.assertRaises(ValueError):
                    preferences.set_low_battery_settings(repeat_minutes="abc")
                with self.assertRaises(ValueError):
                    preferences.set_low_battery_settings(critical_percent=2.5)
            finally:
                preferences.PREFERENCES_FILE = orig

    def test_web_bridge_low_battery_settings_action(self):
        from devices import preferences
        from devices.ui.web_bridge import WebBridgeServer
        orig = preferences.PREFERENCES_FILE
        with tempfile.TemporaryDirectory() as tmp:
            preferences.PREFERENCES_FILE = Path(tmp) / "preferences.json"
            server = WebBridgeServer(None, None)
            try:
                res = server.dispatch({
                    "action": "low_battery_settings",
                    "warning_percent": 15, "critical_percent": 4, "repeat_minutes": 8,
                })
                self.assertEqual(res["settings"], {"warning_percent": 15, "critical_percent": 4,
                                                   "repeat_minutes": 8})
                self.assertIn("15%", res["message"])
                self.assertIn("每 8 分钟", res["message"])
                self.assertEqual(preferences.low_battery_settings()["repeat_minutes"], 8)
                with self.assertRaises(ValueError):
                    server.dispatch({"action": "low_battery_settings", "warning_percent": 5,
                                     "critical_percent": 5, "repeat_minutes": 5})
            finally:
                server.httpd.server_close()
                preferences.PREFERENCES_FILE = orig

    def test_battery_monitor_reads_preferences_settings(self):
        from devices import preferences
        orig = preferences.PREFERENCES_FILE
        state = {"pct": 12}

        def probe(entry, runtime):
            return {"ok": True, "present": True, "online": True, "percent": state["pct"],
                    "charging": False, "status": "discharging", "status_text": "测试", "parts": []}

        with tempfile.TemporaryDirectory() as tmp:
            preferences.PREFERENCES_FILE = Path(tmp) / "preferences.json"
            try:
                preferences.set_low_battery_settings(warning_percent=15, critical_percent=6,
                                                     repeat_minutes=2)
                cfg = self._config(tmp, [{"id": "bat.m", "name": "测试鼠标",
                                          "protocol": "logitech_hidpp"}])
                mon = WirelessBatteryMonitor(cfg, probes={"logitech_hidpp": probe},
                                             idle_provider=lambda: 0.0)
                snap = mon.poll()
                self.assertEqual(snap["alerts"][0]["level"], "warning")
                self.assertEqual(snap["alerts"][0]["threshold"], 15)
                self.assertEqual(snap["thresholds"],
                                 {"warning": 15, "critical": 6, "repeat_minutes": 2})
                mon.consume_alerts()

                # 设置页修改后立即生效（无需重启）
                state["pct"] = 5
                preferences.set_low_battery_settings(warning_percent=10, critical_percent=8,
                                                     repeat_minutes=1)
                snap = mon.poll()
                self.assertEqual(snap["alerts"][0]["level"], "critical")
                self.assertEqual(snap["alerts"][0]["threshold"], 8)
                self.assertEqual(snap["thresholds"]["repeat_minutes"], 1)
                self.assertIn("已低于 8%", snap["alerts"][0]["message"])
            finally:
                preferences.PREFERENCES_FILE = orig

    def test_tray_tip_kind_and_title(self):
        if sys.platform != "win32":
            self.skipTest("仅 Windows")
        from devices import preferences
        from devices.ui import tray
        seen = []

        class FakeShell:
            def Shell_NotifyIconW(self, msg, ptr):
                nid = ptr._obj
                seen.append((msg, nid.szInfo, nid.szInfoTitle))
                return 1

        orig_file = preferences.PREFERENCES_FILE
        orig_shell = tray._shell32
        with tempfile.TemporaryDirectory() as tmp:
            preferences.PREFERENCES_FILE = Path(tmp) / "preferences.json"
            t = tray.TrayIcon(title="默认标题")
            t._added = True
            t.hwnd = 1
            tray._shell32 = FakeShell()
            try:
                t.tip("低电量提醒", "battery_low", title="自定义标题")
                self.assertEqual(seen, [])
                preferences.set_notification_option("battery_low", True)
                t.tip("低电量提醒", "battery_low", title="自定义标题")
                self.assertEqual(seen, [(tray.NIM_MODIFY, "低电量提醒", "自定义标题")])
                t.tip("普通通知")
                self.assertEqual(seen[-1][2], "默认标题")
            finally:
                tray._shell32 = orig_shell
                preferences.PREFERENCES_FILE = orig_file

    def test_web_panel_alert_handler(self):
        from devices.ui.web_panel import WebPanelApp
        app = WebPanelApp.__new__(WebPanelApp)
        logs, tips = [], []

        class FakeMgr:
            def _log(self, level, device, message, category=None):
                logs.append((level, device, message, category))

        class FakeTray:
            def tip(self, text, kind="", title=""):
                tips.append((text, kind, title))

        app.mgr = FakeMgr()
        app.tray = FakeTray()
        app._handle_low_battery_alert({"device_id": "bat.m", "level": "critical",
                                       "message": "测试鼠标 电量仅剩 2%，已低于 3%，请立即充电！"})
        app._handle_low_battery_alert({"device_id": "bat.k", "level": "warning",
                                       "message": "测试键盘 电量仅 8%，已低于 10%，请注意充电"})
        app._handle_low_battery_alert({"device_id": "bat.x", "level": "warning", "message": ""})
        self.assertEqual(len(logs), 2)
        self.assertEqual((logs[0][0], logs[0][1], logs[0][3]), ("ERROR", "bat.m", "warning"))
        self.assertEqual(logs[1][0], "WARN")
        self.assertEqual(len(tips), 2)
        self.assertEqual(tips[0][1], "battery_low")
        self.assertIn("电量严重不足", tips[0][2])
        self.assertIn("低电量提醒", tips[1][2])

    def test_battery_watch_loop_consumes_alerts(self):
        import threading
        import time as _time
        from devices.ui import web_panel
        app = web_panel.WebPanelApp.__new__(web_panel.WebPanelApp)
        app._battery_stop = threading.Event()
        received = []
        app._handle_low_battery_alert = lambda alert: received.append(alert)
        alert = {"device_id": "bat.k", "level": "warning", "message": "低电量提醒"}
        calls = {"snap": 0}

        def fake_snapshot(force=False):
            calls["snap"] += 1
            self.assertTrue(force)
            return {}

        with mock.patch.object(web_panel, "BATTERY_WATCH_INITIAL_DELAY", 0.01), \
                mock.patch.object(web_panel, "BATTERY_WATCH_INTERVAL", 0.02), \
                mock.patch.object(web_panel.battery, "snapshot", side_effect=fake_snapshot), \
                mock.patch.object(web_panel.battery, "consume_alerts", return_value=[alert]):
            thread = threading.Thread(target=app._battery_watch_loop, daemon=True)
            thread.start()
            _time.sleep(0.15)
            app._battery_stop.set()
            thread.join(timeout=2.0)
            self.assertFalse(thread.is_alive())
        self.assertGreaterEqual(calls["snap"], 1)
        self.assertGreaterEqual(len(received), 1)
        self.assertEqual(received[0]["device_id"], "bat.k")


class TestConnectionModeDetection(unittest.TestCase):
    def _config(self, tmp: str, entries) -> Path:
        path = Path(tmp) / "wireless.json"
        path.write_text(json.dumps({"devices": entries}), encoding="utf-8")
        return path

    def test_wired_device_present_queries_hid(self):
        entry = {"wired": {"vid": "0x258A", "pid": "0x010C"}}
        with mock.patch.object(battery._hid, "find_hid", return_value={"vid": 0x258A}) as find:
            self.assertTrue(battery.wired_device_present(entry))
            find.assert_called_once_with(vid=0x258A, pid=0x010C)
        with mock.patch.object(battery._hid, "find_hid", return_value=None):
            self.assertFalse(battery.wired_device_present(entry))
        self.assertFalse(battery.wired_device_present({}))  # 未配置 wired（如寒冰豆）直接 False
        with mock.patch.object(battery._hid, "find_hid", side_effect=OSError("boom")):
            self.assertFalse(battery.wired_device_present(entry))

    def test_monitor_prefers_wired_and_skips_wireless_probe(self):
        state = {"wired": True}
        probe_calls = {"n": 0}

        def probe(entry, runtime):
            probe_calls["n"] += 1
            return {"ok": True, "present": True, "online": True, "percent": 9, "charging": False,
                    "status": "discharging", "status_text": "使用中（2.4G 接收器）", "parts": []}

        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._config(tmp, [{
                "id": "bat.k", "name": "Monka K100", "protocol": "compx_by",
                "wired": {"vid": "0x258A", "pid": "0x010C"},
            }])
            mon = WirelessBatteryMonitor(cfg, probes={"compx_by": probe},
                                         idle_provider=lambda: 0.0,
                                         wired_probe=lambda entry: state["wired"])
            snap = mon.poll()
            d = snap["devices"][0]
            self.assertEqual((d["connection_mode"], d["connection_text"]), ("wired", "有线（USB）"))
            self.assertEqual(d["status"], "wired")
            self.assertEqual(d["status_text"], "有线连接（USB）")
            self.assertTrue(d["wired_present"])
            self.assertTrue(d["present"])
            self.assertTrue(d["online"])
            self.assertIsNone(d["percent"])
            self.assertIsNone(d["alert_level"])
            self.assertEqual(snap["alerts"], [])           # 有线模式不触发低电量提醒
            self.assertEqual(probe_calls["n"], 0)          # 跳过 2.4G 电量查询
            self.assertEqual(snap["summary"]["online"], 1)
            json.dumps(snap, ensure_ascii=False)

            # 拔掉数据线切回 2.4G -> 恢复无线查询并识别为无线模式
            state["wired"] = False
            snap = mon.poll()
            d = snap["devices"][0]
            self.assertEqual((d["connection_mode"], d["connection_text"]), ("wireless", "无线（2.4G）"))
            self.assertEqual(d["status"], "discharging")
            self.assertEqual(d["percent"], 9)
            self.assertFalse(d["wired_present"])
            self.assertEqual(probe_calls["n"], 1)
            self.assertEqual(snap["alerts"][0]["level"], "warning")

    def test_wired_mode_clears_previous_low_battery_alert(self):
        state = {"wired": False}

        def probe(entry, runtime):
            return {"ok": True, "present": True, "online": True, "percent": 2, "charging": False,
                    "status": "discharging", "status_text": "使用中", "parts": []}

        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._config(tmp, [{"id": "bat.m", "name": "G502", "protocol": "logitech_hidpp",
                                      "wired": {"vid": "0x046D", "pid": "0xC08D"}}])
            mon = WirelessBatteryMonitor(cfg, probes={"logitech_hidpp": probe},
                                         idle_provider=lambda: 0.0,
                                         wired_probe=lambda entry: state["wired"])
            self.assertEqual(mon.poll()["alerts"][0]["level"], "critical")
            mon.consume_alerts()
            state["wired"] = True   # 插线充电/有线模式：低电量提醒复位
            snap = mon.poll()
            self.assertEqual(snap["alerts"], [])
            self.assertEqual(snap["devices"][0]["alert_level"], None)
            self.assertEqual(snap["devices"][0]["status_text"], "有线连接（USB）")
            self.assertEqual(mon.consume_alerts(), [])
            self.assertEqual(mon.active_alerts(), [])

    def test_unplugged_and_wireless_asleep_modes(self):
        mode = {"res": {"ok": False, "present": False, "error": "未找到接收器"}}

        def probe(entry, runtime):
            return mode["res"]

        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._config(tmp, [{"id": "bat.m", "name": "G502", "protocol": "logitech_hidpp",
                                      "wired": {"vid": "0x046D", "pid": "0xC08D"}}])
            mon = WirelessBatteryMonitor(cfg, probes={"logitech_hidpp": probe},
                                         idle_provider=lambda: 0.0, wired_probe=lambda entry: False)
            d = mon.poll()["devices"][0]
            self.assertEqual((d["connection_mode"], d["connection_text"]), ("unplugged", "未接入"))
            self.assertEqual(d["status"], "unplugged")

            mode["res"] = {"ok": True, "present": True, "online": True, "percent": 60,
                           "charging": False, "status": "discharging", "status_text": "使用中", "parts": []}
            d = mon.poll()["devices"][0]
            self.assertEqual((d["connection_mode"], d["connection_text"]), ("wireless", "无线（2.4G）"))
            mode["res"] = {"ok": False, "present": True, "error": "休眠"}
            d = mon.poll()["devices"][0]
            self.assertEqual(d["status"], "asleep")
            self.assertEqual((d["connection_mode"], d["connection_text"]), ("wireless", "无线（2.4G）"))

    def test_case_merged_into_gamebuds_device(self):
        buds = {"v": gamebuds_frame(3, 3, 78, 80)}

        def buds_probe(entry, runtime):
            parsed = decode_gamebuds_status(buds["v"])
            return {"ok": True, "present": True, **parsed}

        state = {"res": {
            "ok": True, "present": True, "online": True, "percent": 7, "charging": True, "full": False,
            "status": "charging", "status_text": "充电中", "parts": [],
            "protocol_label": "SteelSeries · 0xB7 充电盒电量帧",
        }}
        seen_entries = []

        def case_probe(entry, runtime):
            seen_entries.append(entry)
            return state["res"]

        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._config(tmp, [{
                "id": "bat.buds", "name": "赛睿寒冰豆 Arctis GameBuds", "kind": "headset",
                "protocol": "steelseries_gamebuds",
                "case": {"vid": "0x1038", "pid": "0x230C", "label": "充电盒",
                         "unplugged_text": "未接入 USB",
                         "protocol_label": "SteelSeries · 0xB7 充电盒电量帧",
                         "options": {"usage_page": "0xFFC0", "usage": "0x0001"}},
            }])
            mon = WirelessBatteryMonitor(cfg, probes={
                "steelseries_gamebuds": buds_probe,
                "steelseries_gamebuds_case": case_probe,
            }, idle_provider=lambda: 0.0)
            snap = mon.poll()
            # 充电盒不再作为独立设备，电量合并在寒冰豆条目的 case 字段中
            self.assertEqual([d["id"] for d in snap["devices"]], ["bat.buds"])
            d = snap["devices"][0]
            self.assertEqual((d["status"], d["percent"], d["protocol_label"]),
                             ("connected", 78, "SteelSeries · 0xB0 状态帧"))
            self.assertEqual((seen_entries[0]["vid"], seen_entries[0]["pid"]), ("0x1038", "0x230C"))
            case = d["case"]
            self.assertEqual((case["label"], case["percent"], case["charging"], case["full"], case["online"]),
                             ("充电盒", 7, True, False, True))
            self.assertEqual((case["status"], case["status_text"]), ("charging", "充电中"))
            self.assertEqual(case["protocol_label"], "SteelSeries · 0xB7 充电盒电量帧")
            self.assertEqual(snap["alerts"], [])  # 充电盒接入 USB 充电中不触发低电量提醒
            self.assertEqual(snap["summary"], {"total": 1, "online": 1, "charging": 0, "low": 0})

            # 充满 100%
            state["res"] = {**state["res"], "percent": 100, "charging": False, "full": True,
                            "status": "full", "status_text": "已充满"}
            case = mon.poll()["devices"][0]["case"]
            self.assertEqual((case["status"], case["full"], case["percent"], case["charging"]),
                             ("full", True, 100, False))

            # 充电盒在但未响应：保留上次读数并标 stale
            state["res"] = {"ok": False, "present": True, "error": "充电盒未响应电量查询"}
            case = mon.poll()["devices"][0]["case"]
            self.assertEqual((case["percent"], case["stale"], case["online"], case["status"]),
                             (100, True, False, "full"))

            # 拔掉充电盒 USB → 未接入，使用配置的 unplugged_text；耳机条目仍保留
            state["res"] = {"ok": False, "present": False, "error": "未检测到充电盒 (1038:230C，需接入 USB)"}
            snap = mon.poll()
            self.assertEqual(len(snap["devices"]), 1)
            d = snap["devices"][0]
            self.assertEqual((d["online"], d["percent"]), (True, 78))
            case = d["case"]
            self.assertEqual((case["status"], case["present"], case["online"], case["percent"]),
                             ("unplugged", False, False, None))
            self.assertEqual(case["status_text"], "未接入 USB")

            # 接收器拔出但充电盒仍接入：主设备未接入，case 仍可显示电量
            buds["v"] = gamebuds_frame(1, 1, 0, 0)
            state["res"] = {"ok": True, "present": True, "online": True, "percent": 48,
                            "charging": True, "full": False, "status": "charging",
                            "status_text": "充电中", "parts": []}
            snap = mon.poll()
            d = snap["devices"][0]
            self.assertEqual((d["status"], d["online"], d["percent"]), ("disconnected", False, None))
            self.assertEqual((d["case"]["percent"], d["case"]["status"]), (48, "charging"))


if __name__ == "__main__":
    unittest.main()
