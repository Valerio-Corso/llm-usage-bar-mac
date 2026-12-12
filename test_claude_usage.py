import gzip
import hashlib
import io
import json
import struct
import tempfile
import unittest
import zlib
from email.utils import formatdate
from pathlib import Path
from unittest.mock import patch

import claude_desktop as desktop
import claude_statusline as statusline
import claude_usage as usage


NOW = 1_800_000_000
ORG = "12345678-1234-5678-abcd-1234567890ab"
REPORT = {"five_hour": {"utilization": 83, "resets_at": NOW + 300},
          "seven_day": {"utilization": 23, "resets_at": NOW + 86400}}


class ClaudeUsageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.feed = self.root / "feed.json"
        for mock in (patch.object(desktop, "DESKTOP", self.root), patch.object(usage, "FEED", self.feed),
                     patch.object(usage.time, "time", return_value=NOW),
                     patch.object(usage, "code_organization", return_value=ORG)):
            mock.start()
            self.addCleanup(mock.stop)
        self.lookup = patch.object(usage, "read_usage")
        self.remote = self.lookup.start()
        self.addCleanup(self.lookup.stop)

    def history(self, age, org=ORG):
        history = {"version": 2, "samples": [{"t": (NOW - age) * 1000, "org": org, "u": {"fh": 79, "sd": 22}}]}
        (self.root / "plan-usage-history.json").write_text(json.dumps(history))

    def cache_report(self, age, query="?via=plan", report=None):
        # Chromium Simple Cache v5 entry: body, body EOF, metadata, key digest, metadata EOF.
        key = f"1/0/https://claude.ai/api/organizations/{ORG}/usage{query}".encode()
        body = gzip.compress(json.dumps(report or REPORT).encode())
        info = b"HTTP/1.1 200 OK\0date:" + formatdate(NOW - age, usegmt=True).encode() + b"\0content-encoding:gzip\0"
        header = struct.pack("<QIIII", desktop.FILE_MAGIC, 5, len(key), 0, 0)
        body_end = struct.pack("<QIIII", desktop.EOF_MAGIC, 1, zlib.crc32(body), 0, 0)
        info_end = struct.pack("<QIIII", desktop.EOF_MAGIC, 3, zlib.crc32(info), len(info), 0)
        folder = self.root / "Cache" / "Cache_Data"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (hashlib.sha1(key).digest()[:8][::-1].hex() + "_0")
        path.write_bytes(header + key + body + body_end + info + hashlib.sha256(key).digest() + info_end)
        return path

    def test_desktop_retrieval_during_cooldown(self):
        self.history(300)
        self.cache_report(25, "")
        self.cache_report(50)
        result = usage.current_usage({"blockedUntil": NOW + 120})
        self.assertEqual((result["source"], result["fetchedAt"]), ("Claude Desktop", NOW - 25))
        self.assertEqual(result["limits"]["claude"]["primary"]["usedPercent"], 83)
        self.assertEqual(result["limits"]["claude"]["secondary"]["resetsAt"], NOW + 86400)
        self.remote.assert_not_called()

    def test_current_desktop_queries_supersede_stale_plan_report(self):
        self.history(86400)
        self.cache_report(3600)
        for query in ("?via=plan&pace=1", "?cedar_ember=1&skip_spend=1"):
            with self.subTest(query=query):
                path = self.cache_report(10, query)
                result = usage.current_usage({})
                self.assertEqual((result["source"], result["fetchedAt"]), ("Claude Desktop", NOW - 10))
                self.remote.assert_not_called()
                path.unlink()

    def test_corrupt_entry_falls_back_to_history_without_guessing_resets(self):
        self.history(60)
        path = self.cache_report(10)
        broken = bytearray(path.read_bytes())
        broken[150] ^= 0xff
        path.write_bytes(broken)
        result = usage.current_usage({})
        self.assertEqual(result["source"], "Claude Desktop history")
        self.assertIsNone(result["limits"]["claude"]["primary"]["resetsAt"])
        self.remote.assert_not_called()

    def test_matching_status_line_can_be_newer_than_desktop(self):
        self.history(100)
        self.cache_report(75)
        self.feed.write_text(json.dumps({"updatedAt": NOW - 10, "organization": ORG,
                                         "five_hour": {"used_percentage": 92, "resets_at": NOW + 120}}))
        result = usage.current_usage({})
        self.assertEqual(result["source"], "Claude Code status line")
        self.assertEqual(result["limits"]["claude"]["primary"]["usedPercent"], 92)
        weekly = result["limits"]["claude"]["secondary"]
        self.assertEqual((weekly["usedPercent"], weekly["fetchedAt"], weekly["source"]), (23, NOW - 75, "Claude Desktop"))
        self.remote.assert_not_called()

    def test_only_unexpired_weekly_reading_survives_a_failed_lookup(self):
        self.history(7200)
        report = {**REPORT, "five_hour": {"utilization": 100, "resets_at": NOW - 1}}
        self.cache_report(1800, report=report)
        self.remote.side_effect = usage.RateLimited(NOW + 600)
        state = {}
        result = usage.current_usage(state)
        self.assertIn("error", result)
        self.assertEqual(result["fetchedAt"], NOW - 1800)
        self.assertIsNone(result["limits"]["claude"]["primary"])
        self.assertEqual(result["limits"]["claude"]["secondary"]["usedPercent"], 23)
        self.assertEqual(state["blockedUntil"], NOW + 600)

    def test_desktop_org_change_excludes_other_cache_feed_network_and_saved_state(self):
        self.history(7200, org="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
        self.cache_report(15)
        self.feed.write_text(json.dumps({"updatedAt": NOW - 5, "organization": ORG,
                                         "five_hour": {"used_percentage": 2}}))
        other = usage.from_report(REPORT, NOW - 5, "Claude Code sign-in", ORG)
        with self.assertRaisesRegex(RuntimeError, "Claude Desktop"):
            usage.current_usage({"last": other})
        self.remote.assert_not_called()

    def test_code_only_network_lookup_and_cached_result(self):
        self.remote.return_value = REPORT
        first = usage.current_usage({})
        again = usage.current_usage({"last": first})
        self.assertEqual(first["source"], "Claude Code sign-in")
        self.assertEqual(again, first)
        self.remote.assert_called_once()

    def test_percentage_only_reading_keeps_reset_and_expires_on_time(self):
        self.cache_report(15, report={**REPORT, "five_hour": {"utilization": 78, "resets_at": NOW + 10}})
        self.history(5)
        result = usage.current_usage({})
        self.assertEqual(result["limits"]["claude"]["primary"]["resetsAt"], NOW + 10)
        with patch.object(usage.time, "time", return_value=NOW + 11):
            result = usage.current_usage({"last": result})
        self.assertIsNone(result["limits"]["claude"]["primary"])
        self.assertEqual(result["limits"]["claude"]["secondary"]["usedPercent"], 22)
        self.remote.assert_not_called()

    def test_decreasing_utilization_does_not_inherit_old_reset(self):
        self.cache_report(15)
        self.history(5)
        result = usage.current_usage({})
        self.assertIsNone(result["limits"]["claude"]["primary"]["resetsAt"])

    def test_redraw_keeps_original_feed_time_and_uses_producing_profile(self):
        profile = self.root / "alternate"
        profile.mkdir()
        (profile / ".claude.json").write_text(json.dumps({"oauthAccount": {"organizationUuid": ORG}}))
        payload = json.dumps({"rate_limits": {"five_hour": {"used_percentage": 85, "resets_at": NOW + 300}}})
        with patch.dict(statusline.os.environ, {"CLAUDE_CONFIG_DIR": str(profile)}), \
                patch.object(statusline, "FEED", self.feed), patch("sys.stdout", new_callable=io.StringIO):
            for timestamp in (NOW, NOW + 30):
                with patch("sys.stdin", io.StringIO(payload)), patch.object(statusline.time, "time", return_value=timestamp):
                    statusline.main()
        feed = json.loads(self.feed.read_bytes())
        self.assertEqual((feed["updatedAt"], feed["organization"]), (NOW, ORG))


if __name__ == "__main__":
    unittest.main()
