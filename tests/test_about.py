"""「关于」页与版本号规则单元测试：更新日志解析、版本递增、致谢数据与页面标记。"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from devices import about, constants as C


class TestVersionRules(unittest.TestCase):
    def test_version_format(self):
        self.assertRegex(C.APP_VERSION, r"^\d+\.\d+\.\d+$")

    def test_bump_version(self):
        self.assertEqual(about.bump_version("0.10.2", "major"), "1.0.0")
        self.assertEqual(about.bump_version("0.10.2", "minor"), "0.11.0")
        self.assertEqual(about.bump_version("0.10.2", "patch"), "0.10.3")
        self.assertEqual(about.bump_version("v0.10.2", "新增功能"), "0.11.0")
        self.assertEqual(about.bump_version("0.10.2", "重构"), "1.0.0")
        self.assertEqual(about.bump_version("0.10.2", "修改功能"), "0.10.3")
        with self.assertRaises(ValueError):
            about.bump_version("0.10.2", "unknown")

    def test_version_rules_payload(self):
        data = about.about_payload()
        self.assertEqual([r["label"] for r in data["version_rules"]],
                         ["程序重构", "新增功能", "修改功能"])
        self.assertEqual([r["pattern"] for r in data["version_rules"]],
                         ["v(n+1).0.0", "vx.(n+1).0", "vx.x.(n+1)"])


class TestChangelog(unittest.TestCase):
    def test_changelog_file_exists(self):
        self.assertTrue(about.CHANGELOG_FILE.is_file())
        text = about.CHANGELOG_FILE.read_text(encoding="utf-8")
        self.assertIn("## v0.11.0", text)
        self.assertIn("## v0.10.2", text)
        self.assertIn("版本号规则", text)

    def test_latest_release_matches_app_version(self):
        doc = about.load_changelog()
        releases = doc["releases"]
        self.assertGreaterEqual(len(releases), 10)
        self.assertEqual(releases[0]["version"], C.APP_VERSION)
        self.assertEqual(releases[0]["tag"], "v" + C.APP_VERSION)
        self.assertTrue(releases[0]["date"])
        versions = [r["version"] for r in releases]
        self.assertIn("0.10.2", versions)
        self.assertEqual(len(versions), len(set(versions)))

    def test_release_sections_parsed(self):
        doc = about.load_changelog()
        latest = doc["releases"][0]
        self.assertTrue(latest["sections"])
        items = [it for s in latest["sections"] for it in s["items"]]
        self.assertTrue(items)
        v112 = next(r for r in doc["releases"] if r["version"] == "0.11.2")
        self.assertTrue(any("关于" in it for s in v112["sections"] for it in s["items"]))
        v110 = next(r for r in doc["releases"] if r["version"] == "0.11.0")
        titles = [s["title"] for s in v110["sections"]]
        self.assertIn("新增", titles)
        self.assertIn("修改", titles)
        self.assertTrue(any("v0.10.2" in it or "0.11.0" in it
                            for s in v110["sections"] for it in s["items"]))

    def test_missing_changelog_is_safe(self):
        doc = about.load_changelog(Path("__missing_changelog__.md"))
        self.assertEqual(doc["raw"], "")
        self.assertEqual(doc["releases"], [])


class TestAboutPayload(unittest.TestCase):
    def test_payload_fields(self):
        data = about.about_payload()
        self.assertTrue(data["ok"])
        self.assertEqual(data["app"], {"name": C.APP_NAME, "version": C.APP_VERSION})
        self.assertIn("感谢", data["thanks"])
        self.assertTrue(data["changelog"])
        self.assertEqual(data["changelog_file"], str(about.CHANGELOG_FILE))

    def test_credits_lists(self):
        data = about.about_payload()
        self.assertGreaterEqual(len(data["used_projects"]), 8)
        self.assertGreaterEqual(len(data["referenced_projects"]), 8)
        for item in data["used_projects"] + data["referenced_projects"]:
            self.assertTrue(item["name"])
            self.assertTrue(item["role"])
            self.assertTrue(item["desc"])
        used_names = " ".join(p["name"] for p in data["used_projects"])
        ref_names = " ".join(p["name"] for p in data["referenced_projects"])
        for needle in ("WebView2", "NVAPI", "NVML", "FanControl", "SignalRGB", "iGameCenter"):
            self.assertIn(needle, used_names)
        for needle in ("OpenRGB", "OpenPyAURA", "GccLite", "Mushkin", "DeetsRGB", "OpenRazer"):
            self.assertIn(needle, ref_names)
        thanks = data["thanks"]
        for needle in ("OpenRGB", "OpenPyAURA", "FanControl", "WebView2"):
            self.assertIn(needle, thanks)

    def test_bridge_about_payload(self):
        from devices.ui.web_bridge import WebBridgeServer
        server = WebBridgeServer(None, None)
        data = server.about_payload()
        self.assertTrue(data["ok"])
        self.assertEqual(data["app"]["version"], C.APP_VERSION)
        self.assertTrue(data["releases"])


class TestAboutWebUI(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "devices" / "ui" / "webui" / "index.html").read_text(encoding="utf-8")
        self.bridge = (ROOT / "devices" / "ui" / "web_bridge.py").read_text(encoding="utf-8")

    def test_nav_and_view_markup(self):
        for needle in (
            'data-view="about"',
            'id="view-about"',
            'id="about-version"',
            'id="about-name"',
            'id="about-used"',
            'id="about-referenced"',
            'id="about-thanks"',
            'id="about-changelog"',
            'id="about-changelog-file"',
            'id="sf-version"',
            "使用与依赖的代码项目",
            "借鉴与参考的代码项目",
            "致谢",
            "更新日志",
        ):
            self.assertIn(needle, self.html)

    def test_version_rule_cards_not_rendered(self):
        for needle in ('id="about-rules"', 'class="about-rule"', "data.version_rules"):
            self.assertNotIn(needle, self.html)
        self.assertNotIn("版本号按下方规则自动递增", self.html)
        for needle in ("about-meta", "版本号规则见 CHANGELOG.md"):
            self.assertNotIn(needle, self.html)

    def test_about_scripts_and_api(self):
        for needle in ("function renderAbout()", "function loadAbout(", "/api/about",
                       "if(b.dataset.view==='about') loadAbout();"):
            self.assertIn(needle, self.html)
        self.assertIn('path == "/api/about"', self.bridge)
        self.assertIn("about.about_payload()", self.bridge)

    def test_sidebar_version_binding(self):
        self.assertIn("$('sf-version').textContent='v'", self.html)
        self.assertNotRegex(self.html, r'APP_VERSION = "1\.0\.0"')

    def test_about_script_balanced_backticks(self):
        script = re.search(r"<script>(.*)</script>", self.html, re.S).group(1)
        section = script[script.index("/* ---- 关于页 ---- */"):script.index("/* ---- 导航 ---- */")]
        self.assertEqual(section.count("`") % 2, 0)


if __name__ == "__main__":
    unittest.main()
