"""Session-specific timer templates, claims and logs.

The OS owns scheduling. The watchdog inspects the stored full-run attempt.
Only explicit automatic recovery can invoke authenticated launch.

Design adapted, with attribution and without vendored code, from
prime-agent's daemon continuity and claim-before-deliver scheduling (MIT).
The watchdog never resumes a terminal run and never holds landing, merge, or
readiness authority.
"""

from __future__ import annotations

import fcntl
import hashlib
import plistlib
from xml.parsers.expat import ExpatError
import shlex
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .storage import (StorageError, atomic_write_json, guard_repo_path, open_repo_text,
                      read_json, repo_regular_file_exists)

CONTINUITY_SCHEMA = 1
DEFAULT_INTERVAL_SECONDS = 900
LOG_FILE_NAME = "watchdog-log.jsonl"
# Rotate to bound unattended disk use without dropping the latest result.
LOG_MAX_BYTES = 256 * 1024
CLAIM_FILE_NAME = "claim.lock"
CONFIG_FILE_NAME = "config.json"
REQUIRED_CONFIG_KEYS = ("repo_root", "session_id", "branch", "start_head", "packet")


class ContinuityError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


def label_for(session_id: str) -> str:
    # Timer labels and paths must distinguish IDs with identical sanitized text.
    return "dev.elves.continuity." + hashlib.sha256(session_id.encode()).hexdigest()


def _read(repo_root, path):
    try:
        return read_json(path, repo_root=Path(repo_root))
    except StorageError as exc:
        raise ContinuityError("continuity_config_invalid", "Cannot read watchdog configuration") from exc


def continuity_dir(repo_root: Path | str, session_id: str | None = None) -> Path:
    repo = Path(repo_root).resolve()
    base = guard_repo_path(repo, repo / ".elves" / "runtime" / "continuity")
    legacy = base / CONFIG_FILE_NAME
    if session_id is None:
        configs = list(base.glob("dev.elves.continuity.*/config.json"))
        if legacy.is_file():
            configs.append(legacy)
        if len(configs) > 1:
            raise ContinuityError("continuity_ambiguous", "Select one watchdog with --session-id")
        return guard_repo_path(repo, configs[0].parent) if configs else base
    owned = guard_repo_path(repo, base / label_for(session_id))
    if owned.is_dir():
        return owned
    if legacy.is_file():
        try:
            stored = _read(repo, legacy)
        except ContinuityError:
            # A damaged legacy record cannot identify the requested session.
            return owned
        if stored.get("session_id") == session_id:
            return base
    return owned


def config_path(repo_root: Path | str, session_id: str | None = None) -> Path:
    return continuity_dir(repo_root, session_id) / CONFIG_FILE_NAME


def _validate(repo_root, data, session_id=None):
    for key in REQUIRED_CONFIG_KEYS:
        value = data.get(key)
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            raise ContinuityError("continuity_config_invalid", f"Invalid configuration field {key}")
    interval = data.get("interval_seconds", DEFAULT_INTERVAL_SECONDS)
    if (not isinstance(data.get("auto_resume", False), bool)
            or type(interval) is not int or interval <= 0
            or data.get("schema", CONTINUITY_SCHEMA) != CONTINUITY_SCHEMA
            or Path(data["repo_root"]).resolve() != Path(repo_root).resolve()
            or (session_id is not None and session_id != data["session_id"])):
        raise ContinuityError("continuity_config_invalid", "Check timer identity, interval and auto_resume")
    for key in ("python", "watchdog"):
        if key in data and (not isinstance(data[key], str) or not data[key] or "\0" in data[key]):
            raise ContinuityError("continuity_config_invalid", f"Invalid tool path {key}")


def _script():
    return Path(__file__).resolve().parent.parent / "resume_watchdog.py"


def write_config(repo_root: Path | str, config: dict[str, Any]) -> Path:
    payload = {
        "schema": CONTINUITY_SCHEMA,
        "interval_seconds": DEFAULT_INTERVAL_SECONDS,
        "auto_resume": False,
        "python": sys.executable,
        "watchdog": str(_script()),
        **config,
    }
    _validate(repo_root, payload)
    payload["repo_root"] = str(Path(repo_root).resolve())
    path = config_path(repo_root, payload["session_id"])
    atomic_write_json(path, payload, repo_root=Path(repo_root))
    return path


def read_config(repo_root: Path | str, session_id: str | None = None) -> dict[str, Any]:
    path = config_path(repo_root, session_id)
    if not path.is_file():
        raise ContinuityError("continuity_not_installed", f"No timer configuration at {path}")
    data = _read(repo_root, path)
    _validate(repo_root, data, session_id)
    if config_path(repo_root, data["session_id"]) != path:
        raise ContinuityError("continuity_config_invalid", "Timer identity does not match its path")
    return data


def watchdog_argv(config: dict[str, Any]) -> list[str]:
    return [
        str(config.get("python") or sys.executable),
        str(config.get("watchdog") or _script()),
        "--repo-root",
        str(config["repo_root"]),
        *([f"--session-id={config['session_id']}"] if config["session_id"].startswith("-")
          else ["--session-id", config["session_id"]]),
    ]


def render_launchd_plist(config: dict[str, Any]) -> str:
    directory = continuity_dir(config["repo_root"], config["session_id"])
    return plistlib.dumps({
        "Label": label_for(config["session_id"]), "ProgramArguments": watchdog_argv(config),
        "StartInterval": config.get("interval_seconds", DEFAULT_INTERVAL_SECONDS),
        "RunAtLoad": False, "StandardOutPath": str(directory / "launchd-stdout.log"),
        "StandardErrorPath": str(directory / "launchd-stderr.log"),
    }).decode()


def _systemd_argument(value):
    # systemd expands percent specifiers inside quotes. ExecStart's colon prefix
    # disables dollar expansion while retaining quoted argument boundaries.
    return json.dumps(value, ensure_ascii=False).replace("%", "%%")


def render_systemd_units(config: dict[str, Any]) -> dict[str, str]:
    argv = watchdog_argv(config)
    label = label_for(config["session_id"])
    interval = int(config.get("interval_seconds", DEFAULT_INTERVAL_SECONDS))
    service = (
        "[Unit]\n"
        f"Description=Elves continuity watchdog ({label}) "
        "operator-owned OS timer; never resumes a terminal run\n\n"
        "[Service]\n"
        # Exiting the watchdog must not tear down the resumed supervisor.
        "Type=exec\nExitType=cgroup\n"
        f"ExecStart=:{' '.join(map(_systemd_argument, argv))}\n"
    )
    timer = (
        "[Unit]\n"
        f"Description=Timer for {label}\n\n"
        "[Timer]\n"
        f"OnUnitActiveSec={interval}s\n"
        f"OnBootSec={interval}s\n"
        "Persistent=false\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return {"service": service, "timer": timer}


def install(repo_root: Path | str, config: dict[str, Any]) -> dict[str, Any]:
    """Write config + timer templates. Never activates anything.

    Activation stays operator-owned: the returned instructions name the exact
    copy + `launchctl` / `systemctl --user` commands for the operator to run.
    """

    path = write_config(repo_root, config)
    stored = read_config(repo_root, config["session_id"])
    templates_dir = guard_repo_path(Path(repo_root), path.parent / "templates")
    templates_dir.mkdir(parents=True, exist_ok=True)
    label = label_for(stored["session_id"])
    plist_path = templates_dir / f"{label}.plist"
    with open_repo_text(Path(repo_root), plist_path, mode="w") as handle:
        handle.write(render_launchd_plist(stored))
    units = render_systemd_units(stored)
    service_path = templates_dir / f"{label}.service"
    timer_path = templates_dir / f"{label}.timer"
    for target, key in ((service_path, "service"), (timer_path, "timer")):
        with open_repo_text(Path(repo_root), target, mode="w") as handle:
            handle.write(units[key])
    return {
        "installed": True,
        "config": str(path),
        "templates": [str(plist_path), str(service_path), str(timer_path)],
        "activation": {
            "darwin": [
                f"cp {shlex.quote(str(plist_path))} ~/Library/LaunchAgents/",
                f"launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{label}.plist",
            ],
            "linux": [
                f"cp {shlex.quote(str(service_path))} {shlex.quote(str(timer_path))} ~/.config/systemd/user/",
                f"systemctl --user enable --now {label}.timer",
            ],
            "note": (
                "activation is operator-owned; Elves never runs launchctl or "
                "systemctl and defaults to detect-and-report (auto_resume off)"
            ),
        },
    }


def status(repo_root: Path | str, session_id: str | None = None) -> dict[str, Any]:
    directory = continuity_dir(repo_root, session_id)
    cfg = directory / CONFIG_FILE_NAME
    missing = []
    if cfg.is_file():
        stored = read_config(repo_root, session_id)
        interpreter, script = map(Path, watchdog_argv(stored)[:2])
        if "watchdog" not in stored:
            # Older installations recorded the exact argv only in the templates.
            templates = guard_repo_path(Path(repo_root), directory / "templates")
            for path in templates.glob("*.plist"):
                try:
                    with open_repo_text(Path(repo_root), path) as stream:
                        argv = plistlib.loads(stream.read().encode())["ProgramArguments"]
                    interpreter, script = map(Path, argv[:2])
                except (ValueError, IndexError, KeyError, TypeError, plistlib.InvalidFileException, ExpatError, StorageError):
                    missing.append("watchdog")
                break
        if not interpreter.is_file() or not os.access(interpreter, os.X_OK):
            missing.append("python")
        if not script.is_file() or script.resolve() != _script():
            missing.append("watchdog")
        if not (script.parent / "notify.sh").is_file():
            missing.append("notify.sh")
    log_path = directory / LOG_FILE_NAME
    last = None
    if not log_path.is_file() or not log_path.stat().st_size:
        log_path = directory / (LOG_FILE_NAME + ".1")
    if repo_regular_file_exists(Path(repo_root), log_path):
        with open_repo_text(Path(repo_root), log_path) as handle:
            lines = [ln for ln in handle if ln.strip()]
        if lines:
            try:
                last = json.loads(lines[-1])
            except ValueError:
                last = {"malformed_tail": True}
    templates_dir = guard_repo_path(Path(repo_root), directory / "templates")
    return {
        "installed": cfg.is_file(),
        "missing_tools": missing,
        "config": str(cfg) if cfg.is_file() else None,
        "templates": sorted(str(p) for p in templates_dir.glob("*")) if templates_dir.is_dir() else [],
        "last_fire": last,
        "activation_state": "operator-owned (not tracked by Elves)",
    }


def remove(repo_root: Path | str, session_id: str | None = None) -> dict[str, Any]:
    directory = continuity_dir(repo_root, session_id)
    removed: list[str] = []
    cfg = directory / CONFIG_FILE_NAME
    if cfg.is_file():
        cfg.unlink()
        removed.append(str(cfg))
    templates_dir = guard_repo_path(Path(repo_root), directory / "templates")
    if templates_dir.is_dir():
        for item in sorted(templates_dir.glob("*")):
            item.unlink()
            removed.append(str(item))
        templates_dir.rmdir()
    return {"removed": removed, "log_kept": str(directory / LOG_FILE_NAME)}


def append_log(repo_root: Path | str, record: dict[str, Any], session_id: str | None = None) -> None:
    directory = continuity_dir(repo_root, session_id)
    path = directory / LOG_FILE_NAME
    if repo_regular_file_exists(Path(repo_root), path) and path.stat().st_size >= LOG_MAX_BYTES:
        os.replace(path, directory / (LOG_FILE_NAME + ".1"))
    with open_repo_text(Path(repo_root), path, mode="a") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")


@contextmanager
def claim(repo_root: Path | str, session_id: str | None = None) -> Iterator[bool]:
    """Overlapping fires share one session claim through notification and log rotation."""
    directory = continuity_dir(repo_root, session_id)
    with open_repo_text(Path(repo_root), directory / CLAIM_FILE_NAME, mode="a") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
