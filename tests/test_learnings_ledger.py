"""Tests for the learnings ledger (v2.24 B2)."""

from __future__ import annotations

import fcntl
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from cobbler_runtime import learnings_ledger as ll  # noqa: E402

SAMPLE = """# Project Learnings

> Intro blockquote kept verbatim.

---

## Digest

<!-- elves:learnings-digest:begin -->
<!-- elves:learnings-digest:end -->

## Repo Conventions

- [L1] [2026-08-01] Use the atomic-replace idiom for state files. (evidence: commit abc)

## Known Traps

- [2026-07-16] Never read suite verdicts through a pipe.

## Retired Learnings

- [L2] [2026-07-01] Old lesson. -> retired because superseded.
"""

LEGACY = """# Project Learnings

---

## Repo Conventions

- [2026-07-29] Freehand lesson without ids.

## Retired Learnings
"""


def _write(tmp: Path, text: str) -> Path:
    path = tmp / "learnings.md"
    path.write_text(text, encoding="utf-8")
    return path


class LedgerParseValidateTests(unittest.TestCase):
    def test_validate_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), SAMPLE)
            report = ll.validate_file(path)
            self.assertTrue(report["parse_ok"])
            self.assertEqual(report["managed_count"], 2)
            self.assertEqual(report["retired_count"], 1)
            self.assertEqual(report["freehand_count"], 1)
            self.assertFalse(report["legacy_mode"])

    def test_duplicate_ids_refuse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            broken = SAMPLE + "\n- [L1] duplicate\n"
            path = _write(Path(tmp), broken)
            before = path.read_bytes()
            with self.assertRaises(ll.LedgerError) as ctx:
                ll.apply_edits(
                    path,
                    [{"action": "update", "id": "L1", "text": "x", "reason": "r"}],
                )
            self.assertEqual(ctx.exception.code, "learnings_duplicate_id")
            self.assertEqual(path.read_bytes(), before)


class LedgerApplyRollbackTests(unittest.TestCase):
    def test_round_trip_restores_byte_identical_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), SAMPLE)
            ll.regenerate_digest_file(path)
            baseline = path.read_bytes()
            ll.apply_edits(
                path,
                [
                    {
                        "action": "create",
                        "category": "Known Traps",
                        "text": "New trap lesson.",
                        "evidence": "execution-log B2",
                        "expect": "fewer trap repeats",
                        "reason": "recurring",
                    }
                ],
                run_id="test-run",
            )
            self.assertNotEqual(path.read_bytes(), baseline)
            result = ll.rollback_last(path, run_id="test-run")
            self.assertEqual(result["id"], "L3")
            self.assertEqual(path.read_bytes(), baseline)
            rows = [
                json.loads(line)
                for line in ll.history_path(path).read_text().splitlines()
            ]
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1]["rollback_of"], rows[0]["record_id"])
            self.assertIsNone(rows[0]["before"])
            self.assertIn("New trap lesson.", rows[0]["after"]["line"])

    def test_update_and_retire_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), SAMPLE)
            ll.regenerate_digest_file(path)
            baseline = path.read_bytes()
            ll.apply_edits(
                path,
                [{"action": "update", "id": "L1", "text": "[2026-08-01] Refined text.", "reason": "clearer"}],
            )
            self.assertIn("Refined text.", path.read_text())
            ll.rollback_last(path)
            self.assertEqual(path.read_bytes(), baseline)

            ll.apply_edits(
                path,
                [{"action": "retire", "id": "L1", "reason": "obsolete"}],
            )
            text = path.read_text()
            self.assertIn("-> retired because obsolete", text)
            ll.rollback_last(path)
            self.assertEqual(path.read_bytes(), baseline)

    def test_freehand_content_byte_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), SAMPLE)
            ll.apply_edits(
                path,
                [
                    {
                        "action": "create",
                        "category": "Repo Conventions",
                        "text": "Another convention.",
                        "evidence": "commit def",
                        "reason": "new",
                    }
                ],
            )
            text = path.read_text()
            self.assertIn("- [2026-07-16] Never read suite verdicts through a pipe.", text)
            self.assertIn("> Intro blockquote kept verbatim.", text)

    def test_evidence_required_on_create(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), SAMPLE)
            with self.assertRaises(ll.LedgerError) as ctx:
                ll.apply_edits(
                    path,
                    [
                        {
                            "action": "create",
                            "category": "Known Traps",
                            "text": "No evidence.",
                            "reason": "r",
                        }
                    ],
                )
            self.assertEqual(ctx.exception.code, "learnings_evidence_required")

    def test_retire_creates_missing_retired_section(self) -> None:
        """Hand-rolled files without ## Retired Learnings still accept retire."""
        hand_rolled = """# Project Learnings

## Repo Conventions

- [L1] [2026-08-01] A live lesson. (evidence: commit abc)

## Known Traps

- [L3] [2026-08-02] A trap. (evidence: commit def)
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), hand_rolled)
            ll.apply_edits(
                path,
                [{"action": "retire", "id": "L1", "reason": "superseded"}],
            )
            text = path.read_text()
            self.assertIn("## Retired Learnings", text)
            self.assertIn("-> retired because superseded", text)
            self.assertNotIn(
                "- [L1] [2026-08-01] A live lesson. (evidence: commit abc)\n",
                text.split("## Retired Learnings")[0],
            )
            # Sibling managed entry untouched.
            self.assertIn("- [L3] [2026-08-02] A trap. (evidence: commit def)", text)


class LedgerDigestTests(unittest.TestCase):
    def test_digest_bounded_and_marker_scoped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            body = SAMPLE
            path = _write(Path(tmp), body)
            edits = [
                {
                    "action": "create",
                    "category": "Repo Conventions",
                    "text": "Lesson " + ("x" * 200),
                    "evidence": f"commit {n}",
                    "reason": "n",
                }
                for n in range(45)
            ]
            ll.apply_edits(path, edits)
            text = path.read_text()
            begin = text.index(ll.DIGEST_BEGIN)
            end = text.index(ll.DIGEST_END)
            digest = text[begin:end].splitlines()[1:]
            content_lines = [line for line in digest if line.startswith("- ")]
            self.assertLessEqual(len(content_lines), ll.DIGEST_MAX_ENTRIES + 1)
            for line in content_lines[:-1]:
                self.assertLessEqual(len(line), ll.DIGEST_MAX_LINE_CHARS)
            self.assertIn("more active learnings", content_lines[-1])

    def test_digest_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), SAMPLE)
            ll.regenerate_digest_file(path)
            first = path.read_bytes()
            ll.regenerate_digest_file(path)
            self.assertEqual(path.read_bytes(), first)


class LedgerDigestPlacementTests(unittest.TestCase):
    def test_digest_without_separator_lands_before_first_section(self) -> None:
        # aigorahub/elves#249 item 2: no `---` in the file — digest goes after
        # the intro block, before the first `##` section, not at EOF.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "learnings.md"
            path.write_text(
                "# Project Learnings\n\nIntro prose.\n\n"
                "## Repo Conventions\n\n- [L1] entry (evidence: e)\n",
                encoding="utf-8",
            )
            ll.regenerate_digest_file(path)
            text = path.read_text()
            self.assertLess(text.index(ll.DIGEST_BEGIN), text.index("## Repo Conventions"))
            self.assertIn("- [L1] entry", text)


class LedgerLegacyTests(unittest.TestCase):
    def test_legacy_validate_ok_and_edits_refuse_with_migrate_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), LEGACY)
            report = ll.validate_file(path)
            self.assertTrue(report["legacy_mode"])
            before = path.read_bytes()
            with self.assertRaises(ll.LedgerError) as ctx:
                ll.apply_edits(
                    path,
                    [{"action": "update", "id": "L1", "text": "x", "reason": "r"}],
                )
            self.assertEqual(ctx.exception.code, "learnings_legacy_mode")
            self.assertIn("migrate", ctx.exception.message)
            self.assertEqual(path.read_bytes(), before)

    def test_migrate_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), LEGACY)
            first = ll.migrate_file(path)
            self.assertEqual(first["assigned"], 1)
            self.assertIn("- [L1] [2026-07-29] Freehand lesson without ids.", path.read_text())
            second = ll.migrate_file(path)
            self.assertEqual(second["assigned"], 0)


class LedgerSafetyTests(unittest.TestCase):
    def test_stale_reference_refuses_after_concurrent_edit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), SAMPLE)
            # Simulate a concurrent freehand edit that removed L1 between the
            # caller reading the file and calling apply: apply re-parses under
            # the lock, so the stale id refuses cleanly.
            path.write_text(path.read_text().replace(
                "- [L1] [2026-08-01] Use the atomic-replace idiom for state files. (evidence: commit abc)\n",
                "",
            ), encoding="utf-8")
            before = path.read_bytes()
            with self.assertRaises(ll.LedgerError) as ctx:
                ll.apply_edits(
                    path,
                    [{"action": "update", "id": "L1", "text": "x", "reason": "r"}],
                )
            self.assertEqual(ctx.exception.code, "learnings_unknown_id")
            self.assertEqual(path.read_bytes(), before)

    def test_record_ids_unique_within_same_millisecond(self) -> None:
        # v2.24 B8 regression: consecutive applies in one millisecond must not
        # share a record_id, or rollback provenance dedup conflates the edits
        # (manifested as [learnings_history_empty] on the second rollback).
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), SAMPLE)
            with mock.patch("cobbler_runtime.learnings_ledger.time.time", return_value=1_000_000.0):
                ll.apply_edits(
                    path,
                    [{"action": "update", "id": "L1", "text": "one", "reason": "r"}],
                )
                ll.apply_edits(
                    path,
                    [{"action": "update", "id": "L1", "text": "two", "reason": "r"}],
                )
                ll.rollback_last(path)
                ll.rollback_last(path)
            rows = [
                json.loads(line)
                for line in ll.history_path(path).read_text().splitlines()
            ]
            ids = [row["record_id"] for row in rows]
            self.assertEqual(len(ids), len(set(ids)), ids)
            self.assertIn("[2026-08-01]", path.read_text())

    def test_history_cap_refuses_loudly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), SAMPLE)
            hist = ll.history_path(path)
            rows = "\n".join(
                json.dumps({"record_id": f"r{i}", "action": "update"})
                for i in range(ll.HISTORY_MAX_RECORDS)
            )
            hist.write_text(rows + "\n", encoding="utf-8")
            before = path.read_bytes()
            with self.assertRaises(ll.LedgerError) as ctx:
                ll.apply_edits(
                    path,
                    [
                        {
                            "action": "create",
                            "category": "Known Traps",
                            "text": "over cap",
                            "evidence": "e",
                            "reason": "r",
                        }
                    ],
                )
            self.assertEqual(ctx.exception.code, "learnings_history_full")
            self.assertEqual(path.read_bytes(), before)


MID_SECTION = """# Project Learnings

---

## Digest

<!-- elves:learnings-digest:begin -->
<!-- elves:learnings-digest:end -->

## Repo Conventions

- [L1] [2026-08-01] First entry. (evidence: a)
- [L2] [2026-08-02] Middle entry. (evidence: b)
- [L3] [2026-08-03] Last entry. (evidence: c)

## Retired Learnings
"""


class LedgerEntryBoundaryTests(unittest.TestCase):
    def test_retiring_a_fenced_update_preserves_the_next_retired_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "## Rules\n- [L1] one\n- [L2] two\n")
            ll.apply_edits(path, [{"action": "update", "id": "L1", "reason": "r",
                                   "text": "lesson\n~~~sh\necho ok\n~~~"}])
            updated = path.read_bytes()
            for item in ("L1", "L2"):
                ll.apply_edits(path, [{"action": "retire", "id": item, "reason": "old"}])
            self.assertEqual(ll.rollback_last(path)["id"], "L2")
            self.assertEqual(ll.rollback_last(path)["id"], "L1")
            self.assertEqual(path.read_bytes(), updated)

    def test_undo_keeps_nested_fences_and_precedes_standalone_examples(self):
        for action in ("update", "retire"):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as tmp:
                original = "## Rules\n- [L1] first\n~~~\nexample\n~~~\n- [L2] second\n"
                path = _write(Path(tmp), original)
                ll.apply_edits(path, [{"action": action, "id": "L1", "reason": "r",
                                       "text": "new\n~~~sh\necho ok\n~~~\nproof"}])
                ll.rollback_last(path)
                self.assertEqual(path.read_text(), original)

    def test_update_and_retire_move_whole_entry_and_restore_original_bytes(self) -> None:
        entry = "- [L1] first\r\n  more\n\r\n\tlast detail"
        prefix = "# Notes\r\n## Rules\r\n"
        suffix = "\r\n\r\nFreehand text.\n- [L2] second\r\n  keep this"
        for action in ("update", "retire"):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as tmp:
                path = _write(Path(tmp), prefix + entry + suffix)
                original = path.read_bytes()
                ll.apply_edits(path, [{"action": action, "id": "L1", "reason": "old",
                                      "text": "changed\n  new detail"}])
                current = path.read_bytes()
                if action == "update":
                    self.assertEqual(current, (prefix + "- [L1] changed\r\n  new detail" + suffix).encode())
                else:
                    active, retired = current.split(b"## Retired Learnings")
                    self.assertTrue(active.startswith((prefix + suffix[2:]).encode()), current)
                    self.assertIn((entry + " -> retired because old").encode(), retired)
                ll.rollback_last(path)
                self.assertEqual(path.read_bytes(), original)

    def test_migration_and_retire_ignore_headings_and_bullets_inside_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), (
                "## Rules\r\n" + ll.DIGEST_BEGIN + "\r\n## Traps\r\n- [2025-01-01] generated\r\n"
                "## Retired Learnings\r\n" + ll.DIGEST_END +
                "\r\n- [2026-01-01] actual\r\n  proof\r\n## Other\r\nunchanged"))
            self.assertEqual(ll.migrate_file(path)["assigned"], 1)
            self.assertIn(b"- [L1] [2026-01-01] actual\r\n  proof\r\n## Other", path.read_bytes())
            self.assertNotIn(b"generated", path.read_bytes())
            baseline = path.read_bytes()
            path.write_bytes(baseline.replace(ll.DIGEST_END.encode(),
                                              b"## Retired Learnings\r\n" + ll.DIGEST_END.encode()))
            ll.apply_edits(path, [{"action": "retire", "id": "L1", "reason": "done"}])
            self.assertIn(b"unchanged\r\n\r\n## Retired Learnings\r\n", path.read_bytes())
            ll.rollback_last(path)
            self.assertEqual(path.read_bytes(), baseline)

    def test_retired_entry_cannot_be_restored_inside_a_new_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "## Rules\n\n- [L1] first\n  proof\n- [L2] next\n## Retired Learnings\n")
            ll.apply_edits(path, [{"action": "retire", "id": "L1", "reason": "old"}])
            digest = ll.DIGEST_BEGIN + "\n" + ll.DIGEST_END + "\n"
            path.write_text(path.read_text().replace("## Rules\n", "## Rules\n" + digest))
            ll.rollback_last(path)
            self.assertIn("- [L1] first\n  proof\n", path.read_text().split(ll.DIGEST_END)[1])
            self.assertEqual(ll.validate_file(path)["managed_count"], 2)

    def test_retire_from_unterminated_eof_to_earlier_section_keeps_separator(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "## Retired Learnings\r\n\r\n## Rules\r\n\r\n- [L1] last\r\n  detail")
            before = path.read_bytes()
            ll.apply_edits(path, [{"action": "retire", "id": "L1", "reason": "old"}])
            retired = path.read_bytes()
            ll.rollback_last(path)
            self.assertEqual(path.read_bytes(), before)
            self.assertTrue(retired.endswith(b"## Rules\r\n\r\n"))

    def test_fenced_examples_are_neither_learnings_nor_migration_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            example = ("~~~~markdown\n- [2025-01-01] example\n## Retired Learnings\n~~~~\n")
            actual = "- [2025-01-01] actual\n  proof\n"
            path = _write(Path(tmp), "## Rules\n" + example + actual)
            ll.migrate_file(path)
            ll.regenerate_digest_file(path)
            self.assertIn(example + "- [L1] " + actual[2:], path.read_text())
            self.assertNotIn("example", path.read_text().split(ll.DIGEST_END)[0])
            template = (REPO_ROOT / "references/learnings-template.md").read_text()
            path.write_text(template + "\n## Rules\n- [L3] actual\n")
            self.assertEqual(ll.validate_file(path)["managed_count"], 1)

    def test_rollback_refuses_a_changed_continuation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "## Rules\n- [L1] initial\n")
            ll.apply_edits(path, [{"action": "update", "id": "L1", "text": "new", "reason": "r"}])
            path.write_bytes(path.read_bytes() + b"  later proof\n")
            before = path.read_bytes()
            with self.assertRaises(ll.LedgerError) as error:
                ll.rollback_last(path)
            self.assertEqual(error.exception.code, "learnings_rollback_conflict")
            self.assertEqual(path.read_bytes(), before)


class LedgerRecoveryTests(unittest.TestCase):
    def interrupt_after_replace(self, destination, operation):
        replace = os.replace

        def interrupt(src, dst, *args, **kwargs):
            replace(src, dst, *args, **kwargs)
            if Path(dst) == destination:
                raise InterruptedError("stopped after replace")

        with mock.patch.object(os, "replace", interrupt), self.assertRaises(InterruptedError):
            operation()

    def test_rollback_retry_after_another_edit_keeps_the_new_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "## Rules\n- [L1] start\n")
            edit = {"action": "update", "id": "L1", "text": "first", "reason": "r"}
            ll.apply_edits(path, [edit], run_id="A")
            target = json.loads(ll.history_path(path).read_text())["record_id"]
            self.interrupt_after_replace(path, lambda: ll.rollback_last(path, run_id="A"))
            ll.apply_edits(path, [dict(edit, text="second")], run_id="B")
            history = ll.history_path(path).read_bytes()
            result = ll.rollback_last(path, run_id="A")
            self.assertEqual(result["rolled_back"], target)
            self.assertEqual(path.read_text(), "## Rules\n- [L1] second\n")
            self.assertEqual(ll.history_path(path).read_bytes(), history)
            ll.rollback_last(path, run_id="B")
            self.assertEqual(path.read_text(), "## Rules\n- [L1] start\n")

    def test_lost_rollback_reply_does_not_undo_a_later_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "## Rules\n- [L1] start\n")
            edit = {"action": "update", "id": "L1", "text": "first", "reason": "r"}
            ll.apply_edits(path, [edit], run_id="A")
            first = ll.rollback_last(path, run_id="undo-A")
            ll.apply_edits(path, [dict(edit, text="second")], run_id="B")
            for _ in range(2):
                self.assertEqual(ll.rollback_last(path, run_id="undo-A"), first)
                self.assertEqual(path.read_text(), "## Rules\n- [L1] second\n")
            ll.rollback_last(path, run_id="undo-B")
            self.assertEqual(path.read_text(), "## Rules\n- [L1] start\n")

    def test_alternate_spelling_cannot_overwrite_an_interrupted_create(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notes.md"
            path.write_text("## Rules\n")
            alternate = path.with_name("Notes.md")
            if not alternate.exists():
                self.skipTest("Requires a case-insensitive filesystem")
            edits = [{"action": "create", "category": "Rules", "text": "one", "evidence": "a"}]
            self.interrupt_after_replace(path, lambda: ll.apply_edits(path, edits, run_id="A"))
            ll.apply_edits(alternate, [dict(edits[0], text="two")], run_id="B")
            self.assertEqual(ll.apply_edits(path, edits, run_id="A")["ids"], ["L1"])
            self.assertEqual(ll.validate_file(path)["history_records"], 2)
            ll.rollback_last(alternate)
            self.assertNotIn("[L2]", path.read_text())

    def test_digest_cannot_consume_interrupted_create_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "## Rules\n")
            edits = [{"action": "create", "category": "Rules", "text": "one", "evidence": "a"}]
            self.interrupt_after_replace(path, lambda: ll.apply_edits(path, edits, run_id="A"))
            ll.regenerate_digest_file(path)
            installed = path.read_bytes()
            self.assertEqual(ll.apply_edits(path, edits, run_id="A")["ids"], ["L1"])
            self.assertEqual(path.read_bytes(), installed)
            self.assertEqual(ll.validate_file(path)["history_records"], 1)

    def test_same_stem_files_restore_their_own_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = [Path(tmp) / name for name in ("notes.md", "notes.markdown")]
            for path in files:
                path.write_text(f"## Rules\n- [L1] {path.name}\n")
                ll.apply_edits(path, [{"action": "update", "id": "L1", "text": "same", "reason": "r"}])
            for path in files:
                ll.rollback_last(path)
                self.assertEqual(path.read_text(), f"## Rules\n- [L1] {path.name}\n")

    def test_other_extension_cannot_replace_history_during_append(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, second = Path(tmp) / "notes.md", Path(tmp) / "notes.txt"
            for path in (first, second):
                path.write_text("## Rules\n- [L1] original\n")
            edits = [{"action": "update", "id": "L1", "text": "new", "reason": "r"}]
            replace, flock = os.replace, fcntl.flock

            def interleave(src, dst):
                if Path(dst) == ll.history_path(first):
                    # Attempt the second real file lock without waiting on our own writer.
                    with mock.patch.object(os, "replace", replace), mock.patch.object(
                            fcntl, "flock", lambda fd, op: flock(fd, op | fcntl.LOCK_NB)):
                        try:
                            ll.apply_edits(second, edits)
                        except BlockingIOError:
                            pass
                replace(src, dst)

            with mock.patch.object(os, "replace", interleave):
                ll.apply_edits(first, edits)
            if "original" in second.read_text():
                ll.apply_edits(second, edits)
            for path in (first, second):
                ll.rollback_last(path)
                self.assertIn("original", path.read_text())

    def test_apply_retry_after_text_replace_does_not_create_twice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), SAMPLE)
            edits = [{"action": "create", "category": "Known Traps", "text": "one", "evidence": "a"},
                     {"action": "create", "category": "Known Traps", "text": "two", "evidence": "b"}]
            self.interrupt_after_replace(path, lambda: ll.apply_edits(path, edits))
            installed = path.read_bytes()
            self.assertFalse(ll.history_path(path).exists())
            self.assertEqual(ll.apply_edits(path, edits)["ids"], ["L3", "L4"])
            self.assertEqual(path.read_bytes(), installed)
            rows = [json.loads(line) for line in ll.history_path(path).read_text().splitlines()]
            self.assertEqual([row["id"] for row in rows], ["L3", "L4"])
            self.assertEqual(ll.rollback_last(path)["id"], "L4")

    def test_no_phantom_before_install_and_no_duplicate_after_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), SAMPLE)
            edits = [{"action": "create", "category": "Known Traps", "text": "one", "evidence": "a"}]
            replace = os.replace

            def stop_before_text(src, dst):
                if Path(dst) == path:
                    raise InterruptedError
                replace(src, dst)

            with mock.patch.object(os, "replace", stop_before_text), self.assertRaises(InterruptedError):
                ll.apply_edits(path, edits)
            self.assertEqual(path.read_text(), SAMPLE)
            self.assertFalse(ll.history_path(path).exists())
            self.interrupt_after_replace(ll.history_path(path), lambda: ll.apply_edits(path, edits))
            self.assertTrue(ll.validate_file(path)["recovery_pending"])
            saved = ll.history_path(path).read_bytes()
            self.assertEqual(ll.apply_edits(path, edits)["ids"], ["L3"])
            self.assertEqual(ll.history_path(path).read_bytes(), saved)
            self.assertFalse(ll.validate_file(path)["recovery_pending"])

    def test_changed_document_keeps_pending_proof_for_reconciliation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), SAMPLE)
            edits = [{"action": "retire", "id": "L1", "reason": "old"}]
            self.interrupt_after_replace(path, lambda: ll.apply_edits(path, edits))
            installed = path.read_bytes()
            path.write_bytes(installed + b"new data\n")
            with self.assertRaises(ll.LedgerError) as error:
                ll.regenerate_digest_file(path)
            self.assertEqual(error.exception.code, "learnings_recovery_conflict")
            self.assertFalse(ll.history_path(path).exists())
            self.assertEqual(path.read_bytes(), installed + b"new data\n")
            path.write_bytes(installed)
            self.assertEqual(ll.rollback_last(path)["id"], "L1")
            self.assertEqual(ll.validate_file(path)["history_records"], 2)

    def test_legacy_single_line_history_can_still_restore_an_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "## Rules\n- [L1] new\n")
            row = {"schema": 1, "action": "update", "record_id": "h1", "id": "L1",
                   "before": {"line": "- [L1] old", "section": "Rules", "line_index": 1},
                   "after": {"line": "- [L1] new", "section": "Rules"}}
            ll.history_path(path).write_text(json.dumps(row) + "\n")
            self.assertEqual(ll.rollback_last(path)["rolled_back"], "h1")
            self.assertEqual(path.read_bytes(), b"## Rules\n- [L1] old\n")

    def test_retry_interrupted_inverse_keeps_the_earlier_edit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), SAMPLE)
            ll.apply_edits(path, [{"action": "update", "id": "L1", "text": text, "reason": "r"}
                                  for text in ("earlier", "latest")])
            self.interrupt_after_replace(path, lambda: ll.rollback_last(path))
            result = ll.rollback_last(path)
            rows = [json.loads(line) for line in ll.history_path(path).read_text().splitlines()]
            self.assertEqual(result["rolled_back"], rows[1]["record_id"])
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[2]["rollback_of"], rows[1]["record_id"])
            self.assertIn("earlier", path.read_text())

    def test_rollback_selects_edit_that_won_the_file_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), MID_SECTION)
            ll.apply_edits(path, [{"action": "update", "id": "L1", "text": "first", "reason": "r"}])
            expected = path.read_bytes()
            flock = fcntl.flock
            pending = [{"action": "update", "id": "L2", "text": "second", "reason": "r"}]

            def writer_first(fd, operation):
                if pending and operation == fcntl.LOCK_EX:
                    ll.apply_edits(path, [pending.pop()])
                return flock(fd, operation)

            with mock.patch.object(fcntl, "flock", writer_first):
                result = ll.rollback_last(path)
            self.assertEqual(result["id"], "L2")
            self.assertEqual(path.read_bytes(), expected)


class LedgerPositionalRollbackTests(unittest.TestCase):
    """Adversarial-review BLOCKING-1: byte-identity must hold mid-section."""

    def test_mid_section_update_rollback_byte_identical(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), MID_SECTION)
            ll.regenerate_digest_file(path)
            baseline = path.read_bytes()
            ll.apply_edits(
                path,
                [{"action": "update", "id": "L2", "text": "[2026-08-02] Edited middle.", "reason": "r"}],
            )
            ll.rollback_last(path)
            self.assertEqual(path.read_bytes(), baseline)

    def test_mid_section_retire_rollback_byte_identical(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), MID_SECTION)
            ll.regenerate_digest_file(path)
            baseline = path.read_bytes()
            ll.apply_edits(
                path,
                [{"action": "retire", "id": "L2", "reason": "mid retire"}],
            )
            ll.rollback_last(path)
            self.assertEqual(path.read_bytes(), baseline)


class LedgerDriftGuardTests(unittest.TestCase):
    """Round-3 review W1: positional restore must not drift across sections."""

    def test_digest_block_insertion_between_apply_and_rollback(self) -> None:
        # Pure ledger-verb sequence: apply on a digest-less file, then the
        # digest verb inserts its 5-line block near the top, then rollback.
        # The recorded body coordinate now points above/elsewhere — the guard
        # must fall back to section placement, never mis-section the entry.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "learnings.md"
            path.write_text(
                "# Project Learnings\n\n## Alpha Notes\n\n- [L1] alpha (evidence: a)\n\n"
                "## Repo Conventions\n\n- [L2] first (evidence: b)\n- [L3] second (evidence: c)\n\n"
                "## Retired Learnings\n",
                encoding="utf-8",
            )
            ll.apply_edits(
                path,
                [{"action": "update", "id": "L3", "text": "edited", "reason": "r"}],
            )
            ll.regenerate_digest_file(path)
            ll.rollback_last(path)
            doc = ll.parse_text(path.read_text())
            self.assertEqual(doc.entries[3].section, "Repo Conventions")
            self.assertFalse(doc.entries[3].retired)
            self.assertIn("second", doc.entries[3].text)

    def test_first_digest_cannot_split_freehand_continuation_on_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = ("## Rules\n- [2026-01-01] freehand\n  original proof\n"
                        "- [L2] two\n- [L3] three\n- [L4] four\n- [L5] five\n"
                        "- [L1] one\n## Retired Learnings\n")
            path = _write(Path(tmp), original)
            ll.apply_edits(path, [{"action": "retire", "id": "L1", "reason": "old"}])
            ll.regenerate_digest_file(path)
            ll.rollback_last(path)
            self.assertTrue(path.read_text().endswith(original), path.read_text())

    def test_freehand_lines_above_cannot_retire_restored_entry(self) -> None:
        # Freehand insertions above the entry's section between apply and
        # rollback previously shifted the restore into the PREVIOUS section —
        # catastrophically, a Retired section directly above silently retired
        # an active learning. The guard must keep it active in its section.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "learnings.md"
            path.write_text(
                "# Project Learnings\n\n## Retired Learnings\n\n"
                "- [L9] old -> retired because done\n\n"
                "## Repo Conventions\n\n- [L1] keep me (evidence: a)\n",
                encoding="utf-8",
            )
            ll.apply_edits(
                path,
                [{"action": "update", "id": "L1", "text": "keep me edited", "reason": "r"}],
            )
            text = path.read_text()
            path.write_text(
                text.replace(
                    "## Retired Learnings",
                    "Freehand context line one.\nFreehand context line two.\n\n## Retired Learnings",
                ),
                encoding="utf-8",
            )
            ll.rollback_last(path)
            doc = ll.parse_text(path.read_text())
            self.assertEqual(doc.entries[1].section, "Repo Conventions")
            self.assertFalse(doc.entries[1].retired)
            self.assertIn("keep me", doc.entries[1].text)


class LedgerCapBoundaryTests(unittest.TestCase):
    """Adversarial-review WARNING-1: refuse-don't-destroy exact at the caps."""

    def _fill_history(self, path: Path, rows: int) -> None:
        hist = ll.history_path(path)
        body = "".join(
            json.dumps({"record_id": f"pre{i}", "action": "update"}) + "\n"
            for i in range(rows)
        )
        hist.write_text(body, encoding="utf-8")

    def test_new_history_row_must_fit_before_any_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), MID_SECTION)
            before = path.read_bytes()
            edits = [{"action": "update", "id": "L1", "text": "x", "reason": "r" * ll.HISTORY_MAX_BYTES}]
            with self.assertRaises(ll.LedgerError) as ctx:
                ll.apply_edits(path, edits)
            self.assertEqual(ctx.exception.code, "learnings_history_full")
            self.assertEqual(path.read_bytes(), before)
            self.assertFalse(ll.history_path(path).exists())
            ll.apply_edits(path, edits, history_max_bytes=2 * ll.HISTORY_MAX_BYTES)
            self.assertEqual(json.loads(ll.history_path(path).read_bytes())["reason"], edits[0]["reason"])

    def test_batch_over_cap_refuses_with_no_phantom_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), MID_SECTION)
            self._fill_history(path, ll.HISTORY_MAX_RECORDS - 1)
            before_file = path.read_bytes()
            edits = [
                {"action": "update", "id": "L1", "text": "x1", "reason": "r"},
                {"action": "update", "id": "L2", "text": "x2", "reason": "r"},
            ]
            with self.assertRaises(ll.LedgerError) as ctx:
                ll.apply_edits(path, edits)
            self.assertEqual(ctx.exception.code, "learnings_history_full")
            self.assertEqual(path.read_bytes(), before_file)
            rows = ll.history_path(path).read_text().splitlines()
            self.assertEqual(len(rows), ll.HISTORY_MAX_RECORDS - 1)

    def test_rollback_at_cap_refuses_without_rewriting_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), MID_SECTION)
            ll.apply_edits(
                path,
                [{"action": "update", "id": "L1", "text": "changed", "reason": "r"}],
            )
            after_apply = path.read_bytes()
            hist = ll.history_path(path)
            existing = hist.read_text()
            filler = "".join(
                json.dumps({"record_id": f"fill{i}", "action": "update"}) + "\n"
                for i in range(ll.HISTORY_MAX_RECORDS - 1)
            )
            hist.write_text(filler + existing, encoding="utf-8")
            with self.assertRaises(ll.LedgerError) as ctx:
                ll.rollback_last(path)
            self.assertEqual(ctx.exception.code, "learnings_history_full")
            self.assertEqual(path.read_bytes(), after_apply)
            import subprocess
            original = hist.read_bytes()
            result = subprocess.run(
                [sys.executable, str(SCRIPTS / "cobbler_agents.py"), "learnings", "rollback",
                 "--file", str(path), "--history-max-records", str(ll.HISTORY_MAX_RECORDS + 1)],
                capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(hist.read_bytes().startswith(original))
            self.assertEqual(len(hist.read_bytes().splitlines()), ll.HISTORY_MAX_RECORDS + 1)
            self.assertIn(json.loads(existing)["record_id"], hist.read_text().splitlines()[-1])


class LedgerContentionTests(unittest.TestCase):
    """B2-A5: real cross-process flock contention on the history append."""

    def test_concurrent_process_applies_keep_history_coherent(self) -> None:
        import subprocess as sp

        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), MID_SECTION)
            script = (
                "import sys; sys.path.insert(0, sys.argv[3]);"
                "from pathlib import Path;"
                "from cobbler_runtime import learnings_ledger as ll;"
                "ll.apply_edits(Path(sys.argv[1]),"
                "[{'action':'create','category':'Repo Conventions',"
                "'text':'from '+sys.argv[2],'evidence':'e'+sys.argv[2],"
                "'reason':'r'}])"
            )
            procs = [
                sp.Popen(
                    [sys.executable, "-c", script, str(path), tag, str(SCRIPTS)],
                    stdin=sp.DEVNULL,
                    stdout=sp.PIPE,
                    stderr=sp.PIPE,
                )
                for tag in ("alpha", "beta")
            ]
            for proc in procs:
                _, err = proc.communicate(timeout=60)
                self.assertEqual(proc.returncode, 0, err.decode())
            text = path.read_text()
            self.assertIn("from alpha", text)
            self.assertIn("from beta", text)
            rows = [
                json.loads(line)
                for line in ll.history_path(path).read_text().splitlines()
                if line.strip()
            ]
            self.assertEqual(len(rows), 2)
            self.assertEqual(len({row["record_id"] for row in rows}), 2)
            ll.validate_file(path)


if __name__ == "__main__":
    unittest.main()


class LedgerDigestInteriorSectionTests(unittest.TestCase):
    """aigorahub/elves#249: generated digest interiors are not real sections."""

    def test_section_at_ignores_headings_inside_the_digest_block(self) -> None:
        lines = [
            "# Project Learnings",
            "",
            "## Repo Conventions",
            "",
            ll.DIGEST_BEGIN,
            "## Retired Learnings",
            ll.DIGEST_END,
            "",
            "- [L1] entry (evidence: a)",
        ]
        self.assertEqual(ll._section_at(lines, len(lines) - 1), "Repo Conventions")
        # A real heading after the block still wins.
        lines.insert(7, "## Known Traps")
        self.assertEqual(ll._section_at(lines, len(lines) - 1), "Known Traps")

    def test_in_digest_heading_cannot_retire_a_restored_entry(self) -> None:
        # The drift guard trusts a positional restore only when the candidate still
        # lands in the recorded section. An out-of-contract heading written inside
        # the generated digest markers used to satisfy that check while the entry
        # actually landed under Retired Learnings — silently retiring it.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "learnings.md"
            path.write_text(
                "# Project Learnings\n\n> Intro blockquote kept verbatim.\n\n"
                "## Repo Conventions\n\n- [L1] keep me (evidence: a)\n\n"
                "## Retired Learnings\n\n- [L9] old -> retired because done\n",
                encoding="utf-8",
            )
            ll.apply_edits(
                path,
                [{"action": "update", "id": "L1", "text": "keep me edited", "reason": "r"}],
            )
            # Cooperating drift: the recorded body coordinate now lands under
            # Retired Learnings, immediately below a forged in-digest heading
            # naming the entry's recorded section.
            path.write_text(
                "# Project Learnings\n\n## Retired Learnings\n\n"
                f"{ll.DIGEST_BEGIN}\n## Repo Conventions\n{ll.DIGEST_END}\n\n"
                "- [L9] old -> retired because done\n\n"
                "## Repo Conventions\n\n- [L1] keep me edited\n",
                encoding="utf-8",
            )
            ll.rollback_last(path)
            doc = ll.parse_text(path.read_text(encoding="utf-8"))
            restored = doc.entries[1]
            self.assertEqual(restored.section, "Repo Conventions")
            self.assertFalse(restored.retired, path.read_text(encoding="utf-8"))


class LedgerDigestMarkerValidationTests(unittest.TestCase):
    """aigorahub/elves#262: refuse nested or unterminated digest markers."""

    def test_parse_accepts_no_markers_or_one_ordered_pair(self) -> None:
        ll.parse_text("# Project Learnings\n\n## Repo Conventions\n\n- [L1] x (evidence: a)\n")
        ll.parse_text(SAMPLE)

    def test_parse_refuses_unterminated_and_nested_markers(self) -> None:
        unterminated = (
            "# Project Learnings\n\n## Repo Conventions\n\n"
            f"{ll.DIGEST_BEGIN}\n- [L1] x (evidence: a)\n"
        )
        nested = (
            "# Project Learnings\n\n"
            f"{ll.DIGEST_BEGIN}\n{ll.DIGEST_BEGIN}\n{ll.DIGEST_END}\n\n"
            "## Repo Conventions\n\n- [L1] x (evidence: a)\n"
        )
        reversed_pair = (
            "# Project Learnings\n\n"
            f"{ll.DIGEST_END}\n{ll.DIGEST_BEGIN}\n\n"
            "## Repo Conventions\n\n- [L1] x (evidence: a)\n"
        )
        for text in (unterminated, nested, reversed_pair):
            with self.subTest(text=text[:40]):
                with self.assertRaises(ll.LedgerError) as ctx:
                    ll.parse_text(text)
                self.assertEqual(ctx.exception.code, "learnings_digest_markers_invalid")

    def test_unterminated_markers_refuse_create_before_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "learnings.md"
            path.write_text(
                "# Project Learnings\n\n## Repo Conventions\n\n"
                f"{ll.DIGEST_BEGIN}\n- [L1] existing (evidence: a)\n",
                encoding="utf-8",
            )
            before = path.read_bytes()
            with self.assertRaises(ll.LedgerError) as ctx:
                ll.apply_edits(
                    path,
                    [
                        {
                            "action": "create",
                            "category": "Repo Conventions",
                            "text": "new lesson",
                            "evidence": "commit abc",
                            "reason": "r",
                        }
                    ],
                )
            self.assertEqual(ctx.exception.code, "learnings_digest_markers_invalid")
            self.assertEqual(path.read_bytes(), before)
            self.assertFalse(ll.history_path(path).exists())
