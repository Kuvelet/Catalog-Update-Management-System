"""Exercise the actual import rules using temporary files and no external services."""

import contextlib
import hashlib
import importlib.util
import io
import logging
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch
import zipfile


class ImportRules(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        source = Path(__file__).resolve().parents[1] / "Workflow/Automation/main.py"
        script = root / "main.py"
        shutil.copyfile(source, script)
        settings = {
            "CATALOG_INCOMING": str(root / "incoming"),
            "CATALOG_STAGING": str(root / "staging"),
            "CATALOG_RESULTS": str(root / "results"),
            "CATALOG_REPORT_RECIPIENTS": "review@example.com",
            "CATALOG_OWNER": "owner@example.com",
            "CATALOG_LOGIN_URL": "https://example.invalid",
        }
        for key in ("CATALOG_USERNAME", "CATALOG_PASSWORD", "CATALOG_SIGNATURE"):
            settings[key] = "unused"
        # Allow plain Python to exercise the real archive, state and email-routing code.
        # Do not load Outlook, Playwright, or a private deployment configuration.
        modules = {k: ModuleType(k) for k in (
            "playwright", "playwright.sync_api", "win32com", "win32com.client"
        )}
        modules["playwright.sync_api"].sync_playwright = Mock(side_effect=AssertionError)
        spec = importlib.util.spec_from_file_location("catalog_core", script)
        core = self.core = importlib.util.module_from_spec(spec)
        with (patch.dict(sys.modules, modules), patch.dict(os.environ, settings, clear=True),
              patch.object(logging, "basicConfig"), patch.object(logging.getLogger(), "addHandler")):
            spec.loader.exec_module(core)
        core.logging = Mock()
        core.send_outlook_email = Mock()
        core.time = Mock()
        core.time.time.return_value = 0
        core.time.monotonic.side_effect = range(100)
        core.ZIP_SEARCH_TIMEOUT_SECONDS = 4
        for folder in (core.SOURCE_FOLDER, core.DESTINATION_FOLDER, core.RESULTS_FOLDER):
            folder.mkdir()
        self.feed = core.FILE_CONFIGS[0]
        self.payload = b"ABC"

    def archive(self, label, data, report=None):
        path = self.core.RESULTS_FOLDER / (label + "~Import.zip")
        with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
            archive.writestr(self.feed["file_name"], data)
            if report is not None:
                archive.writestr(self.feed["error_file_name"], report)
        return path

    def find(self):
        return self.core.find_recent_result_zip(
            0, self.feed["file_name"], len(self.payload),
            hashlib.sha256(self.payload).hexdigest(), self.feed["error_file_name"], 4,
        )

    def test_cannot_combine_files_from_two_archives(self):
        matching = self.archive("exact", self.payload)
        self.archive("same-size", b"XYZ", "Header")
        with self.assertRaises(self.core.ErrorReportNotGeneratedError) as raised:
            self.find()
        self.assertEqual(matching, raised.exception.matching_zip_path)

    def test_archive_with_corrupted_report_is_rejected(self):
        path = self.archive("broken", self.payload, b"unique-report")
        path.write_bytes(path.read_bytes().replace(b"unique-report", b"bad-crc-bytes"))
        with self.assertRaises(self.core.ErrorReportNotGeneratedError) as raised:
            self.find()
        self.assertIsNone(raised.exception.matching_zip_path)

    def test_recheck_stability_when_report_arrives_late(self):
        core = self.core
        self.archive("pending", self.payload)
        report = "Header\r\n".encode("utf-16")

        def on_poll(_):
            if core.time.sleep.call_count == 2:
                self.archive("pending", self.payload, report)

        core.time.sleep.side_effect = on_poll
        self.assertEqual(report, self.find()[3])
        self.assertEqual(3, core.time.sleep.call_count)
        self.assertEqual(1, core.count_error_file_rows(report))
        self.assertEqual(0, core.count_error_file_rows(b""))

    def test_processing_errors_are_saved_and_unchanged_files_skipped(self):
        core = self.core
        for feed in core.FILE_CONFIGS:
            feed["source_file"].write_bytes(self.payload)

        def submit(name):
            # Simulate only the browser and external archive producer.
            report = b"Header\r\nIssue\r\n" if name == self.feed["file_name"] else b"Header"
            with zipfile.ZipFile(core.RESULTS_FOLDER / (name + "~Import.zip"), "w") as archive:
                archive.writestr(name, self.payload)
                archive.writestr(name + ".error", report)
            return None, core.time.monotonic()

        core.run_import_catalog_report = Mock(side_effect=submit)
        with contextlib.redirect_stdout(io.StringIO()):
            core.main()
            core.main()
        self.assertEqual(3, core.run_import_catalog_report.call_count)
        first, second = core.send_outlook_email.call_args_list
        self.assertTrue(first.kwargs["subject"].startswith("FAILED - "))
        self.assertEqual(3, len(first.kwargs["attachment_paths"]))
        self.assertEqual("review@example.com", first.kwargs["recipients"])
        self.assertTrue(second.kwargs["subject"].startswith("SUCCESS - "))
        self.assertEqual([], second.kwargs["attachment_paths"])

    def test_timeout_stops_remaining_imports_and_alerts_owner(self):
        core = self.core
        self.feed["source_file"].write_bytes(self.payload)
        self.archive("incomplete", self.payload)
        core.run_import_catalog_report = Mock(return_value=(None, 0))
        with (contextlib.redirect_stdout(io.StringIO()),
              self.assertRaises(core.ErrorReportNotGeneratedError)):
            core.main()
        core.run_import_catalog_report.assert_called_once_with(self.feed["file_name"])
        self.assertEqual({}, core.load_file_state()["source_files"])
        mail = core.send_outlook_email.call_args.kwargs
        self.assertTrue(mail["subject"].startswith("AUTOMATION FAILED - "))
        self.assertEqual("owner@example.com", mail["recipients"])
        self.assertEqual(2, mail["body"].count("NOT RUN"))


if __name__ == "__main__":
    unittest.main()
