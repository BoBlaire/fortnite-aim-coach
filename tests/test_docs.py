"""Docs and launcher truth (review Batch 6: F31)."""

import re
import tomllib
import unittest
from pathlib import Path

import aimcoach
from aimcoach.config import DEFAULTS, RANGES

ROOT = Path(__file__).resolve().parent.parent


class PythonVersionTests(unittest.TestCase):
    def test_old_python_gets_a_clear_message(self):
        """F31: Python 3.10 has no tomllib; it must say so, not crash with an ImportError."""
        with self.assertRaises(SystemExit) as cm:
            aimcoach.check_python((3, 10, 4))
        self.assertIn("3.11", str(cm.exception))
        self.assertIn("3.10.4", str(cm.exception))
        aimcoach.check_python((3, 11, 0))   # fine

    def test_launcher_never_uses_an_unchecked_python(self):
        cmd = (ROOT / "aim.cmd").read_text(encoding="utf-8")
        self.assertNotIn('set "PYEXE=python"', cmd)        # could be the Store stub
        self.assertNotIn(" -3 -X", cmd)                     # "any Python 3" could be 3.10
        # Milestone 2: the project's .venv (with the capture packages) comes first
        self.assertLess(cmd.index(r".venv\Scripts\python.exe"), cmd.index("Python313"))


class ConfigFileTests(unittest.TestCase):
    def test_config_toml_lists_every_setting_with_its_default(self):
        cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
        for section, keys in DEFAULTS.items():
            self.assertIn(section, cfg, section)
            for key, default in keys.items():
                self.assertIn(key, cfg[section], f"{section}.{key}")
                self.assertEqual(cfg[section][key], default, f"{section}.{key}")

    def test_numbers_in_comments_are_inside_the_ranges(self):
        """A comment like 'never below 5%' must not promise something the validator refuses."""
        text = (ROOT / "config.toml").read_text(encoding="utf-8")
        section = None
        for line in text.splitlines():
            m = re.match(r"\[(\w+)\]", line)
            if m:
                section = m.group(1)
                continue
            m = re.match(r"(\w+)\s*=\s*([^#]+?)\s*(?:#|$)", line)
            if m and section in RANGES and m.group(1) in RANGES[section]:
                lo, hi = RANGES[section][m.group(1)]
                value = tomllib.loads(f"v = {m.group(2)}")["v"]
                self.assertTrue(lo <= value <= hi, f"{section}.{m.group(1)}")


if __name__ == "__main__":
    unittest.main()
