"""Learnings ledger: typed edits, history, rollback, digest (v2.24).

Design adapted, with attribution and without vendored code, from the
edit-proposal shape of prime-agent's /refine continual harness
(PrimeIntellect-ai/prime-agent, MIT): create/update/delete edits with recorded
before/after snapshots, an append-only refinement history, and inverse-edit
rollback. The Elves version applies that lifecycle to the markdown learnings
file without changing its human-readable format:

- the ledger manages only id-tagged entries (``- [L<n>] ...``);
- freehand content — including legacy ``- [YYYY-MM-DD]`` bullets — is
  byte-preserved and never reflowed, reordered, or "cleaned up";
- ``retire`` moves an entry under ``## Retired Learnings`` (never deletes),
  matching the template's retire-don't-delete semantics;
- every applied edit appends a history row with before/after to a tracked
  ``<name>-history.jsonl`` sidecar (caps enforced loudly), and rollback builds
  the inverse edit from those snapshots with ``rollback_of`` provenance;
- a bounded digest block is regenerated only between its HTML-comment markers.

Edit verbs refuse on an id-less file with a ``migrate`` hint; ``migrate`` is
explicit, idempotent, and never automatic.
"""

from __future__ import annotations

import datetime as _dt
import fcntl
import hashlib
import itertools
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Millisecond timestamps collide for consecutive applies in the same process;
# record ids must stay unique or rollback provenance dedup conflates edits.
_RECORD_SEQ = itertools.count()

LEDGER_SCHEMA = 1
ENTRY_RE = re.compile(r"^- \[L(\d+)\] (.*)$")
FREEHAND_BULLET_RE = re.compile(r"^- \[(\d{4}-\d{2}-\d{2})\] ")
HEADING_RE = re.compile(r"^## (.+?)\s*$")
RETIRED_HEADING = "Retired Learnings"
DIGEST_HEADING = "Digest"
META_HEADINGS = frozenset(
    {RETIRED_HEADING, DIGEST_HEADING, "Promotion Rules", "Promotion Destinations"}
)
DIGEST_BEGIN = "<!-- elves:learnings-digest:begin -->"
DIGEST_END = "<!-- elves:learnings-digest:end -->"
# Only the prompt summary is shortened. Stable ID order limits churn and context cost.
DIGEST_MAX_ENTRIES = 40
DIGEST_MAX_LINE_CHARS = 120
# Recovery rewrites the whole journal atomically and undo parses its rows in memory.
# Allow a larger per-operation budget without discarding rollback evidence.
HISTORY_MAX_RECORDS = 500
HISTORY_MAX_BYTES = 256 * 1024
VALID_ACTIONS = ("create", "update", "retire")


class LedgerError(RuntimeError):
    """A refused ledger operation. The target file is never modified."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Entry:
    entry_id: int
    line_index: int
    end_index: int
    text: str
    section: str
    retired: bool


@dataclass(frozen=True)
class ParsedDoc:
    lines: list[str]
    entries: dict[int, Entry]
    sections: list[str]
    freehand_count: int
    trailing_newline: bool


def history_path(path: Path) -> Path:
    return path.with_name(f"{path.stem}-history.jsonl")


def _lock_path(path: Path) -> Path:
    # Every extension sharing <stem>-history.jsonl must serialize on the
    # same stable inode. Keep the original lock name for Markdown files.
    return path.with_name(f".{path.stem}.md.lock")


def _document_path(path: Path) -> Path:
    # An alias on a case-insensitive volume shares the journal and lock.
    # Use the directory entry name for both history rows and pending files.
    if not path.is_file():
        return path
    names = os.listdir(path.parent)
    if path.name in names:
        return path
    for name in names:
        candidate = path.with_name(name)
        if not candidate.is_symlink() and candidate.is_file() and candidate.samefile(path):
            return candidate
    raise LedgerError("learnings_unreadable", f"Cannot identify {path}")


def _fenced_lines(lines: list[str], *, include_openers: bool = True) -> set[int]:
    """Markdown examples are opaque to every ledger scanner."""
    fenced = set()
    close = None
    for index, raw in enumerate(lines):
        line = raw.rstrip("\r\n")
        if close is not None:
            fenced.add(index)
            if close.fullmatch(line):
                close = None
            continue
        opening = re.fullmatch(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if opening:
            marker, info = opening.groups()
            if marker[0] == "`" and "`" in info:
                continue
            close = re.compile(r" {0,3}" + marker[0] + "{%d,}" % len(marker) + r"[ \t]*")
            if include_openers:
                fenced.add(index)
    return fenced


def _digest_span(lines: list[str]) -> tuple[int, int] | None:
    """Return ``(begin, end)`` for the one valid digest pair, or ``None``.

    aigorahub/elves#262: accept no markers, or exactly one begin followed later
    by exactly one end. Nested, unmatched, unterminated, or reversed sequences
    are refused before any scanner treats digest interiors as structure.
    """

    begins: list[int] = []
    ends: list[int] = []
    fenced = _fenced_lines(lines)
    for index, line in enumerate(lines):
        if index in fenced:
            continue
        if line.rstrip("\r\n") == DIGEST_BEGIN:
            begins.append(index)
        elif line.rstrip("\r\n") == DIGEST_END:
            ends.append(index)
    if not begins and not ends:
        return None
    if len(begins) == 1 and len(ends) == 1 and begins[0] < ends[0]:
        return (begins[0], ends[0])
    raise LedgerError(
        "learnings_digest_markers_invalid",
        "digest markers must be absent or exactly one ordered begin/end pair",
    )


def _digest_interior(index: int, span: tuple[int, int] | None) -> bool:
    return span is not None and span[0] < index < span[1]


def _lines(text: str) -> list[str]:
    # Keep each original terminator, including mixed CRLF/LF and unterminated EOF.
    return re.findall(r"[^\r\n]*(?:\r\n?|\n)|[^\r\n]+$", text)


def _ending(line: str) -> str:
    return line[len(line.rstrip("\r\n")):]


def _newline(lines: list[str]) -> str:
    return next((end for line in lines if (end := _ending(line))), "\n")


def _entry_end(lines: list[str], start: int) -> int:
    # Blank lines belong to a bullet only between its indented paragraphs.
    end = start + 1
    for index in range(end, len(lines)):
        # A fenced block indented by the writer belongs to the entry.
        # An unindented opening fence starts independent Markdown.
        line = lines[index]
        if not line.strip():
            continue
        if not line.startswith((" ", "\t")):
            break
        end = index + 1
    return end


def _entry_text(value: str, newline: str) -> str:
    # A pasted heading or bullet must stay within the edited learning.
    first, *rest = re.split(r"\r\n?|\n", value)
    return newline.join([first, *(line if not line or line[0] in " \t" else "  " + line
                                   for line in rest)])


def parse_text(text: str) -> ParsedDoc:
    lines = _lines(text)
    trailing_newline = text.endswith(("\n", "\r"))
    entries: dict[int, Entry] = {}
    sections: list[str] = []
    current_section = ""
    freehand = 0
    span = _digest_span(lines)
    fenced = _fenced_lines(lines)
    for index, raw in enumerate(lines):
        if index in fenced:
            continue
        line = raw.rstrip("\r\n")
        if line in (DIGEST_BEGIN, DIGEST_END):
            continue
        if _digest_interior(index, span):
            # Digest lines mirror real entries; they are generated output,
            # never entries themselves.
            continue
        heading = HEADING_RE.match(line)
        if heading:
            current_section = heading.group(1)
            sections.append(current_section)
            continue
        match = ENTRY_RE.match(line)
        if match:
            entry_id = int(match.group(1))
            if entry_id in entries:
                raise LedgerError(
                    "learnings_duplicate_id",
                    f"duplicate learning id L{entry_id} at lines "
                    f"{entries[entry_id].line_index + 1} and {index + 1}",
                )
            end = _entry_end(lines, index)
            entries[entry_id] = Entry(
                entry_id=entry_id,
                line_index=index,
                end_index=end,
                text=(raw[match.start(2):] + "".join(lines[index + 1:end])).rstrip("\r\n"),
                section=current_section,
                retired=current_section == RETIRED_HEADING,
            )
            continue
        if FREEHAND_BULLET_RE.match(line):
            freehand += 1
    return ParsedDoc(
        lines=lines,
        entries=entries,
        sections=sections,
        freehand_count=freehand,
        trailing_newline=trailing_newline,
    )


def _read_doc(path: Path) -> tuple[str, ParsedDoc]:
    try:
        text = path.read_bytes().decode("utf-8")
    except OSError as exc:
        raise LedgerError("learnings_unreadable", f"cannot read {path}: {exc}") from exc
    return text, parse_text(text)


def validate_file(path: Path) -> dict[str, Any]:
    text, doc = _read_doc(path)
    return {
        "path": str(path),
        "parse_ok": True,
        "managed_count": len(doc.entries),
        "freehand_count": doc.freehand_count,
        "retired_count": sum(1 for e in doc.entries.values() if e.retired),
        "sections": doc.sections,
        "legacy_mode": not doc.entries,
        "history_path": str(history_path(path)),
        "recovery_pending": _pending_path(path).exists() or _results_path(path).exists(),
        "history_records": _history_record_count(path),
    }


def _body_index(lines: list[str], absolute: int) -> int:
    """Digest-invariant coordinate for a line: digest interior excluded.

    The digest block is the only region whose length changes as entries come
    and go, so positions counted outside it stay valid across regenerations —
    which is what makes rollback byte-identical for mid-section entries.
    """

    span = _digest_span(lines)
    body = 0
    for index, line in enumerate(lines):
        if index == absolute:
            return body
        if _digest_interior(index, span):
            continue
        body += 1
    return body


def _section_at(lines: list[str], index: int) -> str:
    """Heading of the section containing ``index`` (digest interior has none).

    aigorahub/elves#249: the region between the digest markers is declared generated
    output and is wiped on every regenerate, so a heading written there is out of
    contract by definition. Reading one as a real section let an adversarial in-digest
    heading plus cooperating drift fool the rollback drift guard into a mis-sectioned
    restore.
    """

    span = _digest_span(lines)
    fenced = _fenced_lines(lines)
    section = ""
    for position, line in enumerate(lines):
        if position >= index:
            break
        if line.rstrip("\r\n") in (DIGEST_BEGIN, DIGEST_END):
            continue
        if position in fenced or _digest_interior(position, span):
            continue
        heading = HEADING_RE.match(line)
        if heading:
            section = heading.group(1)
    return section


def _absolute_index(lines: list[str], body_target: int) -> int:
    span = _digest_span(lines)
    body = 0
    for index, line in enumerate(lines):
        if not _digest_interior(index, span) and body == body_target:
            # A new digest can put the old coordinate on its end marker.
            # Inserting before that line would erase the entry at regeneration.
            return index + 1 if span and index == span[1] else index
        if _digest_interior(index, span):
            continue
        body += 1
    return len(lines)


def _history_record_count(path: Path) -> int:
    hist = history_path(path)
    if not hist.is_file():
        return 0
    try:
        return sum(1 for line in hist.read_text(encoding="utf-8").splitlines() if line.strip())
    except OSError:
        return 0


def _pending_path(path: Path) -> Path:
    return path.with_name(f".{path.name}.pending.json")


def _results_path(path: Path) -> Path:
    return path.with_name(f".{path.name}.recovered.json")


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _history_text(path: Path) -> str:
    try:
        return history_path(path).read_bytes().decode("utf-8")
    except FileNotFoundError:
        return ""


def _with_rows(history: str, records: list[dict[str, Any]]) -> str:
    if history and not history.endswith("\n"):
        history += "\n"
    return history + "".join(json.dumps(row, sort_keys=True) + "\n" for row in records)


def _append_history_rows(path: Path, records: list[dict[str, Any]]) -> None:
    # Replace the bounded file under the shared history lock so an interrupted
    # multi-edit append cannot leave a partial row or half a batch.
    _atomic_write(history_path(path), _with_rows(_history_text(path), records))


def _commit(path: Path, before: str, after: str, rows: list[dict[str, Any]],
            request: str, result: dict[str, Any], *,
            history_max_records: int, history_max_bytes: int) -> dict[str, Any]:
    history = _history_text(path)
    pending = _pending_path(path)
    rows = [dict(row, document=path.name) for row in rows]
    appended = _with_rows(history, rows)
    size = len(appended.encode("utf-8"))
    count = sum(1 for line in appended.splitlines() if line.strip())
    if size > history_max_bytes or count > history_max_records:
        raise LedgerError(
            "learnings_history_full",
            f"{history_path(path)} needs {count} records and {size} bytes. "
            "Retry with sufficient --history-max-records and --history-max-bytes.",
        )
    intent = {
        "before": _hash(before), "after": _hash(after),
        "history": _hash(history), "appended": _hash(appended),
        "rows": rows, "request": request, "result": result,
    }
    _atomic_write(pending, json.dumps(intent, sort_keys=True))
    _atomic_write(path, after)
    _append_history_rows(path, rows)
    pending.unlink()
    return result


def _finish_pending(path: Path) -> None:
    pending = _pending_path(path)
    intent = json.loads(pending.read_bytes())
    if any(row.get("document", path.name) != path.name for row in intent["rows"]):
        raise LedgerError("learnings_recovery_conflict", f"Wrong document for {pending}")
    current = hashlib.sha256(path.read_bytes()).hexdigest()
    history = _history_text(path)
    state = (current, _hash(history))
    if state == (intent["before"], intent["history"]):
        # No replacement took effect. A retry can start from the original bytes.
        pending.unlink()
        return
    if (state == (intent["after"], intent["history"])
            and _hash(_with_rows(history, intent["rows"])) == intent["appended"]):
        _append_history_rows(path, intent["rows"])
        history = _history_text(path)
    elif state != (intent["after"], intent["appended"]):
        raise LedgerError("learnings_recovery_conflict",
                          f"Text or history changed. Preserve {pending} for reconciliation.")

    # A different writer can finish this transaction, but only the matching
    # retry can consume its result. Save it before releasing the journal.
    saved = _results_path(path)
    results = json.loads(saved.read_bytes()) if saved.exists() else {}
    results[intent["request"]] = {"result": intent["result"], "length": len(history),
                                   "prefix": intent["appended"]}
    _atomic_write(saved, json.dumps(results, sort_keys=True))
    pending.unlink()


def _recover(path: Path, request: str | None = None) -> dict[str, Any] | None:
    """Finish any interrupted append before changing the shared history."""
    # Existing journals use the full file name. A second extension must
    # finish the first writer's rows before it can advance the history.
    suffix = ".pending.json"
    for pending in path.parent.iterdir():
        if pending.name.startswith(".") and pending.name.endswith(suffix):
            name = pending.name[1:-len(suffix)]
            if name and name not in (".", ".."):
                owner = path.with_name(name)
                lock = _lock_path(owner)
                if lock.is_file() and lock.samefile(_lock_path(path)):
                    _finish_pending(owner)

    saved = _results_path(path)
    if request is None or not saved.exists():
        return None
    results = json.loads(saved.read_bytes())
    if request not in results:
        return None
    receipt = results.pop(request)
    if _hash(_history_text(path)[:receipt["length"]]) != receipt["prefix"]:
        raise LedgerError("learnings_recovery_conflict",
                          f"History changed. Preserve {saved} for reconciliation.")
    if results:
        _atomic_write(saved, json.dumps(results, sort_keys=True))
    else:
        saved.unlink()
    return receipt["result"]


def _with_annotation(text: str, suffix: str, newline: str) -> str:
    # Markdown permits only whitespace after a closing fence. Appending
    # metadata there would hide subsequent entries inside the example.
    if re.fullmatch(r"[ \t]*(?:~{3,}|`{3,})[ \t]*", re.split(r"\r\n?|\n", text)[-1]):
        return text + newline + "  " + suffix.lstrip()
    return text + suffix


def _render_created_line(
    entry_id: int, text: str, evidence: str, expect: str | None
) -> str:
    today = _dt.date.today().isoformat()
    suffix = f" (evidence: {evidence})"
    if expect:
        suffix += f" (expect: {expect})"
    return f"- [L{entry_id}] [{today}] " + _with_annotation(text, suffix, "\n")


def _ensure_section_heading(lines: list[str], section: str) -> list[str]:
    """Append ``## section`` at EOF when missing (never reorders existing content)."""

    span = _digest_span(lines)
    fenced = _fenced_lines(lines)
    for index, line in enumerate(lines):
        if index in fenced or _digest_interior(index, span):
            continue
        if heading := HEADING_RE.match(line):
            if heading.group(1) == section:
                return lines
    result = list(lines)
    newline = _newline(lines)
    if result and result[-1].strip():
        result.append(newline)
    result.extend([f"## {section}" + newline, newline])
    return result


def _section_insert_index(doc: ParsedDoc, section: str) -> int:
    """Index AFTER the last content line of ``section`` (before next heading).

    aigorahub/elves#249: like ``_section_at``, this skips the generated digest
    interior. A forged `## <section>` heading between the markers otherwise wins the
    section lookup here, which is the path a declined positional restore falls back
    to — so the drift guard would correctly refuse the candidate and then place the
    entry under the forged heading anyway. The marker lines themselves stay ordinary
    section content, as they were before.
    """

    span = _digest_span(doc.lines)
    in_section = False
    heading_index = None
    last_content = None
    boundary = len(doc.lines)
    fenced = _fenced_lines(doc.lines)
    for index, line in enumerate(doc.lines):
        if index in fenced:
            if in_section:
                last_content = index
            continue
        if line.rstrip("\r\n") in (DIGEST_BEGIN, DIGEST_END):
            if in_section:
                last_content = index
            continue
        if _digest_interior(index, span):
            continue
        heading = HEADING_RE.match(line)
        if heading:
            if in_section:
                boundary = index
                break
            in_section = heading.group(1) == section
            if in_section:
                heading_index = index
            continue
        if in_section and line.strip():
            last_content = index
    if heading_index is None:
        raise LedgerError(
            "learnings_section_missing", f"heading `## {section}` not found"
        )
    if last_content is not None:
        return last_content + 1
    # Empty section: insert after exactly one blank line so the canonical
    # `## Heading\n\n- entry` shape round-trips byte-for-byte.
    candidate = heading_index + 1
    if candidate < boundary and not doc.lines[candidate].strip():
        candidate += 1
    return candidate


def _serialize(lines: list[str], trailing_newline: bool) -> str:
    if not lines:
        return ""
    newline = _newline(lines)
    last = lines[-1]
    if not trailing_newline:
        last = last.rstrip("\r\n")
    elif not _ending(last):
        last += newline
    return "".join(line if _ending(line) else line + newline for line in lines[:-1]) + last


def _atomic_write(path: Path, text: str) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        tmp = Path(handle.name)
        try:
            if path.exists():
                os.fchmod(handle.fileno(), path.stat().st_mode & 0o777)
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _regenerate_digest(lines: list[str]) -> list[str]:
    """Regenerate the digest strictly between its markers, if present."""

    span = _digest_span(lines)
    if span is None:
        return lines
    begin, end = span
    doc = parse_text(_serialize(lines, True))
    active = [e for e in sorted(doc.entries.values(), key=lambda e: e.entry_id) if not e.retired]
    digest_lines = []
    for entry in active[:DIGEST_MAX_ENTRIES]:
        body = f"- [L{entry.entry_id}] " + " ".join(entry.text.splitlines())
        if len(body) > DIGEST_MAX_LINE_CHARS:
            body = body[: DIGEST_MAX_LINE_CHARS - 1] + "…"
        digest_lines.append(body)
    if len(active) > DIGEST_MAX_ENTRIES:
        digest_lines.append(
            f"- … {len(active) - DIGEST_MAX_ENTRIES} more active learnings (read the sections below)"
        )
    return lines[: begin + 1] + digest_lines + lines[end:]


def ensure_digest_block(lines: list[str]) -> list[str]:
    """Insert an empty digest section after the first `---` if none exists."""

    if _digest_span(lines) is not None:
        return lines
    fenced = _fenced_lines(lines)
    try:
        anchor = next(i for i, line in enumerate(lines)
                      if i not in fenced and line.rstrip("\r\n") == "---") + 1
    except StopIteration:
        # aigorahub/elves#249: no separator — place the digest right after the
        # title/intro block (before the first `##` section) instead of at EOF.
        anchor = next(
            (i for i, line in enumerate(lines) if i not in fenced and line.startswith("## ")),
            len(lines),
        )
    block = ["", f"## {DIGEST_HEADING}", "", DIGEST_BEGIN, DIGEST_END]
    return lines[:anchor] + block + lines[anchor:]


def _validate_edit(edit: dict[str, Any], doc: ParsedDoc) -> None:
    action = edit.get("action")
    if action not in VALID_ACTIONS:
        raise LedgerError(
            "learnings_edit_invalid", f"action must be one of {VALID_ACTIONS}, got {action!r}"
        )
    if action == "create":
        if not str(edit.get("text", "")).strip():
            raise LedgerError("learnings_edit_invalid", "create requires non-empty `text`")
        if not str(edit.get("evidence", "")).strip():
            raise LedgerError(
                "learnings_evidence_required",
                "create requires a non-empty `evidence` pointer "
                "(execution-log entry or commit)",
            )
        section = str(edit.get("category", "")).lstrip("# ").strip()
        if not section:
            raise LedgerError("learnings_edit_invalid", "create requires `category`")
        if section in META_HEADINGS:
            raise LedgerError(
                "learnings_edit_invalid", f"cannot create entries under `## {section}`"
            )
    else:
        raw_id = str(edit.get("id", ""))
        if not re.fullmatch(r"L\d+", raw_id):
            raise LedgerError(
                "learnings_edit_invalid", f"{action} requires `id` like `L3`, got {raw_id!r}"
            )
        entry_id = int(raw_id[1:])
        if entry_id not in doc.entries:
            raise LedgerError(
                "learnings_unknown_id", f"no learning with id L{entry_id} exists"
            )
        if action == "update" and not str(edit.get("text", "")).strip():
            raise LedgerError("learnings_edit_invalid", "update requires non-empty `text`")
        if action == "retire" and doc.entries[entry_id].retired:
            raise LedgerError(
                "learnings_edit_invalid", f"L{entry_id} is already retired"
            )
        if not str(edit.get("reason", "")).strip():
            raise LedgerError(
                "learnings_edit_invalid", f"{action} requires a non-empty `reason`"
            )


def apply_edits(
    path: Path,
    edits: list[dict[str, Any]],
    *,
    run_id: str | None = None,
    _rollback_of: str | None = None,
    history_max_records: int = HISTORY_MAX_RECORDS,
    history_max_bytes: int = HISTORY_MAX_BYTES,
) -> dict[str, Any]:
    """Apply typed edits atomically under a lock; refuse rather than destroy."""

    if not edits:
        raise LedgerError("learnings_edit_invalid", "no edits supplied")
    path = _document_path(path)
    lock = _lock_path(path)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            request = _hash(json.dumps(["apply", run_id, _rollback_of, edits], sort_keys=True))
            recovered = _recover(path, request)
            if recovered is not None:
                return recovered
            original_text, doc = _read_doc(path)
            if not doc.entries and not _rollback_of:
                has_managed_target = any(e.get("action") != "create" for e in edits)
                if has_managed_target:
                    raise LedgerError(
                        "learnings_legacy_mode",
                        f"{path.name} has no id-tagged entries; run "
                        "`learnings migrate` first (explicit, idempotent, never automatic)",
                    )
            applied: list[dict[str, Any]] = []
            lines = list(doc.lines)
            trailing = doc.trailing_newline
            for edit in edits:
                doc = parse_text(_serialize(lines, trailing))
                lines = list(doc.lines)
                newline = _newline(lines)
                _validate_edit(edit, doc)
                action = edit["action"]
                if action == "create":
                    given_id = edit.get("id")
                    if given_id is not None:
                        entry_id = int(str(given_id)[1:])
                        if entry_id in doc.entries:
                            raise LedgerError(
                                "learnings_duplicate_id", f"id L{entry_id} already exists"
                            )
                    else:
                        entry_id = max(doc.entries, default=0) + 1
                    section = str(edit["category"]).lstrip("# ").strip()
                    line = _render_created_line(
                        entry_id,
                        str(edit["text"]).strip(),
                        str(edit["evidence"]).strip(),
                        str(edit.get("expect", "")).strip() or None,
                    )
                    insert_at = _section_insert_index(doc, section)
                    line = _entry_text(line, newline)
                    lines[insert_at:insert_at] = _lines(line + newline)
                    applied.append(
                        {
                            "action": "create",
                            "id": f"L{entry_id}",
                            "before": None,
                            "after": {"line": line, "section": section},
                        }
                    )
                    continue

                entry = doc.entries[int(str(edit["id"])[1:])]
                start, end = entry.line_index, entry.end_index
                original = "".join(lines[start:end])
                before = {
                    "line": original.rstrip("\r\n"),
                    "ending": _ending(original),
                    "section": entry.section,
                    "line_index": _body_index(lines, start),
                }
                after = {"section": entry.section}
                del lines[start:end]
                if action == "update":
                    replacement = f"- [L{entry.entry_id}] {str(edit['text']).strip()}"
                    after["line"] = _entry_text(replacement, _ending(doc.lines[start]) or newline)
                    lines[start:start] = _lines(after["line"] + before["ending"])
                else:
                    reason = _entry_text(str(edit["reason"]).strip(), newline)
                    after["line"] = _with_annotation(before["line"], " -> retired because " + reason, newline)
                    after["section"] = RETIRED_HEADING
                    length = len(lines)
                    lines = _ensure_section_heading(lines, RETIRED_HEADING)
                    if len(lines) != length:
                        after["added_section"] = lines[length:]
                    destination = parse_text(_serialize(lines, True))
                    insert_at = _section_insert_index(destination, RETIRED_HEADING)
                    if end == len(doc.lines) and insert_at < len(lines):
                        # Moving the final bullet up exposes a previously internal
                        # line. Its own terminator still belongs to that line.
                        trailing = bool(_ending(lines[-1]))
                    lines[insert_at:insert_at] = _lines(after["line"] + (before["ending"] or newline))
                applied.append({
                    "action": action,
                    "id": f"L{entry.entry_id}",
                    "before": before,
                    "after": after,
                })
            lines = _regenerate_digest(lines)
            new_text = _serialize(lines, trailing)
            record_id = f"h{int(time.time() * 1000)}-{os.getpid()}-{next(_RECORD_SEQ)}"
            rows = []
            for index, item in enumerate(applied):
                source = edits[index]
                rows.append(
                    {
                        "schema": LEDGER_SCHEMA,
                        "record_id": f"{record_id}-{index}",
                        "ts": _dt.datetime.now(_dt.timezone.utc).isoformat(),
                        "run_id": run_id,
                        "rollback_of": _rollback_of,
                        "reason": str(source.get("reason", "")).strip(),
                        "evidence": str(source.get("evidence", "")).strip(),
                        "expect": str(source.get("expect", "")).strip(),
                        **item,
                    }
                )
            return _commit(path, original_text, new_text, rows, request, {
                "applied": len(applied),
                "ids": [item["id"] for item in applied],
                "original_bytes": len(original_text.encode("utf-8")),
                "new_bytes": len(new_text.encode("utf-8")),
            }, history_max_records=history_max_records, history_max_bytes=history_max_bytes)
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def _require_entry(doc: ParsedDoc, key: str, snapshot: dict[str, Any]) -> Entry:
    entry = doc.entries.get(int(key[1:]))
    if entry and entry.section == snapshot["section"]:
        current = "".join(doc.lines[entry.line_index:entry.end_index]).rstrip("\r\n")
        if current == snapshot["line"]:
            return entry
    raise LedgerError("learnings_rollback_conflict",
                      f"Cannot verify the complete entry {key} in its recorded section.")


def _remove_entry(doc: ParsedDoc, lines: list[str], target: dict[str, Any]) -> int:
    after = target["after"]
    entry = _require_entry(doc, target["id"], after)
    del lines[entry.line_index:entry.end_index]
    # Remove only the unchanged empty heading and blanks added by retire.
    added = after.get("added_section")
    if added and entry.line_index == len(lines) and lines[-len(added):] == added:
        generated = [line.rstrip("\r\n") for line in added]
        if generated in ([f"## {RETIRED_HEADING}", ""], ["", f"## {RETIRED_HEADING}", ""]):
            del lines[-len(added):]
    return entry.line_index


def _rollback_target(path: Path) -> dict[str, Any]:
    """Select from the same locked history that will receive the inverse."""

    hist = history_path(path)
    if not hist.is_file():
        raise LedgerError("learnings_history_missing", f"{hist} does not exist")
    rows = [
        json.loads(line)
        for line in hist.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    rolled_back = {row.get("rollback_of") for row in rows if row.get("rollback_of")}
    target = None
    for row in reversed(rows):
        if row.get("rollback_of"):
            continue
        if row.get("record_id") in rolled_back:
            continue
        if "document" in row:
            if row["document"] != path.name:
                continue
        elif any(other.stem == path.stem and other != path and other.is_file()
                 for other in path.parent.iterdir()):
            raise LedgerError("learnings_rollback_conflict",
                              "Legacy history has no document name. Verify which file owns this row.")
        target = row
        break
    if target is None:
        raise LedgerError("learnings_history_empty", "nothing left to roll back")

    return target


def rollback_last(
    path: Path, *, run_id: str | None = None,
    history_max_records: int = HISTORY_MAX_RECORDS,
    history_max_bytes: int = HISTORY_MAX_BYTES,
) -> dict[str, Any]:
    """Invert the most recent non-rollback history row, with provenance."""

    path = _document_path(path)
    lock = _lock_path(path)
    with open(lock, "a", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            request = _hash(json.dumps(["rollback", run_id]))
            recovered = _recover(path, request)
            if recovered is not None:
                return recovered
            # History survives both the reply and collection of a recovery
            # receipt. A named inverse must never select a later writer’s row.
            if run_id and history_path(path).is_file():
                for line in reversed(_history_text(path).splitlines()):
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    if (row.get("document") == path.name and row.get("run_id") == run_id
                            and row.get("rollback_of")):
                        return {"rolled_back": row["rollback_of"], "id": row.get("id")}
            target = _rollback_target(path)
            text, doc = _read_doc(path)
            lines = list(doc.lines)
            after = target.get("after") or {}
            before = target.get("before") or None
            trailing = doc.trailing_newline
            position = _remove_entry(doc, lines, target)
            if before and before.get("line"):
                # An update never moves its entry. Keep its current position
                # even when an intervening edit has shifted the whole section.
                insert_at = position if target["action"] == "update" else None
                if insert_at is None and before.get("line_index") is not None:
                    # Digest-invariant positional restore: the entry returns
                    # to its exact original spot, so an apply→rollback pair is
                    # byte-identical even for mid-section entries.
                    candidate = _absolute_index(lines, int(before["line_index"]))
                    # Round-3 review W1: if body lines were inserted ABOVE the
                    # entry between apply and rollback (freehand edits, or the
                    # digest block being newly created by `learnings digest`),
                    # the recorded coordinate can drift into a different
                    # section — silently mis-sectioning (or worse, wrongly
                    # retiring) the restored entry. Positional restore is only
                    # trusted when it still lands in the recorded section.
                    if (
                        before.get("section")
                        and _section_at(lines, candidate) != before["section"]
                    ):
                        candidate = None
                    if candidate is not None:
                        # A new digest can shift the coordinate into a freehand
                        # paragraph or a code example in the same section.
                        inside = _fenced_lines(lines, include_openers=False)
                        if candidate in inside or _entry_end(lines, candidate - 1) > candidate:
                            candidate = None
                    insert_at = candidate
                if insert_at is None:
                    # Section-based fallback (also the legacy-row path):
                    # content-safe, section-end placement.
                    doc_now = parse_text(_serialize(lines, doc.trailing_newline))
                    insert_at = _section_insert_index(doc_now, before["section"])
                if insert_at == len(lines) and "ending" in before:
                    trailing = bool(before["ending"])
                restored = before["line"] + before.get("ending", _newline(lines))
                lines[insert_at:insert_at] = _lines(restored)
            lines = _regenerate_digest(lines)
            new_text = _serialize(lines, trailing)
            if before:
                _require_entry(parse_text(new_text), target["id"], before)
            return _commit(
                path, text, new_text,
                [
                    {
                        "schema": LEDGER_SCHEMA,
                        "record_id": f"h{int(time.time() * 1000)}-{os.getpid()}-{next(_RECORD_SEQ)}-rb",
                        "ts": _dt.datetime.now(_dt.timezone.utc).isoformat(),
                        "run_id": run_id,
                        "rollback_of": target["record_id"],
                        "action": f"rollback:{target['action']}",
                        "id": target.get("id"),
                        "before": after or None,
                        "after": before,
                        "reason": f"inverse of {target['record_id']}",
                        "evidence": "",
                        "expect": "",
                    }
                ],
                request, {"rolled_back": target["record_id"], "id": target.get("id")},
                history_max_records=history_max_records, history_max_bytes=history_max_bytes,
            )
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def regenerate_digest_file(path: Path) -> dict[str, Any]:
    path = _document_path(path)
    lock = _lock_path(path)
    with open(lock, "a", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            _recover(path)
            _, doc = _read_doc(path)
            lines = ensure_digest_block(list(doc.lines))
            lines = _regenerate_digest(lines)
            _atomic_write(path, _serialize(lines, doc.trailing_newline))
            active = sum(1 for e in parse_text(_serialize(lines, True)).entries.values() if not e.retired)
            return {"digest_entries": min(active, DIGEST_MAX_ENTRIES), "active": active}
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def migrate_file(path: Path) -> dict[str, Any]:
    """Assign ids to freehand dated bullets under active category headings."""

    path = _document_path(path)
    lock = _lock_path(path)
    with open(lock, "a", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            _recover(path)
            _, doc = _read_doc(path)
            lines = list(doc.lines)
            span = _digest_span(lines)
            next_id = max(doc.entries, default=0) + 1
            assigned = 0
            current_section = ""
            fenced = _fenced_lines(lines)
            for index, line in enumerate(lines):
                if index in fenced or _digest_interior(index, span):
                    continue
                heading = HEADING_RE.match(line)
                if heading:
                    current_section = heading.group(1)
                    continue
                if current_section in META_HEADINGS or not current_section:
                    continue
                if ENTRY_RE.match(line):
                    continue
                if FREEHAND_BULLET_RE.match(line):
                    lines[index] = f"- [L{next_id}] {line[2:]}"
                    next_id += 1
                    assigned += 1
            if assigned:
                lines = _regenerate_digest(lines)
                _atomic_write(path, _serialize(lines, doc.trailing_newline))
            return {"assigned": assigned, "next_id": next_id}
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
