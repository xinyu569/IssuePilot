from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

from issuepilot.core.patch_applier import patch_applier
from issuepilot.core.state import AgentState


class PatchApplierTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.repo = self.tmp_root / "repo"
        self.repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-b", "main"], cwd=self.repo, check=True, capture_output=True)
        (self.repo / "app.py").write_text("def answer():\n    return 41\n", encoding="utf-8")

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_empty_patch_is_classified(self) -> None:
        state = self._state("")

        patch_applier(state)

        self.assertFalse(state.patch_apply_ok)
        self.assertEqual(state.failure_type, "empty_patch")
        self.assertIn("empty patch", state.patch_error_detail)

    def test_invalid_diff_format_is_classified(self) -> None:
        state = self._state("not a diff")

        patch_applier(state)

        self.assertFalse(state.patch_apply_ok)
        self.assertEqual(state.failure_type, "invalid_diff_format")
        self.assertIn("diff --git", state.patch_error_detail)

    def test_apply_check_failed_is_classified(self) -> None:
        patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,2 +1,2 @@
 def answer():
-    return 40
+    return 42
"""
        state = self._state(patch)

        patch_applier(state)

        self.assertFalse(state.patch_apply_ok)
        self.assertEqual(state.failure_type, "apply_check_failed")
        self.assertIn("patch", state.patch_error_detail.lower())

    def test_valid_patch_applies(self) -> None:
        patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,2 +1,2 @@
 def answer():
-    return 41
+    return 42
"""
        state = self._state(patch)

        patch_applier(state)

        self.assertTrue(state.patch_apply_ok)
        self.assertIsNone(state.failure_type)
        self.assertEqual(state.changed_files, ["app.py"])

    def test_corrupt_hunk_count_is_repaired_before_apply(self) -> None:
        patch = """diff --git a/app.py b/app.py
index 1111111..2222222 100644
--- a/app.py
+++ b/app.py
@@ -1,3 +1,3 @@
 def answer():
-    return 41
+    return 42
"""
        state = self._state(patch)

        patch_applier(state)

        self.assertTrue(state.patch_apply_ok)
        self.assertTrue(state.patch_repair_applied)
        self.assertEqual(state.patch_repair_types, ["hunk_count"])
        self.assertIn("@@ -1,2 +1,2 @@", state.patch)
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "def answer():\n    return 42\n")

    def test_repair_can_be_disabled(self) -> None:
        patch = """diff --git a/app.py b/app.py
index 1111111..2222222 100644
--- a/app.py
+++ b/app.py
@@ -1,3 +1,3 @@
 def answer():
-    return 41
+    return 42
"""
        state = self._state(patch)
        state.patch_repair_enabled = False

        patch_applier(state)

        self.assertFalse(state.patch_apply_ok)
        self.assertFalse(state.patch_repair_applied)
        self.assertIn(state.failure_type, {"apply_check_failed", "apply_failed"})

    def test_missing_patch_final_newline_is_repaired_before_apply(self) -> None:
        patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,2 +1,2 @@
 def answer():
-    return 41
+    return 42"""
        state = self._state(patch)

        patch_applier(state)

        self.assertTrue(state.patch_apply_ok)
        self.assertTrue(state.patch_repair_applied)
        self.assertEqual(state.patch_repair_types, ["final_newline"])
        self.assertTrue(state.patch.endswith("\n"))
        self.assertIn("final newline", state.patch_repair_warning or "")

    def test_context_mismatch_uses_unique_deleted_line_fuzzy_apply(self) -> None:
        (self.repo / "robotparser.py").write_text(
            "from urllib.parse import quote\n\n\n"
            "class RuleLine:\n"
            "    def __init__(self, path, allowance):\n"
            "        self.path = quote(path)\n"
            "        self.allowance = allowance\n",
            encoding="utf-8",
        )
        patch = """diff --git a/robotparser.py b/robotparser.py
--- a/robotparser.py
+++ b/robotparser.py
@@ -1,6 +1,6 @@
 from urllib.parse import quote
 
 class RuleLine:
     def __init__(self, path, allowance):
-        self.path = quote(path)
+        self.path = path if path == "*" else quote(path)
         self.allowance = allowance
"""
        state = self._state(patch)

        patch_applier(state)

        self.assertTrue(state.patch_apply_ok)
        self.assertTrue(state.patch_repair_applied)
        self.assertEqual(state.patch_repair_types, ["unique_deleted_line_fuzzy"])
        self.assertEqual(state.changed_files, ["robotparser.py"])
        self.assertIn("unique deleted-line fuzzy matching", state.patch_repair_warning or "")
        self.assertIn(
            'self.path = path if path == "*" else quote(path)',
            (self.repo / "robotparser.py").read_text(encoding="utf-8"),
        )
        self.assertIn("diff --git a/robotparser.py b/robotparser.py", state.patch)

    def test_fuzzy_apply_rejects_non_unique_deleted_lines(self) -> None:
        (self.repo / "app.py").write_text("value = 1\nvalue = 1\n", encoding="utf-8")
        patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1 +1 @@
-value = 1
+value = 2
"""
        state = self._state(patch)

        patch_applier(state)

        self.assertFalse(state.patch_apply_ok)
        self.assertEqual(state.failure_type, "apply_check_failed")
        self.assertNotIn("unique_deleted_line_fuzzy", state.patch_repair_types)
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "value = 1\nvalue = 1\n")

    def test_fuzzy_apply_rejects_missing_files(self) -> None:
        patch = """diff --git a/missing.py b/missing.py
--- a/missing.py
+++ b/missing.py
@@ -1 +1 @@
-value = 1
+value = 2
"""
        state = self._state(patch)

        patch_applier(state)

        self.assertFalse(state.patch_apply_ok)
        self.assertEqual(state.failure_type, "apply_check_failed")
        self.assertNotIn("unique_deleted_line_fuzzy", state.patch_repair_types)

    def test_fuzzy_apply_rejects_add_only_hunks(self) -> None:
        patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,2 +1,3 @@
 def missing():
     return 41
+# comment
"""
        state = self._state(patch)

        patch_applier(state)

        self.assertFalse(state.patch_apply_ok)
        self.assertEqual(state.failure_type, "apply_check_failed")
        self.assertNotIn("unique_deleted_line_fuzzy", state.patch_repair_types)

    def test_fuzzy_apply_rejects_parent_directory_paths(self) -> None:
        patch = """diff --git a/../outside.py b/../outside.py
--- a/../outside.py
+++ b/../outside.py
@@ -1 +1 @@
-value = 1
+value = 2
"""
        state = self._state(patch)

        patch_applier(state)

        self.assertFalse(state.patch_apply_ok)
        self.assertEqual(state.failure_type, "apply_check_failed")
        self.assertNotIn("unique_deleted_line_fuzzy", state.patch_repair_types)

    def _state(self, patch: str) -> AgentState:
        state = AgentState(
            issue_id="patch-test",
            issue_title="patch test",
            issue_body="",
            repo_path=str(self.repo),
        )
        state.patch = patch
        return state


if __name__ == "__main__":
    unittest.main()
