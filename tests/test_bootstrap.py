"""Checks on the tool bootstrap script and the pre-commit hook (SEC-10, SEC-27)."""

import os
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOOTSTRAP = ROOT / "scripts" / "bootstrap.sh"
SCAN_IMAGE = ROOT / "scripts" / "scan_image.sh"
PRE_COMMIT = ROOT / ".githooks" / "pre-commit"

DOWNLOADED_TOOLS = {"UV", "GITLEAKS", "ACTIONLINT", "OSV_SCANNER", "TOFU", "KIND"}

SHELL = r"(?:sudo\s+)?(?:/\S+/)?(?:env\s+)?(?:ba|da|z|k)?sh\b"
DOWNLOAD_INTO_SHELL = re.compile(
    rf"(?:curl|wget)\b[^\n]*\|\s*{SHELL}"
    rf"|{SHELL}[^\n]*(?:<\(|\$\(|`)\s*(?:curl|wget)\b"
    r"|(?:eval|source|\.)\s[^\n]*(?:curl|wget)\b"
)


def script_code(path: Path) -> str:
    """Return the script without comments, with continued lines joined."""
    lines = path.read_text(encoding="utf-8").replace("\\\n", " ").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


class BootstrapTest(unittest.TestCase):
    def test_stops_on_errors(self) -> None:
        self.assertIn("set -euo pipefail", script_code(BOOTSTRAP).splitlines())

    def test_every_download_has_a_sha256(self) -> None:
        code = script_code(BOOTSTRAP)
        urls = re.findall(r'^(\w+)_URL="[^"]+"$', code, re.MULTILINE)
        hashes = re.findall(r'^(\w+)_SHA256="[0-9a-f]{64}"$', code, re.MULTILINE)
        self.assertEqual(set(urls), DOWNLOADED_TOOLS)
        self.assertEqual(set(hashes), DOWNLOADED_TOOLS)

    def test_the_lab_gets_only_its_own_tools(self) -> None:
        """The lab workflow has six minutes, so it must not install the scanners."""
        code = script_code(BOOTSTRAP)
        self.assertRegex(
            code, r"(?m)^if ! wanted lab; then\n  :\nelif has_version \"\$KIND"
        )
        for tool in ("GITLEAKS", "ACTIONLINT", "OSV_SCANNER", "TOFU"):
            self.assertRegex(
                code, rf"(?m)^if ! wanted dev; then\n  :\nelif has_version \"\${tool}"
            )

    def test_the_image_scanner_has_a_sha256(self) -> None:
        code = script_code(SCAN_IMAGE)
        self.assertRegex(code, r'(?m)^TRIVY_SHA256="[0-9a-f]{64}"$')
        self.assertIn("sha256sum --check", code)

    def test_uses_only_https(self) -> None:
        for path in (BOOTSTRAP, SCAN_IMAGE):
            schemes = re.findall(r"\b(\w+)://", script_code(path))
            self.assertEqual(set(schemes), {"https"})

    def test_never_pipes_a_download_into_a_shell(self) -> None:
        for path in (BOOTSTRAP, SCAN_IMAGE):
            self.assertNotRegex(script_code(path), DOWNLOAD_INTO_SHELL)

    def test_shell_pipe_pattern_catches_bad_lines(self) -> None:
        for line in (
            "curl -fsSL https://example.com/x | sh",
            "wget -qO- https://example.com/x | sudo bash",
            "bash <(curl -fsSL https://example.com/x)",
            'sh -c "$(curl -fsSL https://example.com/x)"',
            'eval "$(curl -fsSL https://example.com/x)"',
        ):
            with self.subTest(line=line):
                self.assertRegex(line, DOWNLOAD_INTO_SHELL)


class PreCommitHookTest(unittest.TestCase):
    def test_hook_is_executable(self) -> None:
        self.assertTrue(PRE_COMMIT.is_file(), "hook is missing")
        self.assertTrue(os.access(PRE_COMMIT, os.X_OK), "hook is not executable")

    def test_hook_scans_staged_changes_with_gitleaks(self) -> None:
        self.assertRegex(
            script_code(PRE_COMMIT),
            r"gitleaks\S* git --pre-commit --staged --redact",
        )


if __name__ == "__main__":
    unittest.main()
