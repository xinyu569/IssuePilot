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

        with self.assertRaisesRegex(PatchSecurityError, r"\.github/actions"):
            validate_patch_for_publication(
                _patch(".github/actions/setup/action.yml", "old", "new")
            )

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

    def test_blocks_unsafe_source_and_patch_headers(self) -> None:
        unsafe_source = _patch("app.py", "old", "new").replace(
            "diff --git a/app.py b/app.py",
            "diff --git a/../outside.py b/app.py",
        )
        with self.assertRaisesRegex(PatchSecurityError, "Unsafe path"):
            validate_patch_for_publication(unsafe_source)

        unsafe_patch_header = _patch("app.py", "old", "new").replace(
            "--- a/app.py",
            "--- a/../outside.py",
        )
        with self.assertRaisesRegex(PatchSecurityError, "Unsafe path"):
            validate_patch_for_publication(unsafe_patch_header)

    def test_blocks_symlinks_and_executable_mode_changes(self) -> None:
        symlink_patch = (
            "diff --git a/link b/link\n"
            "new file mode 120000\n"
            "--- /dev/null\n"
            "+++ b/link\n"
            "@@ -0,0 +1 @@\n"
            "+../../outside\n"
        )
        with self.assertRaisesRegex(PatchSecurityError, "Symbolic-link"):
            validate_patch_for_publication(symlink_patch)

        executable_patch = _patch("script.sh", "old", "new").replace(
            "--- a/script.sh",
            "new mode 100755\n--- a/script.sh",
        )
        with self.assertRaisesRegex(PatchSecurityError, "Executable"):
            validate_patch_for_publication(executable_patch)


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
