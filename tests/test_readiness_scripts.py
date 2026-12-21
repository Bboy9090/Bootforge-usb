"""Subprocess regression fixtures for diagnostic gate status, not Rust/hardware tests."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(os.environ.get("BOOTFORGE_READINESS_SOURCE", Path(__file__).resolve().parents[1]))
CARGO_FIXTURE = r"""#!/bin/bash
case "$1" in
    --version)
        [ "${FIXTURE_CASE}" != cargo_bad ] || exit 7
        echo 'cargo 1.93.0'
        ;;
    test)
        if [ "${FIXTURE_CASE}" = bad_tests ]; then exit 4; fi
        if [ "${FIXTURE_CASE}" = empty_tests ]; then
            echo 'test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out'
        elif [ "${FIXTURE_CASE}" = stderr_tests ]; then
            echo 'test result: ok. 4 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out' >&2
        else
            echo 'test result: ok. 4 passed; 0 failed; 1 ignored; 0 measured; 0 filtered out'
        fi
        ;;
    run)
        case "${FIXTURE_CASE}" in
            bad_cli) echo 'USB scan command failed' >&2; exit 8 ;;
            stderr_cli) echo 'USB Device usage bootforge --help' >&2; exit 0 ;;
            help_only) echo 'Usage: USB Device' ; exit 0 ;;
            empty_usb) echo 'No USB devices found.' ; exit 0 ;;
            partial_usb) echo 'USB Devices Found:' ; exit 0 ;;
        esac
        if [[ " $* " == *" --help "* ]]; then
            printf '%s\n' 'bootforge-cli - USB device detection tool' 'USAGE:' '    bootforge-cli [OPTIONS]' '    --json                  Output in JSON format'
        else
            printf '%s\n' 'USB Devices Found:' 'Bus 001 Device 002 ID 1234:5678'
        fi
        ;;
    build|fmt|clippy) exit 0 ;;
    *) printf 'Unexpected cargo fixture invocation: %s\n' "$*" >&2; exit 93 ;;
esac
"""

RUST_FIXTURE = r"""#!/bin/bash
[ "${FIXTURE_CASE}" != rust_bad ] || exit 7
echo 'rustc 1.93.0'
"""
PKG_FIXTURE = r"""#!/bin/bash
if [ "${FIXTURE_CASE}" = libusb_unknown ]; then exit 1; fi
case "$1" in --exists) exit 0 ;; --modversion) echo '1.0.29';; *) exit 1;; esac
"""


class ReadinessScriptTests(unittest.TestCase):
    def run_gate(self, gate="healthcheck", case="good", examples=True):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / "scripts"
            scripts.mkdir()
            for name in ("healthcheck.sh", "smoke-test.sh", "readiness_helpers.sh"):
                source = SOURCE / "scripts" / name
                if source.is_file():
                    shutil.copyfile(source, scripts / name)
            bin_dir = root / "fixture-bin"
            bin_dir.mkdir()
            fixtures = {"cargo": CARGO_FIXTURE, "rustc": RUST_FIXTURE, "pkg-config": PKG_FIXTURE}
            if case == "strings_fail":
                fixtures["strings"] = "#!/bin/bash\nexit 3\n"
            elif case == "strings_empty":
                fixtures["strings"] = "#!/bin/bash\nexit 0\n"
            for name, content in fixtures.items():
                target = bin_dir / name
                target.write_text(content)
                target.chmod(0o755)
            binary = root / "target" / "debug" / ("bootforge-cli.exe" if case == "windows_exe" else "bootforge-cli")
            binary.parent.mkdir(parents=True)
            if case != "binary_missing":
                # Ordinary test fixture file: not an executable or physical device.
                binary.write_text("fixture string\n" if case != "strings_match" else
                                  "write_control\n" + "fixture line\n" * 120_000)
            if examples:
                example = root / "libbootforge" / "examples" / "fixture.rs"
                example.parent.mkdir(parents=True)
                example.write_text("// isolated fixture")
            env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
                       FIXTURE_CASE=case)
            env.pop("CARGO_TARGET_DIR", None)
            return subprocess.run(
                ["bash", str(scripts / (gate + ".sh"))],
                cwd=root, env=env, capture_output=True, text=True, timeout=20, check=False,
            )

    def assert_gate(self, expected, *args, excerpt=None, **kwargs):
        result = self.run_gate(*args, **kwargs)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        if excerpt:
            self.assertIn(excerpt, result.stdout)
        self.assertNotIn("ready for deployment", result.stdout)
        self.assertNotIn("ready for use", result.stdout)
        return result

    def test_health_positive_scoped(self):
        self.assert_gate(0, excerpt="Independent hardware and read-only safety verification remain required.")

    def test_smoke_positive_scoped(self):
        self.assert_gate(0, "smoke-test", excerpt="Automated smoke tests passed.")

    def test_empty_scan_unverified(self):
        self.assert_gate(2, case="empty_usb", excerpt="physical-device detection not established")

    def test_stderr_not_a_device_report(self):
        self.assert_gate(1, case="stderr_cli", excerpt="unexpected or incomplete stdout")

    def test_help_keyword_not_a_device_report(self):
        self.assert_gate(1, case="help_only", excerpt="unexpected or incomplete stdout")

    def test_header_without_device_not_a_report(self):
        self.assert_gate(1, case="partial_usb", excerpt="unexpected or incomplete stdout")

    def test_cli_failure(self):
        self.assert_gate(1, case="bad_cli", excerpt="USB scan command failed")

    def test_rust_version_failure(self):
        self.assert_gate(1, case="rust_bad", excerpt="Rust compiler unavailable")

    def test_cargo_version_failure(self):
        self.assert_gate(1, case="cargo_bad", excerpt="Cargo unavailable")

    def test_missing_libusb_unverified(self):
        self.assert_gate(2, case="libusb_unknown", excerpt="UNVERIFIED")

    def test_binary_missing(self):
        self.assert_gate(1, case="binary_missing", excerpt="binary unavailable")

    def test_windows_binary_name(self):
        self.assert_gate(0, case="windows_exe", excerpt="heuristic only")

    def test_failed_strings_not_a_pass(self):
        self.assert_gate(1, case="strings_fail", excerpt="Binary string extraction failed")

    def test_empty_strings_not_a_pass(self):
        self.assert_gate(1, case="strings_empty", excerpt="Binary string extraction failed")

    def test_large_strings_match_is_unverified(self):
        self.assert_gate(2, case="strings_match", excerpt="manual review required")

    def test_zero_tests_are_not_passes(self):
        for gate in ("healthcheck", "smoke-test"):
            with self.subTest(gate=gate):
                self.assert_gate(1, gate, case="empty_tests")

    def test_stderr_only_test_summary_rejected(self):
        for gate in ("healthcheck", "smoke-test"):
            with self.subTest(gate=gate):
                self.assert_gate(1, gate, case="stderr_tests")

    def test_failed_tests_are_not_passes(self):
        for gate in ("healthcheck", "smoke-test"):
            with self.subTest(gate=gate):
                self.assert_gate(1, gate, case="bad_tests")

    def test_missing_examples_unverified(self):
        self.assert_gate(2, "smoke-test", examples=False, excerpt="example build coverage not established")

    def test_smoke_rejects_stderr_help(self):
        self.assert_gate(1, "smoke-test", case="stderr_cli", excerpt="unexpected help")

    def test_smoke_rejects_help_keyword(self):
        self.assert_gate(1, "smoke-test", case="help_only", excerpt="unexpected help")


if __name__ == "__main__":
    unittest.main()
