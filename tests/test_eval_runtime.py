from __future__ import annotations

import os
import unittest
from pathlib import Path

from issuepilot.eval import MINI_GLOBAL_CONFIG_DIR, isolate_mini_global_config


class EvalRuntimeTest(unittest.TestCase):
    def test_uses_empty_process_scoped_mini_config_directory(self) -> None:
        resolved = isolate_mini_global_config()

        self.assertEqual(resolved, MINI_GLOBAL_CONFIG_DIR)
        self.assertEqual(os.environ["MSWEA_GLOBAL_CONFIG_DIR"], str(resolved))
        self.assertEqual(resolved.name, str(os.getpid()))
        self.assertEqual(list(Path(resolved).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
