#!/usr/bin/env python3
"""Offline checks for URL discovery and report snapshot integrity."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("report_links", Path(__file__).with_name("report_links.py"))
links = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(links)


class ReportLinksTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bundle = self.root / "repo" / "report"
        self.bundle.mkdir(parents=True)
        self.report = self.bundle / "日本語 report.html"
        self.report.write_text('<img src="images/chart.svg">', encoding="utf-8")
        (self.bundle / "images").mkdir()
        (self.bundle / "images/chart.svg").write_text("<svg/>")
        self.status = {"BackendState": "Running"}
        self.serve = {"TCP": {"443": {"HTTPS": True}}, "Web": {
            "test.example.ts.net:443": {"Handlers": {"/reports/": {"Path": str(self.bundle)}}}}}

    def test_existing_mount_and_url_encoding(self):
        url, reason = links.serve_url(self.report, self.status, self.serve)
        self.assertEqual(url, "https://test.example.ts.net/reports/%E6%97%A5%E6%9C%AC%E8%AA%9E%20report.html")
        self.assertIsNone(reason)

    def test_nondefault_https_port_and_file_mount(self):
        self.serve = {"TCP": {"8443": {"HTTPS": True}}, "Web": {
            "test.example.ts.net:8443": {"Handlers": {"/one": {"Path": str(self.report)}}}}}
        self.assertEqual(links.serve_url(self.report, self.status, self.serve)[0],
                         "https://test.example.ts.net:8443/one")

    def test_index_html_uses_directory_url_to_avoid_serve_redirect(self):
        nested = self.bundle / "nested"
        nested.mkdir()
        index = nested / "index.html"
        index.write_text("<title>Nested report</title>")
        self.assertEqual(links.serve_url(index, self.status, self.serve)[0],
                         "https://test.example.ts.net/reports/nested/")
        alias = links.stage_bundle(index, self.bundle, self.root / "reports")
        self.assertIn('/nested/"', alias.read_text())
        self.assertNotIn("index.html", alias.read_text())

    def test_unavailable_or_public_never_invents_private_url(self):
        cases = [({"BackendState": "Stopped"}, self.serve),
                 (self.status, {**self.serve, "AllowFunnel": {"test.example.ts.net:443": True}}),
                 (self.status, {"TCP": self.serve["TCP"], "Web": {"test.example.ts.net:443": {
                     "Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}),
                 (self.status, {}),
                 (self.status, {**self.serve, "TCP": {}})]
        for status, serve in cases:
            with self.subTest(status=status, serve=serve):
                url, reason = links.serve_url(self.report, status, serve)
                self.assertIsNone(url)
                self.assertTrue(reason)

    def test_missing_binary_and_timeout(self):
        for error in [FileNotFoundError(), subprocess.TimeoutExpired("tailscale", 5)]:
            with patch.object(links.subprocess, "run", side_effect=error):
                value, reason = links.probe(["tailscale", "status", "--json"])
                self.assertIsNone(value)
                self.assertTrue(reason)

    def test_snapshot_preserves_assets_original_and_short_alias(self):
        self.assertEqual(links.bundle_ignore(self.bundle, [".env", ".env.local", self.report.name]),
                         [".env", ".env.local"])
        reports = self.root / "reports"
        alias = links.stage_bundle(self.report, self.bundle, reports)
        self.assertEqual(alias.parent, reports)
        self.assertLess(len(alias.name), 20)
        snapshots = list((reports / "bundles").iterdir())
        self.assertEqual(len(snapshots), 1)
        copied = snapshots[0]
        self.assertEqual((copied / self.report.name).read_bytes(), self.report.read_bytes())
        self.assertTrue((copied / "images/chart.svg").is_file())
        self.assertIn("%20report.html", alias.read_text())
        self.assertTrue(self.report.is_file())
        second = links.stage_bundle(self.report, self.bundle, reports)
        self.assertNotEqual(alias, second)

    def test_rejects_recursion_whole_repo_and_symlinks(self):
        with self.assertRaises(ValueError):
            links.stage_bundle(self.report, self.bundle, self.bundle / "reports")
        (self.root / "repo/.git").mkdir()
        with self.assertRaises(ValueError):
            links.stage_bundle(self.report, self.root / "repo", self.root / "reports")
        (self.bundle / "outside").symlink_to(self.root)
        with self.assertRaises(ValueError):
            links.stage_bundle(self.report, self.bundle, self.root / "reports")
        self.assertEqual(list((self.root / "reports/bundles").iterdir()), [])

    def test_local_full_path_survives_url_failure(self):
        result = links.describe(self.report, self.report, None, None, "not installed")
        self.assertEqual(result["local_path"], str(self.report))
        self.assertIn(str(self.report), result["markdown"])
        self.assertIsNone(result["tailscale_url"])


if __name__ == "__main__":
    unittest.main()
