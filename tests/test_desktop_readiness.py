"""Receipt logic tests only; no Windows GUI, native build, or device access."""
from contextlib import redirect_stdout
from io import StringIO
import importlib.util
import json
import os
import re
import tempfile
from types import SimpleNamespace
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(os.environ.get("BOOTFORGE_READINESS_SOURCE", Path(__file__).resolve().parents[1]))
SPEC = importlib.util.spec_from_file_location("windows_builder", ROOT / "desktop_suite" / "build_windows_exe.py")
BUILDER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUILDER)


class DesktopReadinessTests(unittest.TestCase):
    def run_builder_fixture(self, headless, gui_result):
        """Exercise real build control flow with isolated fake compiler/self-test subprocesses."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            suite_dir = root / "desktop_suite"
            suite_dir.mkdir()
            (suite_dir / "app_meta.json").write_text(json.dumps(
                {"title": "Boot It Back", "exe_name": "BootItBack", "slug": "boot-it-back"}))
            dist = root / "dist_windows"
            exe = dist / "BootItBack.exe"
            shared_dir = root / "shared"
            fixture_subprocess_calls = []

            def fake_subprocess_run(args, **kwargs):
                fixture_subprocess_calls.append(args)
                if "-m" in args and "PyInstaller" in args:
                    exe.write_bytes(b"fixture-compiled-binary")
                elif "--self-test" in args:
                    out = Path(args[args.index("--self-test-out") + 1])
                    out.write_text(json.dumps({"ok": True, "app": "Boot It Back"}))
                elif args[0] == "taskkill":
                    # Never invoke a real OS process or terminate anything in a fixture.
                    pass
                else:
                    self.fail(f"Unexpected subprocess: {args}")
                return SimpleNamespace(returncode=0)

            with patch.multiple(BUILDER, SUITE_DIR=suite_dir, REPO_DIR=root, DIST_DIR=dist,
                                WORK_DIR=root / "work", SPEC_DIR=root / "spec",
                                SHARED_EXE_DIR=shared_dir), patch.dict(
                os.environ, {"CI": "true" if headless else "false"}
            ), patch.object(BUILDER.subprocess, "run", side_effect=fake_subprocess_run), patch.object(
                BUILDER, "verify_real_gui_window", return_value=gui_result
            ) as verify:
                error = None
                try:
                    with redirect_stdout(StringIO()):
                        BUILDER.build()
                except RuntimeError as exc:
                    error = str(exc)
                self.assertEqual(verify.call_count, 0 if headless else 1)
            data = json.loads((dist / "BootItBack_selftest.json").read_text())
            self.assertTrue(data["ok"])
            return data["gui_window_verified"], error, (shared_dir / exe.name).exists(), fixture_subprocess_calls

    def test_real_builder_headless_receipt_and_copy_gate(self):
        receipt, error, copied, calls = self.run_builder_fixture(True, None)
        self.assertIsNone(error)
        self.assertIs(receipt["opened"], False)
        self.assertEqual(receipt["status"], "skipped_headless_ci")
        self.assertFalse(copied)

    def test_real_builder_wrong_window_rejected_without_copy(self):
        receipt, error, copied, calls = self.run_builder_fixture(False,
            {"opened": True, "title": "Boot It Back — Startup Error", "hwnd": 41})
        self.assertIsNotNone(error)
        self.assertEqual(receipt["status"], "failed")
        self.assertFalse(receipt["opened"])
        self.assertFalse(copied)

    def test_real_builder_verified_window_fixture_copied(self):
        receipt, error, copied, calls = self.run_builder_fixture(False,
            {"opened": True, "title": "Boot It Back", "hwnd": 41})
        self.assertIsNone(error)
        self.assertEqual(receipt["status"], "passed")
        self.assertTrue(receipt["opened"])
        self.assertTrue(copied)
        self.assertFalse(any(args[0] == "taskkill" and "/IM" in args for args in calls),
                         "Builder must not terminate every same-name process")

    def test_headless_is_not_an_opened_window(self):
        with patch.object(BUILDER, "verify_real_gui_window") as verify:
            receipt = BUILDER.gui_verification_receipt(Path("fixture.exe"), "Boot It Back", True)
            verify.assert_not_called()
        self.assertEqual(receipt, {"status": "skipped_headless_ci", "opened": False,
                                   "title": None, "hwnd": None})

    def test_exact_title_positive_fixture(self):
        with patch.object(BUILDER, "verify_real_gui_window",
                          return_value={"opened": True, "title": "Boot It Back", "hwnd": 41}) as verify:
            receipt = BUILDER.gui_verification_receipt(Path("fixture.exe"), "Boot It Back", False)
        verify.assert_called_once_with(Path("fixture.exe"), "Boot It Back")
        self.assertEqual(receipt["status"], "passed")
        self.assertIs(receipt["opened"], True)

    def test_wrong_title_or_invalid_handle_rejected(self):
        for opened, title, hwnd in ((True, "Boot It Back — Startup Error", 41),
                                     (True, "Other window", 41),
                                     (True, "Boot It Back", -1),
                                     (True, "Boot It Back", 0),
                                     (True, "Boot It Back", "41"),
                                     (True, "Boot It Back", True),
                                     (False, "Boot It Back", 41),
                                     ("true", "Boot It Back", 41)):
            with self.subTest(opened=opened, title=title, hwnd=hwnd), patch.object(
                BUILDER, "verify_real_gui_window", return_value={"opened": opened, "title": title, "hwnd": hwnd}
            ):
                receipt = BUILDER.gui_verification_receipt(Path("fixture.exe"), "Boot It Back", False)
                self.assertEqual(receipt["status"], "failed")
                self.assertIs(receipt["opened"], False)

    def test_existing_metadata_unchanged_and_no_stale_ui_version(self):
        metadata = json.loads((ROOT / "desktop_suite" / "app_meta.json").read_text())
        ui = (ROOT / "desktop_suite" / "ui" / "index.html").read_text()
        self.assertEqual(metadata["title"], "Boot It Back")
        self.assertRegex(metadata["version"], r"^\d+\.\d+\.\d+(?:[-+].+)?$")
        self.assertIsNone(re.search(r"<small>\s*v?\d+\.\d+\.\d+", ui),
                          'Do not hardcode a separate release version in the header')
        self.assertIn("Forensic USB R3 Descriptor", ui)


if __name__ == "__main__":
    unittest.main()
