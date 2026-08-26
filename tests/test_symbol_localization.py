from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from issuepilot.eval.symbol_localization import (
    gold_edited_symbols,
    parse_old_ranges,
    symbol_located,
)

PRE_PATCH = '''\
class Config:
    def from_pyfile(self, name):
        with open(name) as fh:
            return fh.read()


def quote(string, safe="/"):
    return string
'''

GOLD_PATCH = '''\
diff --git a/mod.py b/mod.py
--- a/mod.py
+++ b/mod.py
@@ -7,2 +7,2 @@ def quote(string, safe="/"):
-def quote(string, safe="/"):
-    return string
+def quote(string, safe="/"):
+    return string.replace("%", "%25")
'''

TEST_ONLY_PATCH = '''\
diff --git a/tests/test_mod.py b/tests/test_mod.py
--- a/tests/test_mod.py
+++ b/tests/test_mod.py
@@ -1,1 +1,2 @@
 import mod
+def test_new(): assert True
'''


class SymbolLocalizationTest(unittest.TestCase):
    def test_parse_old_ranges(self) -> None:
        ranges = parse_old_ranges(GOLD_PATCH)
        self.assertEqual(ranges, {"mod.py": [(7, 8)]})

    def test_gold_edited_symbols_maps_to_definition(self) -> None:
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "mod.py").write_text(PRE_PATCH, encoding="utf-8")
            gold = gold_edited_symbols(tmp, GOLD_PATCH)
            self.assertTrue(any(q == "quote" for _f, q, _s, _e in gold))

    def test_test_only_patch_is_not_eligible(self) -> None:
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "tests").mkdir()
            (Path(tmp) / "tests" / "test_mod.py").write_text("import mod\n", encoding="utf-8")
            gold = gold_edited_symbols(tmp, TEST_ONLY_PATCH)
            self.assertEqual(gold, [])

    def test_symbol_located_hit_and_miss(self) -> None:
        gold = [("mod.py", "quote", 7, 8)]
        hit = [{"file": "mod.py", "symbol": "quote", "start_line": 7, "end_line": 8}]
        miss_file = [{"file": "other.py", "symbol": "quote", "start_line": 7, "end_line": 8}]
        miss_line = [{"file": "mod.py", "symbol": "Config", "start_line": 1, "end_line": 4}]
        self.assertTrue(symbol_located(hit, gold))
        self.assertFalse(symbol_located(miss_file, gold))
        self.assertFalse(symbol_located(miss_line, gold))


if __name__ == "__main__":
    unittest.main()
