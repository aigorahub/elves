"""The local catalog command is bounded without invoking Codex."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from cobbler_runtime import codex_catalog


@unittest.skipUnless(os.name == "posix", "Elves runtime requires POSIX or WSL2")
class CatalogReaderTests(unittest.TestCase):
    def run_python(self, code):
        return codex_catalog.read_bounded_command_output([sys.executable, "-c", code])

    def test_deadline_applies_while_waiting_for_stdout_eof(self):
        with patch.object(codex_catalog, "CODEX_CATALOG_TIMEOUT_SECONDS", 0.2):
            with self.assertRaises(subprocess.TimeoutExpired):
                self.run_python("import time; print('prefix', flush=True); time.sleep(0.8)")

    def test_probe_reports_timeout_without_inventing_a_catalog(self):
        def delayed_output(_argv):
            return self.run_python("import time; time.sleep(0.8)")

        with patch.object(codex_catalog, "CODEX_CATALOG_TIMEOUT_SECONDS", 0.2):
            result = codex_catalog.probe_codex_model_catalog(
                executable=sys.executable, reader=delayed_output, env={}
            )
        self.assertFalse(result.available)
        self.assertEqual(result.reason, "catalog_command_failed")

    def test_output_bound_preserves_exact_limit_and_rejects_next_byte(self):
        with patch.object(codex_catalog, "CODEX_CATALOG_MAX_BYTES", 4):
            self.assertEqual(self.run_python("print('1234', end='')"), (0, "1234"))
            self.assertEqual(self.run_python("print('12345', end='')"), (0, ""))

    def test_nonzero_status_and_utf8_replacement_are_preserved(self):
        self.assertEqual(
            self.run_python("import os, sys; os.write(1, bytes([255])); sys.exit(7)"),
            (7, "\ufffd"),
        )


if __name__ == "__main__":
    unittest.main()
