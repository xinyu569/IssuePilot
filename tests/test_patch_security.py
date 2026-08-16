from __future__ import annotations

import unittest

from issuepilot.core.patch_security import PatchSecurityError, patch_sha256, validate_patch_for_publication


class PatchSecurityTest(unittest.TestCase):
    def test_accepts_source_patch_and_returns_changed_files(self) -> None:
        patch = _patch("app.py", "return 41", "return 42")

        changed_files = validate_patch_for_publication(patch)

        self.assertEqual(changed_files, ["app.py"])
        self.assertEqual(len(patch_sha256(patch)), 64)

    def test_blocks_workflow_modification(self) -> None:
        patch = _patch(".github/workflows/ci.yml", "pytest", "pytest -q")

        with self.assertRaisesRegex(PatchSecurityError, r"\.github/workflows"):
            validate_patch_for_publication(patch)

    def test_blocks_secrets_without_exposing_secret_in_error(self) -> None:
        secret = "sk-proj-abcdefghijklmnopqrstuvwxyz123456"
        patch = _patch("config.py", "API_KEY = ''", f"API_KEY = '{secret}'")

        with self.assertRaises(PatchSecurityError) as caught:
            validate_patch_for_publication(patch)

        self.assertNotIn(secret, str(caught.exception))
        self.assertTrue(caught.exception.findings)
        self.assertEqual(caught.exception.findings[0].rule, "openai-key")

    def test_scans_only_added_lines(self) -> None:
        removed_secret = "ghp_abcdefghijklmnopqrstuvwxyz1234567890AB"
        patch = _patch("config.py", f"TOKEN = '{removed_secret}'", "TOKEN = os.environ['TOKEN']")

        self.assertEqual(validate_patch_for_publication(patch), ["config.py"])

    def test_blocks_parent_traversal_and_binary_patch(self) -> None:
        with self.assertRaisesRegex(PatchSecurityError, "Unsafe path"):
            validate_patch_for_publication(_patch("../outside.py", "old", "new"))
        with self.assertRaisesRegex(PatchSecurityError, "Binary patches"):
            validate_patch_for_publication(
                "diff --git a/image.png b/image.png\nBinary files a/image.png and b/image.png differ\n"
            )


def _patch(path: str, removed: str, added: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        "@@ -1 +1 @@\n"
        f"-{removed}\n"
        f"+{added}\n"
    )


if __name__ == "__main__":
    unittest.main()
