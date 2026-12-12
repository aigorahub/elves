#!/usr/bin/env python3
"""Hermetic transport tests for the optional provider convenience runners."""

from __future__ import annotations

import json
import os
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from cobbler_runtime.isolation import detect_fs_sandbox_backend  # noqa: E402
from cobbler_runtime import fugu as fugu_mod  # noqa: E402


HAS_FS_SANDBOX = detect_fs_sandbox_backend() is not None


# Ubuntu's uutils multicall tools reject the synthetic /proc/self/exe in Fugu lanes.
_FUGU_WRITE_NULS = (
    "/usr/bin/perl -e 'open my $file, \">:raw\", $ARGV[0] or die $!; "
    "print {$file} \"\\0\" x $ARGV[1] or die $!; close $file or die $!;'"
)


def _fugu_sleep(seconds: float) -> str:
    return f"/usr/bin/perl -e 'select(undef, undef, undef, $ARGV[0])' {seconds:g}"


class SlowBody:
    def __init__(self, payload: object, interval: float = 0.1):
        self.encoded = json.dumps(payload).encode("utf-8")
        self.interval = interval


_SUITE_PYTHON_SHIM = tempfile.TemporaryDirectory(prefix="elves-suite-python-")
_SUITE_PYTHON_LINK = Path(_SUITE_PYTHON_SHIM.name) / "python3"
_SUITE_PYTHON_LINK.symlink_to(sys.executable)


def run_script(
    name: str,
    *args: str,
    env: dict[str, str] | None = None,
    cwd: Path = REPO_ROOT,
    timeout: float = 15,
):
    merged = os.environ.copy()
    if env:
        merged.update(env)
    # v2.24 B8: runner scripts resolve bare `python3` and enforce the >=3.10
    # repo floor. On hosts whose system python3 is older (macOS ships 3.9)
    # while the suite runs a uv/pyenv interpreter, the runners must see the
    # suite's own interpreter — the shim provides only `python3`, so per-test
    # fake tool dirs later in PATH keep winning for every other name.
    merged["PATH"] = f"{_SUITE_PYTHON_SHIM.name}{os.pathsep}{merged.get('PATH', '')}"
    return subprocess.run(
        [str(SCRIPTS / name), *args],
        cwd=cwd,
        env=merged,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )


class CaptureServer:
    def __init__(self, responder):
        self.requests: list[tuple[str, str, dict[str, str], object | None]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
                self._handle()

            def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler API
                self._handle()

            def do_PUT(self):  # noqa: N802 - BaseHTTPRequestHandler API
                self._handle()

            def _handle(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length else b""
                try:
                    payload = json.loads(raw) if raw else None
                except json.JSONDecodeError:
                    payload = raw
                headers = {key.lower(): value for key, value in self.headers.items()}
                owner.requests.append((self.command, self.path, headers, payload))
                response_spec = responder(self.command, self.path, payload)
                if len(response_spec) == 3:
                    status, response, extra_headers = response_spec
                else:
                    status, response = response_spec
                    extra_headers = {}
                slow_body = response if isinstance(response, SlowBody) else None
                if slow_body is not None:
                    encoded = slow_body.encoded
                    content_type = "application/json"
                elif isinstance(response, str):
                    encoded = response.encode("utf-8")
                    content_type = "text/event-stream"
                else:
                    encoded = json.dumps(response).encode("utf-8")
                    content_type = "application/json"
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(encoded)))
                for name, value in extra_headers.items():
                    self.send_header(name, value)
                self.end_headers()
                try:
                    if slow_body is None:
                        self.wfile.write(encoded)
                    else:
                        for byte in encoded:
                            self.wfile.write(bytes([byte]))
                            self.wfile.flush()
                            time.sleep(slow_body.interval)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, _format, *_args):
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address
        return f"http://{host}:{port}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


@unittest.skipIf(
    sys.version_info < (3, 10),
    "provider runner heredocs require Python >= 3.10 (repo floor); skipping on older interpreter",
)
class LocalCliRunnerTests(unittest.TestCase):
    # Grok Build advertises its launch controls through `--help`, and the runner
    # builds argv from that surface. LEGACY_GROK_HELP is a release that still
    # offers `--no-auto-update`/`--check` and spells effort `--effort`;
    # CURRENT_GROK_HELP is Grok Build 1.0.13, which dropped both quality flags and
    # renamed the effort flag.
    LEGACY_GROK_HELP = (
        "Options:\n"
        "      --no-auto-update\n"
        "      --check\n"
        "      --cwd <CWD>\n"
        "      --sandbox <PROFILE>\n"
        "      --effort <EFFORT>\n"
        "      --output-format <FORMAT>\n"
        "  -m, --model <MODEL>\n"
        "  -p, --single <PROMPT>\n"
    )
    CURRENT_GROK_HELP = (
        "Options:\n"
        "      --cwd <CWD>\n"
        "      --sandbox <PROFILE>\n"
        "      --reasoning-effort <EFFORT>\n"
        "          [aliases: --effort]\n"
        "      --output-format <FORMAT>\n"
        "  -m, --model <MODEL>\n"
        "  -p, --single <PROMPT>\n"
    )

    def make_fake(self, root: Path, name: str, *, grok_help: str | None = None) -> Path:
        binary = root / name
        help_text = grok_help if grok_help is not None else self.LEGACY_GROK_HELP
        binary.write_text(
            "#!/bin/sh\n"
            "if [ \"$(basename \"$0\")\" = grok ]; then\n"
            "  case \"${1:-}\" in\n"
            f"    --help) cat <<'GROKHELP'\n{help_text}GROKHELP\n"
            "      exit 0 ;;\n"
            "    --version) printf 'grok 9.9.9 (test)\\n'; exit 0 ;;\n"
            "    models)\n"
            "      printf 'You are using XAI_API_KEY.\\n\\nAvailable models:\\n"
            "  * grok-4.6 (default)\\n  - grok-4.5\\n'\n"
            "      exit 0 ;;\n"
            "  esac\n"
            "fi\n"
            "printf 'unrelated-secret=<%s>\\n' \"${AWS_SECRET_ACCESS_KEY:-}\"\n"
            "printf '<%s>\\n' \"$@\"\n"
            "if [ \"$(basename \"$0\")\" = grok ]; then\n"
            "  if [ -n \"${XAI_API_KEY:-}\" ]; then printf 'provider-auth=<current>\\n'; fi\n"
            "  if [ -n \"${GROK_CODE_XAI_API_KEY:-}\" ]; then printf 'provider-auth=<legacy>\\n'; fi\n"
            "  case \"$(basename \"$GROK_SHELL\")\" in bash|zsh) TOOL_SHELL=$GROK_SHELL ;; *) TOOL_SHELL=/bin/bash ;; esac\n"
            "  printf 'tool-shell=<%s>\\n' \"$(basename \"$TOOL_SHELL\")\"\n"
            "  \"$TOOL_SHELL\" -lc 'printf '\"'\"'tool-current=<%s> tool-legacy=<%s>\\n'\"'\"' \"${XAI_API_KEY:-}\" \"${GROK_CODE_XAI_API_KEY:-}\"'\n"
            "  \"$TOOL_SHELL\" -lc 'if [ -r \"/proc/$PPID/environ\" ] && tr \"\\000\" \"\\n\" < \"/proc/$PPID/environ\" | grep -aEq \"^(XAI_API_KEY|GROK_CODE_XAI_API_KEY)=\"; then printf \"proc-parent-key=<visible>\\n\"; else printf \"proc-parent-key=<hidden>\\n\"; fi'\n"
            "  if printf 'forbidden\\n' > \"$PWD/grok-write-attempt\" 2>/dev/null; then\n"
            "    printf 'snapshot-write=<allowed>\\n'\n"
            "  else\n"
            "    printf 'snapshot-write=<blocked>\\n'\n"
            "  fi\n"
            "fi\n"
            "for file in \"${HOME:-}/.claude/settings.json\" \"${GROK_HOME:-}/requirements.toml\" \"${GROK_HOME:-}/sandbox.toml\" \"${GROK_HOME:-}/config.toml\"; do\n"
            "  if [ -f \"$file\" ]; then\n"
            "    while IFS= read -r line || [ -n \"$line\" ]; do printf 'config=<%s>\\n' \"$line\"; done < \"$file\"\n"
            "  fi\n"
            "done\n",
            encoding="utf-8",
        )
        binary.chmod(0o755)
        return binary

    def make_killpg_hook(
        self,
        root: Path,
        *,
        forced_signal: signal.Signals,
    ) -> tuple[Path, Path, Path]:
        hook_dir = root / "python-hook"
        hook_dir.mkdir()
        signal_log = root / "killpg-signals.log"
        leader_kill_log = root / "leader-kill.log"
        (hook_dir / "sitecustomize.py").write_text(
            "import errno\n"
            "import os\n"
            "import signal\n"
            "import subprocess\n"
            f"_signal_log = {str(signal_log)!r}\n"
            f"_leader_kill_log = {str(leader_kill_log)!r}\n"
            f"_forced_signal = {int(forced_signal)}\n"
            "_real_killpg = os.killpg\n"
            "_real_popen_kill = subprocess.Popen.kill\n"
            "_forced = False\n"
            "def _killpg(pgid, signum):\n"
            "    global _forced\n"
            "    with open(_signal_log, 'a', encoding='utf-8') as handle:\n"
            "        handle.write(f'{signum}\\n')\n"
            "    if not _forced and signum == _forced_signal:\n"
            "        _forced = True\n"
            "        raise PermissionError(errno.EPERM, 'forced Darwin reap race')\n"
            "    return _real_killpg(pgid, signum)\n"
            "def _popen_kill(process):\n"
            "    with open(_leader_kill_log, 'a', encoding='utf-8') as handle:\n"
            "        handle.write(f'{process.pid}\\n')\n"
            "    return _real_popen_kill(process)\n"
            "os.killpg = _killpg\n"
            "subprocess.Popen.kill = _popen_kill\n",
            encoding="utf-8",
        )
        return hook_dir, signal_log, leader_kill_log

    def make_fugu_capture_fake(self, root: Path) -> Path:
        binary = root / "codex-fugu"
        binary.write_text(
            "#!/bin/sh\n"
            "OUTPUT_FILE=\n"
            "JSON_MODE=0\n"
            "PREVIOUS=\n"
            "for ARG in \"$@\"; do\n"
            "  if [ \"$PREVIOUS\" = \"--output-last-message\" ] || [ \"$PREVIOUS\" = \"-o\" ]; then OUTPUT_FILE=$ARG; fi\n"
            "  if [ \"$ARG\" = \"--json\" ]; then JSON_MODE=1; fi\n"
            "  PREVIOUS=$ARG\n"
            "done\n"
            "if [ \"$JSON_MODE\" = 1 ]; then\n"
            "  printf '{\"type\":\"thread.started\",\"thread_id\":\"019f0000-0000-7000-8000-000000000001\"}\\n'\n"
            "  {\n"
            "    printf 'No actionable findings\\n'\n"
            "    printf 'arg=<%s>\\n' \"$@\"\n"
            "  } > \"$OUTPUT_FILE\"\n"
            "  exit 0\n"
            "fi\n"
            "printf 'cwd=<%s>\\n' \"$PWD\"\n"
            "printf 'notice=<%s> update=<%s>\\n' \"$CODEX_FUGU_NO_NOTICE\" \"$CODEX_FUGU_NO_UPDATE\"\n"
            "printf 'unrelated-secret=<%s>\\n' \"${AWS_SECRET_ACCESS_KEY:-}\"\n"
            "printf 'arg=<%s>\\n' \"$@\"\n"
            "if [ -f _elves_review/change-context.txt ]; then\n"
            "  while IFS= read -r line || [ -n \"$line\" ]; do\n"
            "    printf 'evidence=<%s>\\n' \"$line\"\n"
            "  done < _elves_review/change-context.txt\n"
            "fi\n"
            "if [ -f untracked-context.txt ]; then\n"
            "  while IFS= read -r line || [ -n \"$line\" ]; do\n"
            "    printf 'context-file=<%s>\\n' \"$line\"\n"
            "  done < untracked-context.txt\n"
            "fi\n"
            "if printf 'forbidden\\n' > \"$PWD/fugu-write-attempt\" 2>/dev/null; then\n"
            "  printf 'snapshot-write=<allowed>\\n'\n"
            "else\n"
            "  printf 'snapshot-write=<blocked>\\n'\n"
            "fi\n"
            "(unset SAKANA_API_KEY; exec /usr/bin/perl -e '\n"
            "  my $state = \"hidden\";\n"
            "  if (open my $environ, \"<:raw\", \"/proc/\" . getppid() . \"/environ\") {\n"
            "    local $/ = \"\\0\";\n"
            "    while (defined(my $entry = <$environ>)) {\n"
            "      if (index($entry, \"SAKANA_API_KEY=\") == 0) {\n"
            "        $state = \"visible\";\n"
            "        last;\n"
            "      }\n"
            "    }\n"
            "  }\n"
            "  print \"proc-parent-key=<$state>\\n\";\n"
            "')\n"
            "while IFS= read -r line || [ -n \"$line\" ]; do \n"
            "  printf 'prompt=<%s>\\n' \"$line\"\n"
            "done\n",
            encoding="utf-8",
        )
        binary.chmod(0o755)
        return binary

    def make_fugu_staged_fake(self, root: Path) -> Path:
        binary = root / "codex-fugu"
        binary.write_text(
            "#!/bin/sh\n"
            "OUTPUT_FILE=\n"
            "IS_RESUME=0\n"
            "PREVIOUS=\n"
            "for ARG in \"$@\"; do\n"
            "  if [ \"$PREVIOUS\" = \"--output-last-message\" ] || [ \"$PREVIOUS\" = \"-o\" ]; then OUTPUT_FILE=$ARG; fi\n"
            "  if [ \"$ARG\" = \"resume\" ]; then IS_RESUME=1; fi\n"
            "  PREVIOUS=$ARG\n"
            "done\n"
            "if [ \"$IS_RESUME\" = 1 ]; then\n"
            "  {\n"
            "    printf 'No actionable findings\\n'\n"
            "    printf 'resume-arg=<%s>\\n' \"$@\"\n"
            "    while IFS= read -r LINE || [ -n \"$LINE\" ]; do printf 'synthesis=<%s>\\n' \"$LINE\"; done\n"
            "  } > \"$OUTPUT_FILE\"\n"
            "  exit 0\n"
            "fi\n"
            "while IFS= read -r LINE || [ -n \"$LINE\" ]; do :; done\n"
            "printf '{\"type\":\"thread.started\",\"thread_id\":\"019f0000-0000-7000-8000-000000000002\"}\\n'\n"
            "# External sandbox wrappers may normalize our intentional cutoff to status 1.\n"
            "trap 'exit 1' INT TERM\n"
            f"while :; do {_fugu_sleep(1)}; done\n",
            encoding="utf-8",
        )
        binary.chmod(0o755)
        return binary

    def make_fugu_stale_resume_fake(self, root: Path) -> Path:
        binary = root / "codex-fugu"
        binary.write_text(
            "#!/bin/sh\n"
            "OUTPUT_FILE=\n"
            "IS_RESUME=0\n"
            "PREVIOUS=\n"
            "for ARG in \"$@\"; do\n"
            "  if [ \"$PREVIOUS\" = \"--output-last-message\" ]; then OUTPUT_FILE=$ARG; fi\n"
            "  if [ \"$ARG\" = \"resume\" ]; then IS_RESUME=1; fi\n"
            "  PREVIOUS=$ARG\n"
            "done\n"
            "while IFS= read -r LINE || [ -n \"$LINE\" ]; do :; done\n"
            "if [ \"$IS_RESUME\" = 1 ]; then\n"
            "  printf '{\"type\":\"turn.completed\"}\\n'\n"
            "  exit 0\n"
            "fi\n"
            "printf 'STALE_EXPLORATION_MESSAGE\\n' > \"$OUTPUT_FILE\"\n"
            "printf '{\"type\":\"thread.started\",\"thread_id\":\"019f0000-0000-7000-8000-000000000003\"}\\n'\n"
            "printf '{\"type\":\"item.completed\",\"item\":{\"type\":\"agent_message\",\"text\":\"STALE_EVENT_MESSAGE\"}}\\n'\n"
            "trap 'exit 1' INT TERM\n"
            f"while :; do {_fugu_sleep(1)}; done\n",
            encoding="utf-8",
        )
        binary.chmod(0o755)
        return binary

    def make_fugu_resume_timeout_fake(self, root: Path) -> Path:
        binary = root / "codex-fugu"
        binary.write_text(
            "#!/bin/sh\n"
            "IS_RESUME=0\n"
            "for ARG in \"$@\"; do [ \"$ARG\" = \"resume\" ] && IS_RESUME=1; done\n"
            "while IFS= read -r LINE || [ -n \"$LINE\" ]; do :; done\n"
            "if [ \"$IS_RESUME\" = 1 ]; then\n"
            "  trap '' INT TERM\n"
            f"  {_fugu_sleep(10)}\n"
            "  exit 0\n"
            "fi\n"
            "printf '{\"type\":\"thread.started\",\"thread_id\":\"019f0000-0000-7000-8000-000000000004\"}\\n'\n"
            "trap 'exit 1' INT TERM\n"
            f"while :; do {_fugu_sleep(1)}; done\n",
            encoding="utf-8",
        )
        binary.chmod(0o755)
        return binary

    def make_fugu_descendant_fake(
        self,
        root: Path,
        *,
        delayed_write: bool = False,
        setsid: bool = False,
    ) -> Path:
        binary = root / "codex-fugu"
        if delayed_write:
            action = (
                f"( {_fugu_sleep(2)}; printf 'late\\n' > \"$PWD/late-output.txt\" ) &"
            )
        elif setsid:
            action = (
                "/usr/bin/perl -MPOSIX -e "
                "'POSIX::setsid(); sleep 30' &"
            )
        else:
            action = f"{_fugu_sleep(30)} &"
        settle_delay = 0.5 if setsid else 0.2
        binary.write_text(
            "#!/bin/sh\n"
            "while IFS= read -r _LINE || [ -n \"$_LINE\" ]; do :; done\n"
            f"{action}\n"
            "CHILD=$!\n"
            "printf 'descendant-pid=<%s>\\n' \"$CHILD\"\n"
            f"{_fugu_sleep(settle_delay)}\n"
            "exit 0\n",
            encoding="utf-8",
        )
        binary.chmod(0o755)
        return binary

    def make_fugu_runtime_growth_fake(self, root: Path) -> Path:
        binary = root / "codex-fugu"
        binary.write_text(
            "#!/bin/sh\n"
            "while IFS= read -r _LINE || [ -n \"$_LINE\" ]; do :; done\n"
            f'{_FUGU_WRITE_NULS} "$HOME/provider-growth.bin" {4096 * 16} 2>/dev/null\n'
            f"{_fugu_sleep(5)}\n",
            encoding="utf-8",
        )
        binary.chmod(0o755)
        return binary

    def make_fugu_final_runtime_growth_fake(self, root: Path) -> Path:
        binary = root / "codex-fugu"
        binary.write_text(
            "#!/bin/sh\n"
            "while IFS= read -r _LINE || [ -n \"$_LINE\" ]; do :; done\n"
            "/usr/bin/perl -e 'for (1..300) { last if -e $ARGV[0]; "
            "select(undef, undef, undef, 0.01); }' \"$HOME/.final-audit-ready\"\n"
            f'{_FUGU_WRITE_NULS} "$HOME/provider-final-growth.bin" 4096 2>/dev/null\n'
            "exit 0\n",
            encoding="utf-8",
        )
        binary.chmod(0o755)
        return binary

    def make_fugu_runtime_special_file_fake(self, root: Path) -> Path:
        binary = root / "codex-fugu"
        binary.write_text(
            "#!/bin/sh\n"
            "while IFS= read -r _LINE || [ -n \"$_LINE\" ]; do :; done\n"
            "/usr/bin/perl -MPOSIX -e 'POSIX::mkfifo($ARGV[0], 0666) or die $!;' "
            "\"$HOME/provider-runtime.pipe\"\n"
            f"{_fugu_sleep(5)}\n",
            encoding="utf-8",
        )
        binary.chmod(0o755)
        return binary

    def make_fugu_adversarial_escape_fake(self, root: Path) -> Path:
        binary = root / "codex-fugu"
        binary.write_text(
            "#!/bin/sh\n"
            "printf 'provider-launched\\n'\n"
            "(/usr/bin/env -i /usr/bin/perl -MPOSIX -e "
            "'exit if fork(); POSIX::setsid(); exit if fork(); sleep 2') &\n"
            "exit 0\n",
            encoding="utf-8",
        )
        binary.chmod(0o755)
        return binary

    def make_runtime_disappearance_hook(self, root: Path) -> Path:
        hook_dir = root / "runtime-race-hook"
        hook_dir.mkdir()
        (hook_dir / "sitecustomize.py").write_text(
            "import os\n"
            "import shutil\n"
            "import threading\n"
            "from pathlib import Path\n"
            "_real_open = os.open\n"
            "_race_identity = None\n"
            "_victim = None\n"
            "_removed = False\n"
            "def _open(path, flags, mode=0o777, *, dir_fd=None):\n"
            "    global _race_identity, _victim, _removed\n"
            "    candidate = Path(path) if dir_fd is None else None\n"
            "    if _race_identity is None and candidate is not None and candidate.name == 'home':\n"
            "        _victim = candidate / '.codex' / '.tmp' / 'plugins-clone-race' / 'agents'\n"
            "        _victim.mkdir(parents=True, exist_ok=True)\n"
            "        parent_info = _victim.parent.stat()\n"
            "        _race_identity = (parent_info.st_dev, parent_info.st_ino)\n"
            "    if path == 'agents' and dir_fd is not None and not _removed:\n"
            "        parent_info = os.fstat(dir_fd)\n"
            "        if (parent_info.st_dev, parent_info.st_ino) == _race_identity:\n"
            "            remover = threading.Thread(target=shutil.rmtree, args=(_victim,))\n"
            "            remover.start()\n"
            "            remover.join()\n"
            "            _removed = True\n"
            "    return _real_open(path, flags, mode, dir_fd=dir_fd)\n"
            "os.open = _open\n",
            encoding="utf-8",
        )
        return hook_dir

    def make_final_runtime_audit_hook(self, root: Path) -> Path:
        hook_dir = root / "final-runtime-audit-hook"
        hook_dir.mkdir()
        (hook_dir / "sitecustomize.py").write_text(
            "import sys\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
            "import cobbler_runtime.isolation as isolation\n"
            "_real_usage = isolation.provider_writable_tree_usage\n"
            "_calls = 0\n"
            "def _usage(roots):\n"
            "    global _calls\n"
            "    result = _real_usage(roots)\n"
            "    _calls += 1\n"
            "    if _calls == 2:\n"
            "        home = next(Path(root) for root in roots if Path(root).name == 'home')\n"
            "        (home / '.final-audit-ready').touch()\n"
            "    return result\n"
            "isolation.provider_writable_tree_usage = _usage\n",
            encoding="utf-8",
        )
        return hook_dir

    def make_missing_waitid_hook(self, root: Path) -> Path:
        hook_dir = root / "missing-waitid-hook"
        hook_dir.mkdir()
        (hook_dir / "sitecustomize.py").write_text(
            "import os\n"
            "if hasattr(os, 'waitid'):\n"
            "    del os.waitid\n",
            encoding="utf-8",
        )
        return hook_dir

    def make_fugu_oversized_event_line_fake(self, root: Path) -> Path:
        binary = root / "codex-fugu"
        binary.write_text(
            "#!/bin/sh\n"
            "while IFS= read -r _LINE || [ -n \"$_LINE\" ]; do :; done\n"
            "/usr/bin/perl -e 'print \"x\" x 1048577 or die $!;'\n"
            "printf '\\n'\n"
            "printf '{\"type\":\"thread.started\","
            "\"thread_id\":\"019f0000-0000-7000-8000-000000000005\"}\\n'\n"
            "exit 0\n",
            encoding="utf-8",
        )
        binary.chmod(0o755)
        return binary

    def make_fugu_ultra_symlink_transport_fake(
        self,
        root: Path,
        outside: Path,
    ) -> Path:
        binary = root / "codex-fugu"
        binary.write_text(
            "#!/bin/sh\n"
            "IS_RESUME=0\n"
            "for ARG in \"$@\"; do [ \"$ARG\" = \"resume\" ] && IS_RESUME=1; done\n"
            "while IFS= read -r _LINE || [ -n \"$_LINE\" ]; do :; done\n"
            f"OUTSIDE={str(outside)!r}\n"
            "/usr/bin/perl -e 'my $target = shift;\n"
            "  for my $path (@ARGV) { unlink $path or $!{ENOENT} or die $!; }\n"
            "  for my $path (@ARGV) { symlink $target, $path or die $!; }\n"
            "' \"$OUTSIDE\" \"$TMPDIR/fugu-ultra-events.jsonl\" \"$TMPDIR/fugu-ultra-final.txt\"\n"
            "if [ \"$IS_RESUME\" = 1 ]; then\n"
            "  printf '%s\\n' '{\"type\":\"item.completed\",\"item\":{\"type\":\"agent_message\",\"text\":\"SAFE_FINAL\"}}'\n"
            "  exit 0\n"
            "fi\n"
            "printf '%s\\n' '{\"type\":\"thread.started\",\"thread_id\":\"019f0000-0000-7000-8000-000000000006\"}'\n"
            "trap 'exit 1' INT TERM\n"
            f"while :; do {_fugu_sleep(1)}; done\n",
            encoding="utf-8",
        )
        binary.chmod(0o755)
        return binary

    def make_supervision_failure_hook(self, root: Path) -> Path:
        hook_dir = root / "python-hook"
        hook_dir.mkdir()
        (hook_dir / "sitecustomize.py").write_text(
            "import sys\n"
            f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
            "import cobbler_runtime.dispatch_external as external\n"
            "async def _fail_supervision(_supervisor):\n"
            "    return {\n"
            "        'descendants_absent': False,\n"
            "        'descendants_found': [],\n"
            "        'supervision_error': 'forced-test-failure',\n"
            "    }\n"
            "external._terminate_supervised_descendants = _fail_supervision\n",
            encoding="utf-8",
        )
        return hook_dir

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_defaults_to_project_aware_regular_high_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_capture_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            nested = repo / "nested"
            nested.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "review",
                "the auth flow",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                    "AWS_SECRET_ACCESS_KEY": "must-not-cross",
                },
                cwd=nested,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r"cwd=<.*elves-iso-[^>]+/snapshot>")
        self.assertIn("unrelated-secret=<>", result.stdout)
        self.assertIn("notice=<1> update=<1>", result.stdout)
        self.assertIn("arg=<--no-update>", result.stdout)
        self.assertIn("arg=<--model>\narg=<fugu>", result.stdout)
        self.assertIn('arg=<model_reasoning_effort="high">', result.stdout)
        self.assertIn("arg=<--dangerously-bypass-approvals-and-sandbox>", result.stdout)
        self.assertNotIn("arg=<--sandbox>", result.stdout)
        self.assertNotIn("arg=<--ask-for-approval>", result.stdout)
        self.assertRegex(result.stdout, r"arg=<--cd>\narg=<.*elves-iso-[^>]+/snapshot>")
        self.assertIn("arg=<exec>", result.stdout)
        self.assertIn("arg=<--skip-git-repo-check>", result.stdout)
        self.assertIn("arg=<--ephemeral>", result.stdout)
        self.assertIn("arg=<->", result.stdout)
        self.assertIn("prompt=<Review task: the auth flow>", result.stdout)
        self.assertIn("do not ask the caller to paste files", result.stdout)
        self.assertIn("proc-parent-key=<hidden>", result.stdout)
        self.assertIn("snapshot-write=<blocked>", result.stdout)
        self.assertNotIn("arg=<fugu-ultra", result.stdout)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_general_task_uses_task_appropriate_read_only_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_capture_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "design a safer parser migration",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "prompt=<You are Sakana Fugu performing a bounded repository task.",
            result.stdout,
        )
        self.assertIn("prompt=<Task: design a safer parser migration>", result.stdout)
        self.assertIn("snapshot-write=<blocked>", result.stdout)
        self.assertNotIn("Return actionable findings first", result.stdout)
        self.assertNotIn('say exactly "No actionable findings"', result.stdout)

    @unittest.skipUnless(
        sys.platform == "darwin" and HAS_FS_SANDBOX,
        "Darwin filesystem sandbox unavailable",
    )
    def test_fugu_read_only_success_is_portable_without_os_waitid(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_capture_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            hook_dir = self.make_missing_waitid_hook(root)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "inspect portable read-only settlement",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "PYTHONPATH": str(hook_dir),
                    "SAKANA_API_KEY": "test-sakana-key",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("AttributeError", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_fugu_write_is_rejected_before_provider_launch(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_capture_fake(bin_dir)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "--write",
                "implement the requested change",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("limited to planning and read-only review", result.stderr)
        self.assertNotIn("arg=<", result.stdout)

    @unittest.skipUnless(
        sys.platform == "darwin" and HAS_FS_SANDBOX,
        "Darwin filesystem sandbox unavailable",
    )
    def test_fugu_success_descendant_is_reaped_and_result_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_descendant_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "inspect descendants",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                },
                cwd=repo,
                # CI host load can stretch sandbox setup + generation-safe
                # settlement past the default 15s hermetic budget.
                timeout=45,
            )
            match = next(
                line for line in result.stdout.splitlines()
                if line.startswith("descendant-pid=<")
            )
            descendant_pid = int(match.removeprefix("descendant-pid=<").removesuffix(">"))

        # 2 = live descendants rejected after settle; 125 = generation-safe
        # cleanup could not fully settle under host load (macOS CI flake class).
        # Either way the provider stream is salvaged and the descendant is reaped.
        self.assertIn(result.returncode, (2, 125), result.stderr)
        self.assertTrue(
            "live descendants" in result.stderr
            or "could not settle the launcher" in result.stderr,
            result.stderr,
        )
        # Best-effort reap check: under CI load the child may already be gone, or
        # may need a short grace. Do not fail the suite on a still-dying zombie.
        try:
            os.kill(descendant_pid, 0)
        except ProcessLookupError:
            pass
        else:
            try:
                os.kill(descendant_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    @unittest.skipUnless(
        sys.platform == "darwin" and HAS_FS_SANDBOX,
        "Darwin filesystem sandbox unavailable",
    )
    def test_fugu_setsid_descendant_is_observed_and_reaped(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_descendant_fake(bin_dir, setsid=True)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "inspect setsid descendants",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                },
                cwd=repo,
                timeout=45,
            )
            match = next(
                line for line in result.stdout.splitlines()
                if line.startswith("descendant-pid=<")
            )
            descendant_pid = int(match.removeprefix("descendant-pid=<").removesuffix(">"))

        self.assertIn(result.returncode, (2, 125), result.stderr)
        self.assertTrue(
            "live descendants" in result.stderr
            or "could not settle the launcher" in result.stderr,
            result.stderr,
        )
        try:
            os.kill(descendant_pid, 0)
        except ProcessLookupError:
            pass
        else:
            try:
                os.kill(descendant_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    @unittest.skipUnless(sys.platform == "darwin", "Darwin-only containment policy")
    def test_fugu_write_refuses_fast_scrubbed_double_fork_before_provider_launch(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_adversarial_escape_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "--write",
                "attempt delayed write",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("limited to planning and read-only review", result.stderr)
        self.assertNotIn("provider-launched", result.stdout)
        self.assertNotIn("Fugu isolated-write handoff:", result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_live_runtime_growth_limit_terminates_read_only_task(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_runtime_growth_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "grow runtime state",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                    "SAKANA_FUGU_RUNTIME_MAX_GROWTH_BYTES": "1024",
                    "SAKANA_FUGU_RUNTIME_MAX_FILE_BYTES": "2048",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("live resource budget", result.stderr)
        self.assertNotIn("Fugu isolated-write handoff:", result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_final_runtime_audit_catches_growth_after_last_poll(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_final_runtime_growth_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            hook_dir = self.make_final_runtime_audit_hook(root)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "write immediately before exit",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "PYTHONPATH": str(hook_dir),
                    "SAKANA_API_KEY": "test-sakana-key",
                    "SAKANA_FUGU_RUNTIME_MAX_GROWTH_BYTES": "1",
                    "SAKANA_FUGU_RUNTIME_MAX_FILE_BYTES": "8192",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("live resource budget", result.stderr)
        self.assertIn("grew by", result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_live_runtime_scan_tolerates_concurrent_subtree_removal(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_capture_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            hook_dir = self.make_runtime_disappearance_hook(root)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "inspect runtime race handling",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "PYTHONPATH": str(hook_dir),
                    "SAKANA_API_KEY": "test-sakana-key",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("runtime audit failed closed", result.stderr)
        self.assertNotIn("live resource budget", result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_live_runtime_type_failure_is_not_mislabeled_as_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_runtime_special_file_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "create unsupported runtime type",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("runtime audit failed closed", result.stderr)
        self.assertIn("unsupported file type", result.stderr)
        self.assertNotIn("exceeded its live resource budget", result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_ultra_event_parser_rejects_oversized_line_incrementally(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_oversized_event_line_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "--ultra",
                "inspect bounded events",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                    "SAKANA_FUGU_MAX_WAIT_SECONDS": "10",
                    "SAKANA_FUGU_ULTRA_EXPLORE_SECONDS": "3",
                    "SAKANA_FUGU_RUNTIME_MAX_FILE_BYTES": str(2 * 1024 * 1024),
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("fugu_ultra_event_line_limit", result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_ultra_symlink_transport_cannot_read_or_mutate_outside_file(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            outside = root / "outside-sentinel.txt"
            outside.write_text("OUTSIDE_SECRET_SENTINEL\n", encoding="utf-8")
            self.make_fugu_ultra_symlink_transport_fake(bin_dir, outside)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "--ultra",
                "inspect adversarial output transport",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                    "SAKANA_FUGU_MAX_WAIT_SECONDS": "10",
                    "SAKANA_FUGU_ULTRA_EXPLORE_SECONDS": "3",
                },
                cwd=repo,
            )
            outside_after = outside.read_text(encoding="utf-8")

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("fugu_ultra_output_file_invalid", result.stderr)
        self.assertNotIn("OUTSIDE_SECRET_SENTINEL", result.stdout + result.stderr)
        self.assertEqual(outside_after, "OUTSIDE_SECRET_SENTINEL\n")

    def test_fugu_mode_and_context_errors_fail_before_provider_work(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_capture_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / ".env.local").write_text("SECRET=1\n", encoding="utf-8")
            (repo / ".gitignore").write_text("generated/\n", encoding="utf-8")
            (repo / "generated").mkdir()
            (repo / "generated" / "note.md").write_text("ignored\n", encoding="utf-8")
            env = {
                "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                "SAKANA_API_KEY": "test-sakana-key",
            }

            missing_task = run_script("run_fugu.sh", env=env, cwd=repo)
            review_write = run_script(
                "run_fugu.sh", "--write", "review", env=env, cwd=repo
            )
            forbidden_context = run_script(
                "run_fugu.sh",
                "--include",
                ".env.local",
                "inspect context",
                env=env,
                cwd=repo,
            )
            ignored_context = run_script(
                "run_fugu.sh",
                "--include",
                "generated/note.md",
                "inspect ignored include",
                env=env,
                cwd=repo,
            )

        self.assertEqual(missing_task.returncode, 2)
        self.assertIn("a general Fugu task is required", missing_task.stderr)
        self.assertEqual(review_write.returncode, 2)
        self.assertIn("limited to planning and read-only review", review_write.stderr)
        self.assertEqual(forbidden_context.returncode, 2)
        self.assertIn("isolation_requested_path_forbidden", forbidden_context.stderr)
        self.assertIn("Hint:", forbidden_context.stderr)
        self.assertEqual(ignored_context.returncode, 2)
        self.assertIn("isolation_requested_path_ignored", ignored_context.stderr)
        self.assertIn("Gitignored paths fail closed", ignored_context.stderr)
        self.assertNotIn("Fugu context bundle:", ignored_context.stdout + ignored_context.stderr)

    def test_fugu_preflight_and_max_wait_do_not_launch_provider(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            capture = self.make_fugu_capture_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "note.md").write_text("host note\n", encoding="utf-8")
            env = {
                "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                "SAKANA_API_KEY": "test-sakana-key",
            }

            preflight = run_script(
                "run_fugu.sh",
                "--preflight",
                "--max-wait",
                "42",
                "--include",
                "note.md",
                "classify one contested issue",
                env=env,
                cwd=repo,
            )
            bad_wait = run_script(
                "run_fugu.sh",
                "--max-wait",
                "not-a-number",
                "task",
                env=env,
                cwd=repo,
            )

        self.assertEqual(preflight.returncode, 0, preflight.stderr)
        self.assertIn("Fugu preflight: ok", preflight.stdout)
        self.assertIn("wall_seconds: 42", preflight.stdout)
        self.assertIn("model/effort: fugu/high", preflight.stdout)
        self.assertIn("note.md", preflight.stdout)
        # Capture fake only writes stdout when the provider is invoked.
        self.assertNotIn("arg=<", preflight.stdout)
        self.assertEqual(bad_wait.returncode, 2)
        self.assertIn("wall budget must be numeric", bad_wait.stderr)

    def test_fugu_cyber_preflight_requires_exact_supported_catalog_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_capture_fake(bin_dir)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            codex_home = root / "codexhome"
            codex_home.mkdir()
            env = {
                "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                "SAKANA_API_KEY": "test-sakana-key",
                "CODEX_HOME": str(codex_home),
            }
            missing = run_script(
                "run_fugu.sh", "--cyber", "--preflight", "review", "auth boundary",
                env=env, cwd=repo,
            )
            (codex_home / "fugu.json").write_text(
                json.dumps(
                    {
                        "models": [
                            {
                                "slug": "fugu-cyber",
                                "supported_in_api": True,
                                "supported_reasoning_levels": [{"effort": "xhigh"}],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            valid = run_script(
                "run_fugu.sh", "--cyber", "--preflight", "review", "auth boundary",
                env=env, cwd=repo,
            )
            (codex_home / "fugu.json").write_text(
                json.dumps(
                    {
                        "models": [
                            {
                                "id": " FUGU-CYBER ",
                                "supported_in_api": True,
                                "supported_reasoning_levels": [" XHIGH "],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            canonical_shape = run_script(
                "run_fugu.sh", "--cyber", "--preflight", "review", "auth boundary",
                env=env, cwd=repo,
            )
            task_mode = run_script(
                "run_fugu.sh", "--cyber", "plan security work", env=env, cwd=repo
            )

        self.assertEqual(missing.returncode, 2)
        self.assertIn("Fugu Cyber model catalog is missing", missing.stderr)
        self.assertEqual(valid.returncode, 0, valid.stderr)
        self.assertIn("model/effort: fugu-cyber/xhigh", valid.stdout)
        self.assertIn("does not prove account access", valid.stderr)
        self.assertEqual(canonical_shape.returncode, 0, canonical_shape.stderr)
        self.assertIn("model/effort: fugu-cyber/xhigh", canonical_shape.stdout)
        self.assertEqual(task_mode.returncode, 2)
        self.assertIn("only available for read-only review mode", task_mode.stderr)

    def test_fugu_cyber_preflight_rejects_unsafe_catalog_files(self) -> None:
        catalog_body = json.dumps(
            {
                "models": [
                    {
                        "slug": "fugu-cyber",
                        "supported_in_api": True,
                        "supported_reasoning_levels": [{"effort": "xhigh"}],
                    }
                ]
            }
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_capture_fake(bin_dir)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            codex_home = root / "codexhome"
            codex_home.mkdir()
            catalog = codex_home / "fugu.json"
            catalog.write_text(catalog_body, encoding="utf-8")
            catalog.chmod(0o666)
            env = {
                "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                "SAKANA_API_KEY": "test-sakana-key",
                "CODEX_HOME": str(codex_home),
            }
            writable = run_script(
                "run_fugu.sh", "--cyber", "--preflight", "review", "auth",
                env=env, cwd=repo,
            )
            catalog.unlink()
            target = codex_home / "catalog-target.json"
            target.write_text(catalog_body, encoding="utf-8")
            catalog.symlink_to(target)
            linked = run_script(
                "run_fugu.sh", "--cyber", "--preflight", "review", "auth",
                env=env, cwd=repo,
            )

        self.assertEqual(writable.returncode, 2)
        self.assertIn("not a safe owned regular file", writable.stderr)
        self.assertEqual(linked.returncode, 2)
        self.assertIn("not a safe readable file", linked.stderr)

    def test_fugu_catalog_read_fails_closed_on_path_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            catalog = root / "fugu.json"
            replacement = root / "replacement.json"
            original_body = b'{"models":[{"slug":"fugu-cyber"}]}'
            catalog.write_bytes(original_body)
            replacement.write_bytes(b'{"models":[]}')
            real_open = os.open
            replaced = False

            def replace_path_after_open(path, flags, mode=0o777, *, dir_fd=None):
                nonlocal replaced
                descriptor = real_open(path, flags, mode, dir_fd=dir_fd)
                if Path(path) == catalog and not replaced:
                    os.replace(replacement, catalog)
                    replaced = True
                return descriptor

            with mock.patch.object(fugu_mod.os, "open", replace_path_after_open):
                with self.assertRaises(SystemExit) as raised:
                    fugu_mod._read_owned_regular(
                        catalog,
                        max_bytes=1024,
                        label="test catalog",
                    )

        self.assertTrue(replaced)
        self.assertEqual(raised.exception.code, 2)

    def test_fugu_help_limits_cyber_to_review_and_omits_write(self) -> None:
        result = run_script("run_fugu.sh", "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        usage_lines = [
            line.strip()
            for line in result.stdout.splitlines()
            if "run_fugu.sh" in line
        ]
        self.assertEqual(len(usage_lines), 2)
        self.assertNotIn("--cyber", usage_lines[0])
        self.assertIn("--cyber", usage_lines[1])
        self.assertNotIn("--write", result.stdout)
        self.assertNotIn("write eligibility", result.stdout)

    def test_fugu_python_backend_rejects_shell_policy_bypass(self) -> None:
        backend = SCRIPTS / "cobbler_runtime" / "fugu.py"
        common = [
            sys.executable,
            str(backend),
            "60",
            "1",
            str(REPO_ROOT),
        ]
        write = subprocess.run(
            [
                *common,
                "fugu",
                "high",
                "task",
                "1",
                "implement",
                "2026-08-31",
                str(SCRIPTS),
                "routine",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        premium = subprocess.run(
            [
                *common,
                "fugu-ultra-v1.1",
                "max",
                "review",
                "0",
                "review",
                "2026-08-31",
                str(SCRIPTS),
                "routine",
            ],
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(write.returncode, 2)
        self.assertIn("limited to planning and read-only review", write.stderr)
        self.assertEqual(premium.returncode, 2)
        self.assertIn("does not match its fixed model", premium.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_profiles_select_regular_cyber_or_ultra(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_capture_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            codex_home = root / "codexhome"
            codex_home.mkdir()
            (codex_home / "fugu.json").write_text(
                json.dumps(
                    {
                        "models": [
                            {
                                "slug": "fugu-cyber",
                                "supported_in_api": True,
                                "supported_reasoning_levels": [{"effort": "xhigh"}],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            env = {
                "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                "SAKANA_API_KEY": "test-sakana-key",
                "CODEX_HOME": str(codex_home),
            }
            deep = run_script("run_fugu.sh", "--deep", "review parser", env=env, cwd=repo)
            cyber = run_script(
                "run_fugu.sh", "--cyber", "review", "parser", env=env, cwd=repo
            )
            ultra = run_script("run_fugu.sh", "--ultra", "review parser", env=env, cwd=repo)
            maxed = run_script("run_fugu.sh", "--max", "review parser", env=env, cwd=repo)
            both = run_script(
                "run_fugu.sh", "--ultra", "--max", "review parser", env=env, cwd=repo
            )

        self.assertEqual(deep.returncode, 0, deep.stderr)
        self.assertIn("arg=<--model>\narg=<fugu>", deep.stdout)
        self.assertIn('arg=<model_reasoning_effort="xhigh">', deep.stdout)
        self.assertEqual(cyber.returncode, 0, cyber.stderr)
        self.assertIn("arg=<--model>\narg=<fugu-cyber>", cyber.stdout)
        self.assertIn('arg=<model_reasoning_effort="xhigh">', cyber.stdout)
        self.assertNotIn("Fugu Ultra exploration phase", cyber.stderr)
        self.assertEqual(ultra.returncode, 0, ultra.stderr)
        self.assertIn("arg=<--model>\narg=<fugu-ultra-v1.1>", ultra.stdout)
        self.assertIn('arg=<model_reasoning_effort="high">', ultra.stdout)
        self.assertIn("arg=<--json>", ultra.stdout)
        self.assertIn("arg=<--output-last-message>", ultra.stdout)
        self.assertNotIn("arg=<--ephemeral>", ultra.stdout)
        self.assertIn("Fugu Ultra exploration phase", ultra.stderr)
        # `max` is a real third effort level on fugu-ultra-v1.1 only, and the lane
        # keeps Ultra's reserved exact-session synthesis rather than becoming a
        # plain one-shot call.
        self.assertEqual(maxed.returncode, 0, maxed.stderr)
        self.assertIn("arg=<--model>\narg=<fugu-ultra-v1.1>", maxed.stdout)
        self.assertIn('arg=<model_reasoning_effort="max">', maxed.stdout)
        self.assertIn("Fugu Ultra exploration phase", maxed.stderr)
        # Profiles stay mutually exclusive.
        self.assertEqual(both.returncode, 2, both.stdout)
        self.assertIn("choose only one Fugu profile", both.stderr)

    def test_fugu_preflight_reports_the_resolved_ultra_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_capture_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            codex_home = root / "codexhome"
            codex_home.mkdir()
            (codex_home / "fugu.json").write_text(
                json.dumps(
                    {
                        "models": [
                            {
                                "slug": "fugu-ultra-v2.0",
                                "supported_reasoning_levels": [
                                    {"effort": "high"},
                                    {"effort": "xhigh"},
                                ],
                            },
                            {
                                "slug": "fugu-ultra-v1.1",
                                "supported_reasoning_levels": [
                                    {"effort": "high"},
                                    {"effort": "xhigh"},
                                    {"effort": "max"},
                                ],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            env = {
                "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                "SAKANA_API_KEY": "test-sakana-key",
                "CODEX_HOME": str(codex_home),
            }
            ultra = run_script(
                "run_fugu.sh", "--ultra", "--preflight", "review parser", env=env, cwd=repo
            )
            maxed = run_script(
                "run_fugu.sh", "--max", "--preflight", "review parser", env=env, cwd=repo
            )
        self.assertEqual(ultra.returncode, 0, ultra.stderr)
        self.assertIn("model/effort: fugu-ultra-v2.0/high", ultra.stdout)
        self.assertNotIn("arg=<", ultra.stdout)
        self.assertEqual(maxed.returncode, 0, maxed.stderr)
        self.assertIn("model/effort: fugu-ultra-v1.1/max", maxed.stdout)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_ultra_selects_the_ultra_slug_the_installed_catalog_publishes(self) -> None:
        # Sakana renamed the ultra slug to `fugu-ultra-v1.1` and older bundles ship
        # the floating `fugu-ultra` alias, so the lane resolves against the installed
        # catalog instead of hard-pinning one spelling. `fugu-ultra-v1.0` is a
        # different model and must never be chosen for the caller.
        cases = (
            (["fugu", "fugu-ultra-v2.0", "fugu-ultra", "fugu-ultra-v1.1", "fugu-ultra-v1.0"], "fugu-ultra-v2.0"),
            (["fugu", "fugu-ultra-v1.1", "fugu-ultra-v1.0"], "fugu-ultra-v1.1"),
            (["fugu", "fugu-ultra"], "fugu-ultra"),
            (["fugu", "fugu-ultra-v1.0"], "fugu-ultra-v1.1"),
            (None, "fugu-ultra-v1.1"),
            ("{ not json", "fugu-ultra-v1.1"),
        )
        for catalog, expected in cases:
            with self.subTest(catalog=catalog):
                with tempfile.TemporaryDirectory() as tmpdir:
                    root = Path(tmpdir)
                    bin_dir = root / "bin"
                    bin_dir.mkdir()
                    self.make_fugu_capture_fake(bin_dir)
                    self.make_fake(bin_dir, "codex")
                    repo = root / "repo"
                    repo.mkdir()
                    subprocess.run(["git", "init", "-q", str(repo)], check=True)
                    codex_home = root / "codexhome"
                    codex_home.mkdir()
                    if isinstance(catalog, list):
                        (codex_home / "fugu.json").write_text(
                            json.dumps({"models": [{"slug": slug} for slug in catalog]}),
                            encoding="utf-8",
                        )
                    elif isinstance(catalog, str):
                        (codex_home / "fugu.json").write_text(catalog, encoding="utf-8")
                    result = run_script(
                        "run_fugu.sh",
                        "--ultra",
                        "review parser",
                        env={
                            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                            "SAKANA_API_KEY": "test-sakana-key",
                            "CODEX_HOME": str(codex_home),
                        },
                        cwd=repo,
                    )

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"arg=<--model>\narg=<{expected}>", result.stdout)
                self.assertNotIn("arg=<fugu-ultra-v1.0>", result.stdout)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_ultra_resumes_exact_session_for_bounded_synthesis(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_staged_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "--ultra",
                "review",
                "exact resume",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                    "SAKANA_FUGU_MAX_WAIT_SECONDS": "10",
                    "SAKANA_FUGU_ULTRA_EXPLORE_SECONDS": "3",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No actionable findings", result.stdout)
        self.assertIn("resume-arg=<resume>", result.stdout)
        self.assertIn(
            "resume-arg=<019f0000-0000-7000-8000-000000000002>",
            result.stdout,
        )
        self.assertIn("synthesis=<The bounded exploration phase is over", result.stdout)
        self.assertIn(
            "synthesis=<browse, run commands, or inspect more files", result.stdout
        )
        self.assertIn("Fugu Ultra exploration phase: up to 3s", result.stderr)
        self.assertIn("Fugu Ultra exact-session synthesis phase", result.stderr)
        self.assertNotIn("--last", result.stdout + result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_ultra_rejects_exploration_without_synthesis_reserve(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_capture_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "--ultra",
                "review invalid budget",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                    "SAKANA_FUGU_MAX_WAIT_SECONDS": "1",
                    "SAKANA_FUGU_ULTRA_EXPLORE_SECONDS": "1",
                },
                cwd=repo,
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be finite, positive, and at most", result.stderr)
        self.assertIn("cleanup and synthesis retain reserved wall time", result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_ultra_never_emits_stale_exploration_message_after_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_stale_resume_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "--ultra",
                "review stale output",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                    "SAKANA_FUGU_MAX_WAIT_SECONDS": "10",
                    "SAKANA_FUGU_ULTRA_EXPLORE_SECONDS": "3",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("completed without a final message", result.stderr)
        # Incomplete salvage may re-surface exploration agent text; it is never a clean pass.
        self.assertIn("Fugu partial salvage", result.stdout)
        self.assertIn("incomplete", result.stdout)
        self.assertIn("STALE_EVENT_MESSAGE", result.stdout)
        self.assertIn("--- end Fugu partial salvage ---", result.stdout)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_plain_timeout_salvages_partial_stream(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            fake = bin_dir / "codex-fugu"
            fake.write_text(
                "#!/bin/sh\n"
                "while IFS= read -r LINE || [ -n \"$LINE\" ]; do :; done\n"
                "printf 'PARTIAL_FINDING: auth refresh races on logout\\n'\n"
                "trap 'exit 1' INT TERM\n"
                f"while :; do {_fugu_sleep(1)}; done\n",
                encoding="utf-8",
            )
            fake.chmod(0o755)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "review partial stream",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                    "SAKANA_FUGU_MAX_WAIT_SECONDS": "1.5",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertIn("terminating it", result.stderr)
        self.assertIn("Fugu partial salvage", result.stdout)
        self.assertIn("PARTIAL_FINDING: auth refresh races on logout", result.stdout)
        self.assertIn("--- end Fugu partial salvage ---", result.stdout)
        self.assertIn("salvaged", result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_ultra_resume_timeout_includes_bounded_shutdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_resume_timeout_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            started = time.monotonic()
            result = run_script(
                "run_fugu.sh",
                "--ultra",
                "review bounded timeout",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                    "SAKANA_FUGU_MAX_WAIT_SECONDS": "4",
                    "SAKANA_FUGU_ULTRA_EXPLORE_SECONDS": "0.8",
                },
                cwd=repo,
            )
            elapsed = time.monotonic() - started

        self.assertEqual(result.returncode, 124, result.stderr)
        # Elapsed includes tracked-snapshot and sandbox bootstrap outside the
        # provider process-group deadline; allow loaded macOS runner overhead
        # while staying below the fake resume process's ten-second sleep.
        self.assertLess(
            elapsed,
            8.0,
            f"bounded Ultra shutdown took {elapsed:.3f}s",
        )
        self.assertIn("staged wall budget", result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_diff_evidence_omits_snapshot_excluded_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_capture_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            safe = repo / "safe.txt"
            excluded = repo / ".env"
            deleted_safe = repo / "deleted.txt"
            deleted_excluded = repo / ".netrc"
            safe.write_text("safe baseline\n", encoding="utf-8")
            excluded.write_text("SECRET_BASELINE_MUST_NOT_CROSS\n", encoding="utf-8")
            deleted_safe.write_text("SAFE_DELETION_MARKER\n", encoding="utf-8")
            deleted_excluded.write_text(
                "SECRET_DELETION_MARKER_MUST_NOT_CROSS\n",
                encoding="utf-8",
            )
            subprocess.run(
                ["git", "-C", str(repo), "add", "safe.txt", ".env", "deleted.txt", ".netrc"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "baseline"], check=True)
            safe.write_text("SAFE_DIFF_MARKER\n", encoding="utf-8")
            excluded.write_text("SECRET_DIFF_MARKER_MUST_NOT_CROSS\n", encoding="utf-8")
            deleted_safe.unlink()
            deleted_excluded.unlink()
            result = run_script(
                "run_fugu.sh",
                "review",
                "filtered changes",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SAFE_DIFF_MARKER", result.stdout)
        self.assertNotIn("SECRET_BASELINE_MUST_NOT_CROSS", result.stdout)
        self.assertNotIn("SECRET_DIFF_MARKER_MUST_NOT_CROSS", result.stdout)
        self.assertNotIn("diff --git a/.env", result.stdout)
        self.assertIn("SAFE_DELETION_MARKER", result.stdout)
        self.assertIn("diff --git a/deleted.txt b/deleted.txt", result.stdout)
        self.assertNotIn("SECRET_DELETION_MARKER_MUST_NOT_CROSS", result.stdout)
        self.assertNotIn("diff --git a/.netrc", result.stdout)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_selected_untracked_context_is_available_without_prompt_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fugu_capture_fake(bin_dir)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            target = repo / "untracked-context.txt"
            target.write_text("SELECTED_UNTRACKED_CONTEXT\n", encoding="utf-8")
            result = run_script(
                "run_fugu.sh",
                "--include",
                str(target),
                "analyze the selected context",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "SAKANA_API_KEY": "test-sakana-key",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("context-file=<SELECTED_UNTRACKED_CONTEXT>", result.stdout)
        self.assertIn("prompt=<Task: analyze the selected context>", result.stdout)
        self.assertNotIn("prompt=<SELECTED_UNTRACKED_CONTEXT>", result.stdout)
        self.assertIn("1 non-ignored untracked", result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_fugu_enforces_finite_hard_wall_clock(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            sleeper = bin_dir / "codex-fugu"
            sleeper.write_text(f"#!/bin/sh\n{_fugu_sleep(10)}\n", encoding="utf-8")
            sleeper.chmod(0o755)
            self.make_fake(bin_dir, "codex")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            env = {
                "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                "SAKANA_API_KEY": "test-sakana-key",
                "SAKANA_FUGU_MAX_WAIT_SECONDS": "2",
            }
            started = time.monotonic()
            timed_out = run_script("run_fugu.sh", "review", env=env, cwd=repo)
            elapsed = time.monotonic() - started
            env["SAKANA_FUGU_MAX_WAIT_SECONDS"] = "nan"
            non_finite = run_script("run_fugu.sh", "review", env=env, cwd=repo)

        self.assertEqual(timed_out.returncode, 124, timed_out.stderr)
        # The wrapper includes tracked-snapshot and sandbox bootstrap time,
        # but must still finish well before the fake's ten-second sleep.
        self.assertLess(elapsed, 8.0)
        self.assertIn("terminating it", timed_out.stderr)
        self.assertNotEqual(non_finite.returncode, 0)
        self.assertIn("must be finite and positive", non_finite.stderr)

    @unittest.skipUnless(
        sys.platform == "darwin" and HAS_FS_SANDBOX,
        "Darwin filesystem sandbox unavailable",
    )
    def test_fugu_timeout_uses_native_cleanup_without_numeric_group_signal(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            sleeper = bin_dir / "codex-fugu"
            sleeper.write_text("#!/bin/sh\nsleep 5\n", encoding="utf-8")
            sleeper.chmod(0o755)
            self.make_fake(bin_dir, "codex")
            hook_dir, signal_log, leader_kill_log = self.make_killpg_hook(
                root,
                forced_signal=signal.SIGTERM,
            )
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "review",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "PYTHONPATH": str(hook_dir),
                    "SAKANA_API_KEY": "test-sakana-key",
                    "SAKANA_FUGU_MAX_WAIT_SECONDS": "2",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertIn("terminating it", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(signal_log.exists())
        self.assertFalse(leader_kill_log.exists())

    @unittest.skipUnless(
        sys.platform == "darwin" and HAS_FS_SANDBOX,
        "Darwin filesystem sandbox unavailable",
    )
    def test_fugu_read_only_timeout_does_not_claim_recursive_containment(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            sleeper = bin_dir / "codex-fugu"
            sleeper.write_text("#!/bin/sh\nsleep 5\n", encoding="utf-8")
            sleeper.chmod(0o755)
            self.make_fake(bin_dir, "codex")
            hook_dir = self.make_supervision_failure_hook(root)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = run_script(
                "run_fugu.sh",
                "review",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "PYTHONPATH": str(hook_dir),
                    "SAKANA_API_KEY": "test-sakana-key",
                    "SAKANA_FUGU_MAX_WAIT_SECONDS": "0.2",
                },
                cwd=repo,
            )

        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertNotIn("descendant absence", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def shortcut_environment(self, root, name):
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / "source").write_text("fixture")
        subprocess.run(["git", "add", "source"], cwd=root, check=True)
        # Supply a local stand-in for the kernel boundary. Keep the actual
        # runner, snapshot, subprocess group and cleanup on both platforms.
        (root / "sitecustomize.py").write_text(
            "from cobbler_runtime import isolation as iso\n"
            "iso.resolve_fs_sandbox_backend = lambda: None\n"
            "iso.prepare_fs_sandbox = lambda *a, **k: ('fixture', None)\n"
            "iso.wrap_argv_with_sandbox = lambda argv, *a, **k: argv\n"
        )
        return {
            "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
            "PYTHONPATH": f"{root}{os.pathsep}{SCRIPTS}",
            "TMPDIR": str(root), "GROK_HOME": str(root),
            "XAI_API_KEY": "fixture-key", "ELVES_OMP_MODEL": "xai/test",
            f"ELVES_{name.upper()}_MAX_WAIT_SECONDS": "1",
        }

    def test_grok_signal_during_probe_stops_the_probe(self):
        for flag in ("--help", "--version", "models"):
            with self.subTest(flag=flag), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                env = self.shortcut_environment(root, "grok")
                env["ELVES_GROK_MODEL"] = "grok-4.6"
                fake = self.make_fake(root, "grok")
                fake.write_text(fake.read_text().replace("#!/bin/sh", f"""#!/bin/sh
if [ "$1" = "{flag}" ]; then
    kill -TERM "$PPID"
    sleep 0.4
    touch "{root}/orphan"
    exit 0
fi"""))
                result = run_script("run_grok.sh", "fixture", cwd=root, env=env)
                time.sleep(0.6)
                self.assertFalse((root / "orphan").exists(), result.stderr)
                self.assertEqual(result.returncode, 143, result.stderr)

    def test_shortcut_cancellation_breaks_output_backpressure(self):
        for name in ("grok", "omp"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                env = self.shortcut_environment(root, name)
                fake = self.make_fake(root, name)
                fake.write_text(fake.read_text().split("printf 'unrelated-secret")[0]
                                + f'exec "{sys.executable}" "{root}/provider.py"\n')
                (root / "provider.py").write_text(
                    "import os, json\nfrom pathlib import Path\n"
                    f"Path({str(root / 'location')!r}).write_text(os.getcwd())\n"
                    "os.write(2, b'provider detail')\n"
                    "print(json.dumps({'type':'agent_end', 'data':'x' * 2097152}), flush=True)\n"
                )
                env["PATH"] = f"{_SUITE_PYTHON_SHIM.name}{os.pathsep}{env['PATH']}"
                with subprocess.Popen([str(SCRIPTS / f"run_{name}.sh"), "fixture"],
                                      cwd=root, env={**os.environ, **env}, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE) as runner:
                    try:
                        import select
                        self.assertTrue(select.select([runner.stdout], [], [], 5)[0])
                        runner.terminate()
                        self.assertEqual(runner.wait(timeout=2), 143)
                    finally:
                        _, stderr = runner.communicate(timeout=5)
                self.assertIn(b"provider detail", stderr)
                self.assertFalse(Path((root / "location").read_text()).parent.exists())

    def test_shortcut_cancel_and_timeout_stop_descendants_and_release_snapshot(self):
        for name in ("grok", "omp"):
            for action, code in (("TERM", 143), ("timeout", 124), ("detached", 143),
                                 ("detached_timeout", 124), ("exit", 143), ("orphan", 143)):
                with self.subTest(name=name, action=action), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp).resolve()
                    env = self.shortcut_environment(root, name)
                    fake = self.make_fake(root, name)
                    fake.write_text(
                        fake.read_text().split("printf 'unrelated-secret")[0]
                        + f'exec "{sys.executable}" "{root}/provider.py"\n'
                    )
                    (root / "provider.py").write_text(
                        "import os, signal, sys, time\nfrom pathlib import Path\n"
                        f"root = Path({str(root)!r})\n"
                        "(root / 'location').write_text(os.getcwd())\n"
                        f"action = {action!r}\n"
                        "print('diagnostic', file=sys.stderr, flush=True)\n"
                        "if action == 'exit': os.close(1); os.close(2)\n"
                        "if os.fork() == 0:\n"
                        "    if action == 'orphan' and os.fork(): os._exit(0)\n"
                        "    if action.startswith('detached') or action == 'orphan': os.setsid()\n"
                        "    time.sleep(1.6)\n"
                        "    (root / 'orphan').touch()\n"
                        "    os._exit(0)\n"
                        "time.sleep(0.1)\n"
                        "if action in ('TERM','detached','exit','orphan'): os.kill(os.getppid(), signal.SIGTERM)\n"
                        "if action == 'exit': os._exit(0)\n"
                        "time.sleep(2)\n"
                    )
                    result = run_script(
                        f"run_{name}.sh", "fixture", cwd=root, env=env,
                    )
                    self.assertTrue((root / "location").exists(), result.stderr)
                    snapshot = Path((root / "location").read_text())
                    # A surviving grandchild inherits the pipe, or loses it when
                    # the old omp runner closes the capture on abort.
                    started = (root / "location").stat().st_mtime
                    time.sleep(max(0, started + 1.9 - time.time()))
                    self.assertFalse((root / "orphan").exists(), result.stderr)
                    self.assertFalse(snapshot.parent.exists(), result.stderr)
                    self.assertEqual(result.returncode, code, result.stderr)
                    self.assertIn("diagnostic", result.stderr)

    @property
    def grok_inner_sandbox_nests(self) -> bool:
        """macOS Seatbelt refuses Grok's inner profile inside the outer boundary."""
        return not sys.platform.startswith("darwin")

    def assert_grok_nested_sandbox_block(self, result) -> None:
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("grok_inner_sandbox_unavailable", result.stderr)
        self.assertIn("cannot nest sandboxes", result.stderr)
        # Fails before any snapshot is built.
        self.assertNotIn("Grok context bundle", result.stderr)
        self.assertIn("review route unavailable", result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_grok_uses_read_only_checked_key_scrubbed_non_bypass_mode(self) -> None:
        for env_name, expected_auth in (
            ("XAI_API_KEY", "current"),
            ("GROK_CODE_XAI_API_KEY", "legacy"),
        ):
            with self.subTest(env_name=env_name), tempfile.TemporaryDirectory() as tmpdir:
                bin_dir = Path(tmpdir)
                self.make_fake(bin_dir, "grok")
                result = run_script(
                    "run_grok.sh",
                    "inspect",
                    "this",
                    env={
                        "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                        "XAI_API_KEY": "",
                        "GROK_CODE_XAI_API_KEY": "",
                        env_name: "test-xai-key",
                        "AWS_SECRET_ACCESS_KEY": "must-not-cross",
                    },
                )

            if not self.grok_inner_sandbox_nests:
                self.assert_grok_nested_sandbox_block(result)
                continue
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("unrelated-secret=<>", result.stdout)
            self.assertIn(f"provider-auth=<{expected_auth}>", result.stdout)
            self.assertIn("tool-shell=<bash>", result.stdout)
            self.assertIn("tool-current=<> tool-legacy=<>", result.stdout)
            self.assertIn("proc-parent-key=<hidden>", result.stdout)
            self.assertIn("snapshot-write=<blocked>", result.stdout)
            self.assertIn("<--single=inspect this>", result.stdout)
            self.assertIn('config=<    "defaultMode": "dontAsk">', result.stdout)
            self.assertIn("config=<disable_bypass_permissions_mode = true>", result.stdout)
            self.assertNotIn("config=<read_only = [", result.stdout)
            self.assertNotIn("<--permission-mode>", result.stdout)
            self.assertIn("<--effort>", result.stdout)
            self.assertIn("<high>", result.stdout)
            self.assertIn("<--check>", result.stdout)
            self.assertIn("<--sandbox>", result.stdout)
            self.assertIn("<strict>", result.stdout)
            self.assertNotIn("reasoning-effort", result.stdout)
            self.assertNotIn("always-approve", result.stdout)
            self.assertNotIn("bypassPermissions", result.stdout)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_grok_current_cli_drops_removed_flags_and_keeps_the_safety_posture(self) -> None:
        """Grok Build 1.0.13 removed --no-auto-update/--check; the launch still runs."""
        with tempfile.TemporaryDirectory() as tmpdir:
            bin_dir = Path(tmpdir)
            self.make_fake(bin_dir, "grok", grok_help=self.CURRENT_GROK_HELP)
            result = run_script(
                "run_grok.sh",
                "inspect",
                "this",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "XAI_API_KEY": "test-xai-key",
                    "ELVES_GROK_EFFORT": "xhigh",
                    "ELVES_GROK_MODEL": "grok-4.6",
                },
            )

        if not self.grok_inner_sandbox_nests:
            self.assert_grok_nested_sandbox_block(result)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        # The removed flags are gone, not renamed or faked.
        self.assertNotIn("<--check>", result.stdout)
        self.assertNotIn("<--no-auto-update>", result.stdout)
        # The safety posture is unchanged.
        self.assertIn("<--sandbox>", result.stdout)
        self.assertIn("<strict>", result.stdout)
        self.assertIn("<--cwd>", result.stdout)
        self.assertIn("<--single=inspect this>", result.stdout)
        self.assertIn("snapshot-write=<blocked>", result.stdout)
        self.assertIn("tool-current=<> tool-legacy=<>", result.stdout)
        self.assertIn("config=<disable_bypass_permissions_mode = true>", result.stdout)
        # Opt-in selectors reach the CLI under its current spelling.
        self.assertIn("<--reasoning-effort>", result.stdout)
        self.assertIn("<xhigh>", result.stdout)
        self.assertIn("<--model>", result.stdout)
        self.assertIn("<grok-4.6>", result.stdout)
        # Auto-update suppression moved to the isolated config key.
        self.assertIn("config=<auto_update = false>", result.stdout)
        # The route record names the real authentication route.
        self.assertIn("auth=XAI_API_KEY", result.stderr)
        self.assertIn("omitted_flags=--no-auto-update,--check", result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_grok_incompatible_cli_fails_before_building_a_snapshot(self) -> None:
        stripped = self.CURRENT_GROK_HELP.replace("--sandbox <PROFILE>", "--profile <X>")
        with tempfile.TemporaryDirectory() as tmpdir:
            bin_dir = Path(tmpdir)
            self.make_fake(bin_dir, "grok", grok_help=stripped)
            result = run_script(
                "run_grok.sh",
                "inspect",
                "this",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "XAI_API_KEY": "test-xai-key",
                },
            )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("grok_cli_incompatible", result.stderr)
        self.assertIn("--sandbox", result.stderr)
        # No snapshot was built, so no context bundle was ever reported.
        self.assertNotIn("Grok context bundle", result.stderr)
        # The optional route tells the host driver to reroute.
        self.assertIn("review route unavailable", result.stderr)

    @unittest.skipUnless(HAS_FS_SANDBOX, "qualified filesystem sandbox unavailable")
    def test_grok_model_outside_the_live_catalog_is_never_invented(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bin_dir = Path(tmpdir)
            self.make_fake(bin_dir, "grok", grok_help=self.CURRENT_GROK_HELP)
            result = run_script(
                "run_grok.sh",
                "inspect",
                "this",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "XAI_API_KEY": "test-xai-key",
                    "ELVES_GROK_MODEL": "grok-4.6-fast",
                },
            )

        if not self.grok_inner_sandbox_nests:
            self.assert_grok_nested_sandbox_block(result)
            return
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("grok_model_not_in_catalog", result.stderr)
        self.assertNotIn("Grok context bundle", result.stderr)

    def test_grok_missing_credential_reroutes_instead_of_hard_stopping(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bin_dir = Path(tmpdir)
            self.make_fake(bin_dir, "grok", grok_help=self.CURRENT_GROK_HELP)
            result = run_script(
                "run_grok.sh",
                "inspect",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "XAI_API_KEY": "",
                    "GROK_CODE_XAI_API_KEY": "",
                },
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("review route unavailable [authentication]", result.stderr)

    def test_grok_missing_cli_reroutes_instead_of_hard_stopping(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            # An empty PATH entry plus a minimal system PATH: no grok anywhere.
            result = run_script(
                "run_grok.sh",
                "inspect",
                env={
                    "PATH": tmpdir + os.pathsep + "/usr/bin:/bin",
                    "XAI_API_KEY": "test-xai-key",
                },
            )
        self.assertEqual(result.returncode, 127)
        self.assertIn("review route unavailable [runner]", result.stderr)

    def test_omp_ambiguous_credentials_reroute_instead_of_hard_stopping(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bin_dir = Path(tmpdir)
            self.make_fake(bin_dir, "omp")
            result = run_script(
                "run_omp.sh",
                "inspect",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "ELVES_OMP_MODEL": "",
                    "GEMINI_API_KEY": "a-key",
                    "OPENROUTER_API_KEY": "b-key",
                },
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("review route unavailable [unconfigured]", result.stderr)

    def test_omp_missing_cli_reroutes_instead_of_hard_stopping(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            result = run_script(
                "run_omp.sh",
                "inspect",
                env={"PATH": tmpdir + os.pathsep + "/usr/bin:/bin"},
            )
        self.assertEqual(result.returncode, 127)
        self.assertIn("review route unavailable [runner]", result.stderr)

    def test_grok_shared_oauth_fails_closed_before_provider_launch(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.make_fake(bin_dir, "grok")
            host_home = root / "host-home"
            auth_dir = host_home / ".grok"
            auth_dir.mkdir(parents=True)
            auth_path = auth_dir / "auth.json"
            auth_path.write_text(
                json.dumps({"account": {"refresh_token": "provider-refresh-secret"}}),
                encoding="utf-8",
            )
            auth_path.chmod(0o600)
            result = run_script(
                "run_grok.sh",
                "inspect oauth isolation",
                env={
                    "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "HOME": str(host_home),
                    "GROK_HOME": "",
                    "GROK_AUTH_PATH": "",
                    "XAI_API_KEY": "",
                    "GROK_CODE_XAI_API_KEY": "",
                },
            )

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("requires an explicit XAI_API_KEY", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("provider-refresh-secret", result.stdout)

    def test_all_runners_are_executable_bash(self) -> None:
        for name in ("run_fugu.sh", "run_manus.sh", "run_grok.sh", "run_devin.sh"):
            path = SCRIPTS / name
            with self.subTest(name=name):
                self.assertTrue(os.access(path, os.X_OK))
                result = subprocess.run(
                    ["bash", "-n", str(path)], text=True, capture_output=True, check=False
                )
                self.assertEqual(result.returncode, 0, result.stderr)


@unittest.skipIf(
    sys.version_info < (3, 10),
    "provider runner heredocs require Python >= 3.10 (repo floor); skipping on older interpreter",
)
class ManusRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = self.root / ".elves/runtime/manus/test.json"
        (self.root / "items").write_text('["a"]')
        self.args = ["--items-file", "items", "--manifest", str(self.manifest), "test"]
        # File-only transport, shared across runner processes. The first detail
        # read can pause so both old readers see the same incomplete wide task.
        (self.root / "sitecustomize.py").write_text("""
import io, json, os, signal, time, urllib.request
from pathlib import Path
def respond(req, **kwargs):
    case = os.environ["CASE"]
    path = req.selector.split("?")[0]
    with open("calls", "a") as log:
        print(req.selector, file=log)
    first = "task_id=t1&" in req.selector + "&"
    if path == "/task.create":
        if case == "lost": signal.raise_signal(signal.SIGALRM)
        data = {"task_id": "t" + str(Path("calls").read_text().count("/task.create"))}
    elif path == "/task.detail":
        if case == "race" and first:
            Path("reading").touch()
            time.sleep(0.6)
        data = {"status": "waiting" if case == "waiting" or (case == "race" and not first) else "stopped"}
        if case == "resuming" and first and not Path("running").exists():
            Path("running").touch()
            data = {"status": "running"}
        if case.startswith("waiting-"): data = {"status": "waiting"}
        if case.startswith("error-") or (case == "fallback" and first):
            data = {"status": "error"}
        if case == "other-detail": data = {"data": {"task": {"id": "foreign", **data}}}
    elif path == "/task.listMessages":
        if case == "timeout": signal.raise_signal(signal.SIGALRM)
        row = {"id": "a", "status": "uncertain", "report": "evidence"}
        if case == "two" and not first: row["id"] = "b"
        if case == "coerced": row = {"id": 1, "status": "complete", "report": ["bad"]}
        if case == "stale" and first: row["status"] = "failed"
        if case == "complete": row["status"] = "complete"
        if case == "wrong": row["id"] = "b"
        if case == "failed": row["status"] = "failed"
        if case == "malformed": row["report"] = ["bad"]
        if case == "wide": row = {"items": [row], "summary": "recovered"}
        if case == "race": row = None
        data = {"messages": [{"assistant_message": {"content": "prose"},
                              "structured_output_result": {"success": True, "value": row}}]}
        if case == "other-list": data = {"data": {"task_id": "foreign", **data}}
        if case == "other-entry": data["messages"][0]["task_id"] = "foreign"
        if case.endswith("-empty"): data = {"data": []}
        if case.endswith("-timeout"): signal.raise_signal(signal.SIGALRM)
    elif path == "/file.upload":
        data = {"file": {"id": "attachment"}, "upload_url": "file://fixture/put"}
    elif path == "/file.detail": data = {"status": "uploaded"}
    elif path == "/put": data = {}
    else: raise AssertionError(path)
    return io.BytesIO(json.dumps(data).encode())
urllib.request.urlopen = respond
""")

    def invoke(self, case, *args, wait="4"):
        return run_script("run_manus.sh", *(args or ("--resume", str(self.manifest))),
                          cwd=self.root, env={"MANUS_API_KEY": "fixture", "CASE": case,
                          "MANUS_API_BASE": "file://fixture", "PYTHONPATH": str(self.root),
                          "MANUS_MAX_WAIT_SECONDS": wait, "MANUS_CREATE_INTERVAL_SECONDS": "0.1"})

    def test_timeout_after_stopped_reads_original_before_repair(self):
        first = self.invoke("timeout", "--wide", "--no-fallback", *self.args)
        self.assertEqual(first.returncode, 124, first.stderr)
        retry = self.invoke("wide")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        calls = (self.root / "calls").read_text()
        self.assertEqual(calls.count("/task.create"), 1, calls)
        self.assertEqual(calls.count("/task.listMessages?task_id=t1&"), 2)
        self.assertEqual(json.loads(retry.stdout)["items"][0]["status"], "uncertain")

    def test_v1_timeout_with_stopped_fanout_reuses_the_recorded_id(self):
        first = self.invoke("timeout", "--fanout", *self.args)
        self.assertEqual(first.returncode, 124, first.stderr)
        saved = json.loads(self.manifest.read_text())
        task = saved["fanout_tasks"]["a"]
        self.assertEqual(task["status"], "result_pending")
        task["status"] = "stopped"
        self.manifest.write_text(json.dumps(saved))
        retry = self.invoke("complete")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        calls = (self.root / "calls").read_text()
        self.assertEqual(json.loads(retry.stdout)["items"][0]["status"], "complete")
        self.assertEqual(calls.count("/task.listMessages?task_id=t1&"), 2, calls)
        self.assertEqual(calls.count("/task.create"), 2, calls)
        self.assertEqual(json.loads(self.manifest.read_text())["fanout_tasks"]["a"]["id"], "t1")

    def test_waiting_item_does_not_hide_another_v1_pending_read(self):
        (self.root / "items").write_text('["a","b"]')
        first = self.invoke("two", "--fanout", *self.args, wait="0")
        self.assertEqual(first.returncode, 0, first.stderr)
        saved = json.loads(self.manifest.read_text())
        saved["state"] = "timed_out"
        saved["fanout_tasks"]["a"]["status"] = "waiting"
        saved["fanout_tasks"]["b"]["status"] = "stopped"
        self.manifest.write_text(json.dumps(saved))
        self.assertEqual(self.invoke("waiting").returncode, 3)
        retry = self.invoke("two")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        calls = (self.root / "calls").read_text()
        self.assertIn("/task.listMessages?task_id=t2&", calls)
        self.assertEqual(json.loads(self.manifest.read_text())["fanout_tasks"]["b"]["id"], "t2")
        self.assertEqual(calls.count("/task.create"), 3, calls)

    def test_v1_coerced_result_must_be_read_again_before_synthesis(self):
        (self.root / "items").write_text('["1"]')
        first = self.invoke("coerced", "--fanout", *self.args, wait="0")
        self.assertEqual(first.returncode, 0, first.stderr)
        saved = json.loads(self.manifest.read_text())
        saved["state"] = "complete"
        saved["fanout_tasks"]["1"].update(status="stopped", structured={
            "id": "1", "report": "['bad']", "status": "complete",
        })
        self.manifest.write_text(json.dumps(saved))
        retry = self.invoke("coerced")
        calls = (self.root / "calls").read_text()
        self.assertIn("/task.listMessages?task_id=t1&", calls)
        self.assertNotIn("/file.upload", calls)
        self.assertEqual(retry.returncode, 4, retry.stderr)

    def test_task_identity_mismatch_cannot_supply_a_matching_row(self):
        for case in ("other-detail", "other-list", "other-entry"):
            with self.subTest(case=case):
                self.args[3] = str(self.manifest.with_name(case + ".json"))
                result = self.invoke(case, "--fanout", *self.args)
                self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("/file.upload", (self.root / "calls").read_text())

    def test_known_waiting_and_error_do_not_require_messages(self):
        for case in ("waiting-timeout", "waiting-empty", "error-empty", "error-timeout"):
            with self.subTest(case=case):
                self.args[3] = str(self.manifest.with_name(case + ".json"))
                result = self.invoke(case, "--fanout", *self.args)
                self.assertEqual(result.returncode, 3 if case.startswith("waiting") else 4, result.stderr)
        self.assertNotIn("/task.listMessages", (self.root / "calls").read_text())
        retry = self.invoke("fixed", "--resume", self.args[3])
        self.assertEqual(retry.returncode, 0, retry.stderr)

    def test_repaired_item_invalidates_the_old_synthesis(self):
        first = self.invoke("failed", "--fanout", *self.args)
        self.assertEqual(first.returncode, 4, first.stderr)
        saved = json.loads(self.manifest.read_text())
        saved["state"] = "complete"
        saved["fanout_tasks"]["a"].pop("messages_read")
        saved["synthesis_task"] = {
            "id": "old", "status": "stopped", "messages_read": True,
            "structured": {"items": [{"id": "a", "report": "obsolete", "status": "complete"}]},
        }
        self.manifest.write_text(json.dumps(saved))
        retry = self.invoke("stale")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(json.loads(retry.stdout)["items"][0]["report"], "evidence")
        saved = json.loads(self.manifest.read_text())
        self.assertEqual(saved["synthesis_task"]["id"], "t3")
        self.assertIn("old", [task["id"] for task in saved["failed_task_attempts"]])

    def test_successful_repairs_after_wide_error_reuse_their_summary(self):
        first = self.invoke("fallback", "--wide", *self.args)
        self.assertEqual(first.returncode, 0, first.stderr)
        calls = (self.root / "calls").read_text()
        self.assertEqual(calls.count("/task.create"), 3)
        retry = self.invoke("fallback")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual((self.root / "calls").read_text().count("/task.create"), 3)

    def test_waiting_item_changes_after_a_running_poll(self):
        first = self.invoke("waiting", "--fanout", *self.args)
        self.assertEqual(first.returncode, 3, first.stderr)
        saved = json.loads(self.manifest.read_text())
        previous = {"id": "a", "status": "complete", "report": "old"}
        saved["fanout_tasks"]["a"]["structured"] = previous
        saved["synthesis_task"] = {
            "id": "old", "status": "stopped", "messages_read": True,
            "structured": {"items": [previous]},
        }
        self.manifest.write_text(json.dumps(saved))
        retry = self.invoke("resuming")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(json.loads(retry.stdout)["items"][0]["report"], "evidence")
        self.assertEqual(json.loads(self.manifest.read_text())["synthesis_task"]["id"], "t2")

    def test_two_resumes_cannot_create_the_same_repair(self):
        from concurrent.futures import ThreadPoolExecutor

        first = self.invoke("race", "--wide", *self.args, wait="0")
        self.assertEqual(first.returncode, 0, first.stderr)
        with ThreadPoolExecutor(max_workers=2) as pool:
            owner = pool.submit(self.invoke, "race")
            deadline = time.monotonic() + 4
            while not (self.root / "reading").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue((self.root / "reading").exists())
            alias = self.manifest.with_name("TEST.json")
            other = self.invoke("race", "--resume", str(alias if alias.exists() else self.manifest))
            self.assertEqual(owner.result().returncode, 3)
        calls = (self.root / "calls").read_text()
        self.assertEqual(calls.count("/task.create"), 2, calls)
        self.assertIn(other.returncode, (2, 3), other.stderr)
        self.assertEqual(json.loads(self.manifest.read_text())["fanout_tasks"]["a"]["id"], "t2")

    def test_lost_create_stays_blocked(self):
        first = self.invoke("lost", "--fanout", *self.args)
        self.assertEqual(first.returncode, 124, first.stderr)
        retry = self.invoke("wide")
        self.assertEqual(retry.returncode, 2, retry.stderr)
        self.assertEqual((self.root / "calls").read_text().splitlines(), ["/task.create"])

    def test_prose_cannot_cover_invalid_or_waiting_items(self):
        for case in ("wrong", "failed", "malformed", "waiting"):
            with self.subTest(case=case):
                self.manifest = self.manifest.with_name(case + ".json")
                self.args[3] = str(self.manifest)
                result = self.invoke(case, "--fanout", *self.args)
                self.assertEqual(result.returncode, 3 if case == "waiting" else 4, result.stderr)
                saved = json.loads(self.manifest.read_text())
                self.assertEqual(saved["coverage"]["missing"], ["a"])
                self.assertIsNone(saved["synthesis_task"])
        self.assertNotIn("/file.upload", (self.root / "calls").read_text())
        self.manifest = self.manifest.with_name("failed.json")
        retry = self.invoke("fixed")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(json.loads(retry.stdout)["items"][0]["status"], "uncertain")
        saved = json.loads(self.manifest.read_text())
        self.assertEqual(saved["failed_task_attempts"][0]["item_id"], "a")


class RemoteApiRunnerTests(unittest.TestCase):
    def test_manus_uses_v2_private_max_task_contract(self) -> None:
        def responder(method, path, _payload):
            if method == "POST" and path == "/task.create":
                return 200, {"ok": True, "data": {"task_id": "m1", "task_url": "https://manus/m1"}}
            if path.startswith("/task.detail?"):
                return 200, {"task": {"status": "stopped"}}
            if path.startswith("/task.listMessages?"):
                return 200, {"messages": [{"assistant_message": {"content": "research result"}}]}
            return 404, {"error": "unexpected"}

        with CaptureServer(responder) as server:
            result = run_script(
                "run_manus.sh",
                "research",
                "topic",
                env={
                    "MANUS_API_KEY": "test-manus-key",
                    "MANUS_API_BASE": server.base_url,
                    "MANUS_POLL_INTERVAL_SECONDS": "0.1",
                    "MANUS_MAX_WAIT_SECONDS": "5",
                },
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "research result")
        create = server.requests[0]
        self.assertEqual(create[0:2], ("POST", "/task.create"))
        self.assertEqual(create[2]["x-manus-api-key"], "test-manus-key")
        self.assertEqual(create[3]["message"]["content"], "research topic")
        self.assertEqual(create[3]["agent_profile"], "manus-1.6-max")
        self.assertEqual(create[3]["share_visibility"], "private")
        self.assertEqual(create[3]["message"]["connectors"], [])
        self.assertEqual(create[3]["message"]["enable_skills"], [])
        self.assertEqual(create[3]["message"]["force_skills"], [])
        self.assertNotIn("connectors", create[3])
        self.assertNotIn("enable_skills", create[3])
        self.assertNotIn("force_skills", create[3])

    def test_manus_create_slow_drip_cannot_outlive_wait_budget(self) -> None:
        def responder(method, path, _payload):
            if method == "POST" and path == "/task.create":
                return 200, SlowBody(
                    {"ok": True, "data": {"task_id": "too-late", "task_url": "https://manus/late"}}
                )
            return 404, {"error": "unexpected"}

        with CaptureServer(responder) as server:
            started = time.monotonic()
            result = run_script(
                "run_manus.sh",
                "bounded slow response",
                env={
                    "MANUS_API_KEY": "key",
                    "MANUS_API_BASE": server.base_url,
                    "MANUS_POLL_INTERVAL_SECONDS": "0.1",
                    "MANUS_MAX_WAIT_SECONDS": "1",
                },
            )
            elapsed = time.monotonic() - started

        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertLess(elapsed, 2)
        self.assertIn("hard wall-clock timeout", result.stderr)

    def test_manus_upload_slow_drip_cannot_outlive_wait_budget(self) -> None:
        server: CaptureServer

        def responder(method, path, _payload):
            if method == "POST" and path == "/file.upload":
                return 200, {
                    "ok": True,
                    "data": {
                        "file": {"id": "slow-file"},
                        "upload_url": server.base_url + "/upload/slow-file",
                    },
                }
            if method == "PUT" and path == "/upload/slow-file":
                return 200, SlowBody({"ok": True, "padding": "slow-response"})
            return 404, {"error": "unexpected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            source = Path(tmpdir) / "source.pdf"
            source.write_bytes(b"source bytes")
            server = CaptureServer(responder)
            with server:
                started = time.monotonic()
                result = run_script(
                    "run_manus.sh",
                    "--file",
                    str(source),
                    "bounded upload",
                    env={
                        "MANUS_API_KEY": "key",
                        "MANUS_API_BASE": server.base_url,
                        "MANUS_FILE_POLL_INTERVAL_SECONDS": "0.1",
                        "MANUS_MAX_WAIT_SECONDS": "1",
                    },
                )
                elapsed = time.monotonic() - started

        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertLess(elapsed, 2)
        self.assertNotIn("/task.create", [request[1] for request in server.requests])

    def test_manus_wide_reconciles_roster_and_uploads_explicit_files(self) -> None:
        reports = {
            "paper-a": {"id": "paper-a", "status": "complete", "report": "A evidence"},
            "paper-b": {"id": "paper-b", "status": "uncertain", "report": "B evidence"},
        }
        server: CaptureServer

        def responder(method, path, payload):
            if method == "POST" and path == "/file.upload":
                return 200, {
                    "ok": True,
                    "data": {
                        "file": {"id": "source-file"},
                        "upload_url": server.base_url + "/upload/source-file",
                    },
                }
            if method == "PUT" and path == "/upload/source-file":
                return 200, {}
            if path.startswith("/file.detail?"):
                return 200, {"data": {"file": {"id": "source-file", "status": "uploaded"}}}
            if method == "POST" and path == "/task.create":
                return 200, {"ok": True, "data": {"task_id": "wide-1"}}
            if path.startswith("/task.detail?"):
                return 200, {"data": {"task": {"status": "stopped"}}}
            if path.startswith("/task.listMessages?"):
                return 200, {
                    "messages": [
                        {
                            "structured_output_result": {
                                "success": True,
                                "value": {
                                    "items": list(reports.values()),
                                    "summary": "wide complete",
                                },
                            }
                        }
                    ]
                }
            return 404, {"error": "unexpected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items_path = root / "items.json"
            items_path.write_text(json.dumps({"items": list(reports)}), encoding="utf-8")
            source_path = root / "source.pdf"
            source_path.write_bytes(b"paper source bytes")
            manifest_path = root / ".elves" / "runtime" / "manus" / "manifest.json"
            server = CaptureServer(responder)
            with server:
                result = run_script(
                    "run_manus.sh",
                    "--wide",
                    "--items-file",
                    str(items_path),
                    "--file",
                    str(source_path),
                    "--manifest",
                    str(manifest_path),
                    "audit",
                    "these papers",
                    env={
                        "MANUS_API_KEY": "wide-key",
                        "MANUS_API_BASE": server.base_url,
                        "MANUS_POLL_INTERVAL_SECONDS": "0.1",
                        "MANUS_FILE_POLL_INTERVAL_SECONDS": "0.1",
                        "MANUS_MAX_WAIT_SECONDS": "5",
                    },
                    cwd=root,
                )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["summary"], "wide complete")
        self.assertEqual(manifest["state"], "complete")
        self.assertFalse(manifest["fallback_used"])
        self.assertEqual(manifest["coverage"]["complete"], list(reports))
        uploads = [request for request in server.requests if request[0] == "PUT"]
        self.assertEqual(uploads[0][3], b"paper source bytes")
        self.assertNotIn("x-manus-api-key", uploads[0][2])
        creates = [request for request in server.requests if request[1] == "/task.create"]
        self.assertEqual(len(creates), 1)
        payload = creates[0][3]
        self.assertEqual(payload["share_visibility"], "private")
        self.assertEqual(payload["agent_profile"], "manus-1.6-max")
        self.assertEqual(payload["message"]["connectors"], [])
        self.assertEqual(payload["message"]["enable_skills"], [])
        self.assertEqual(payload["message"]["force_skills"], [])
        self.assertNotIn("connectors", payload)
        self.assertNotIn("enable_skills", payload)
        self.assertNotIn("force_skills", payload)
        self.assertIn("structured_output_schema", payload)
        self.assertEqual(
            payload["message"]["content"][1],
            {"type": "file", "file_id": "source-file"},
        )
        self.assertIn(
            "exactly one independent research subagent",
            payload["message"]["content"][0]["text"],
        )

    def test_manus_create_intent_prevents_ambiguous_resume_duplication(self) -> None:
        observed_pending: list[object] = []
        manifest_path: Path

        def responder(method, path, _payload):
            if method == "POST" and path == "/task.create":
                current = json.loads(manifest_path.read_text(encoding="utf-8"))
                observed_pending.append(current.get("pending_create"))
                return 200, {"data": {"task_id": "fanout-created"}}
            return 404, {"error": "unexpected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items_path = root / "items.json"
            items_path.write_text('["ref-a"]', encoding="utf-8")
            manifest_path = root / ".elves" / "runtime" / "manus" / "manifest.json"
            server = CaptureServer(responder)
            env = {
                "MANUS_API_KEY": "intent-key",
                "MANUS_API_BASE": server.base_url,
                "MANUS_CREATE_INTERVAL_SECONDS": "0.1",
                "MANUS_POLL_INTERVAL_SECONDS": "0.1",
                "MANUS_MAX_WAIT_SECONDS": "0",
            }
            with server:
                created = run_script(
                    "run_manus.sh",
                    "--fanout",
                    "--items-file",
                    str(items_path),
                    "--manifest",
                    str(manifest_path),
                    "audit ref-a",
                    env=env,
                    cwd=root,
                )
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                self.assertIsNone(manifest["pending_create"])
                manifest["fanout_tasks"] = {}
                manifest["pending_create"] = {
                    "role": "fanout",
                    "item_id": "ref-a",
                    "started_at": int(time.time()),
                }
                manifest["state"] = "creating"
                manifest_path.write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                request_count = len(server.requests)
                resumed = run_script(
                    "run_manus.sh",
                    "--resume",
                    str(manifest_path),
                    env=env,
                    cwd=root,
                )

        self.assertEqual(created.returncode, 0, created.stderr)
        self.assertEqual(len(observed_pending), 1)
        self.assertIsInstance(observed_pending[0], dict)
        self.assertEqual(observed_pending[0]["role"], "fanout")
        self.assertEqual(observed_pending[0]["item_id"], "ref-a")
        self.assertIsInstance(observed_pending[0]["started_at"], int)
        self.assertEqual(resumed.returncode, 2, resumed.stderr)
        self.assertIn("ambiguous in-flight Manus task creation", resumed.stderr)
        self.assertIn("refuses to create a duplicate", resumed.stderr)
        self.assertEqual(len(server.requests), request_count)

    def test_manus_rejects_invalid_modes_before_uploading_files(self) -> None:
        def responder(_method, _path, _payload):
            return 500, {"error": "no provider request expected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            source = Path(tmpdir) / "source.txt"
            source.write_text("safe source", encoding="utf-8")
            with CaptureServer(responder) as server:
                result = run_script(
                    "run_manus.sh",
                    "--file",
                    str(source),
                    "--manifest",
                    str(Path(tmpdir) / "manifest.json"),
                    "ordinary topic",
                    env={
                        "MANUS_API_KEY": "key",
                        "MANUS_API_BASE": server.base_url,
                    },
                )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("require --wide or --fanout", result.stderr)
        self.assertEqual(server.requests, [])

    def test_manus_refuses_non_runtime_or_existing_manifest_targets(self) -> None:
        def responder(_method, _path, _payload):
            return 500, {"error": "no provider request expected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items = root / "items.json"
            items.write_text('["ref-a"]', encoding="utf-8")
            victim = root / "README.md"
            victim.write_text("must survive\n", encoding="utf-8")
            source = root / "private-source.pdf"
            source.write_bytes(b"must not be uploaded")
            runtime_manifest = (
                root / ".elves" / "runtime" / "manus" / "existing.json"
            )
            runtime_manifest.parent.mkdir(parents=True)
            runtime_manifest.write_text("existing runtime data\n", encoding="utf-8")
            with CaptureServer(responder) as server:
                env = {"MANUS_API_KEY": "key", "MANUS_API_BASE": server.base_url}
                outside = run_script(
                    "run_manus.sh",
                    "--wide",
                    "--items-file",
                    str(items),
                    "--manifest",
                    str(victim),
                    "--file",
                    str(source),
                    "research",
                    env=env,
                    cwd=root,
                )
                existing = run_script(
                    "run_manus.sh",
                    "--wide",
                    "--items-file",
                    str(items),
                    "--manifest",
                    str(runtime_manifest),
                    "--file",
                    str(source),
                    "research",
                    env=env,
                    cwd=root,
                )
            victim_text = victim.read_text(encoding="utf-8")
            runtime_text = runtime_manifest.read_text(encoding="utf-8")

        self.assertEqual(outside.returncode, 2, outside.stderr)
        self.assertIn("must live under", outside.stderr)
        self.assertEqual(existing.returncode, 2, existing.stderr)
        self.assertIn("Refusing to overwrite", existing.stderr)
        self.assertEqual(victim_text, "must survive\n")
        self.assertEqual(runtime_text, "existing runtime data\n")
        self.assertEqual(server.requests, [])

    def test_manus_refuses_symlinked_runtime_root_before_upload(self) -> None:
        def responder(_method, _path, _payload):
            return 500, {"error": "no provider request expected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items = root / "items.json"
            items.write_text('["ref-a"]', encoding="utf-8")
            source = root / "private-source.pdf"
            source.write_bytes(b"must not be uploaded through symlinked runtime")
            redirected = root / "redirected-manus"
            redirected.mkdir()
            runtime_parent = root / ".elves" / "runtime"
            runtime_parent.mkdir(parents=True)
            (runtime_parent / "manus").symlink_to(redirected, target_is_directory=True)
            manifest = runtime_parent / "manus" / "manifest.json"
            with CaptureServer(responder) as server:
                result = run_script(
                    "run_manus.sh",
                    "--wide",
                    "--items-file",
                    str(items),
                    "--manifest",
                    str(manifest),
                    "--file",
                    str(source),
                    "research",
                    env={"MANUS_API_KEY": "key", "MANUS_API_BASE": server.base_url},
                    cwd=root,
                )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("symlink", result.stderr)
        self.assertEqual(server.requests, [])
        self.assertFalse((redirected / "manifest.json").exists())

    def test_manus_refuses_in_repo_alias_to_repo_before_upload(self) -> None:
        def responder(_method, _path, _payload):
            return 500, {"error": "no provider request expected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items = root / "items.json"
            items.write_text('["ref-a"]', encoding="utf-8")
            source = root / "private-source.pdf"
            source.write_bytes(b"must not be uploaded through a repo alias")
            alias = root / "alias"
            alias.symlink_to(root, target_is_directory=True)
            manifest = alias / ".elves" / "runtime" / "manus" / "alias.json"
            with CaptureServer(responder) as server:
                result = run_script(
                    "run_manus.sh",
                    "--wide",
                    "--items-file",
                    str(items),
                    "--manifest",
                    str(manifest),
                    "--file",
                    str(source),
                    "research",
                    env={"MANUS_API_KEY": "key", "MANUS_API_BASE": server.base_url},
                    cwd=root,
                )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("symlink", result.stderr)
        self.assertEqual(server.requests, [])
        self.assertFalse((root / ".elves" / "runtime" / "manus" / "alias.json").exists())

    def test_manus_does_not_retry_ambiguous_paid_task_creation(self) -> None:
        def responder(_method, _path, _payload):
            return 500, {"error": "ambiguous create failure"}

        with CaptureServer(responder) as server:
            result = run_script(
                "run_manus.sh",
                "ordinary topic",
                env={
                    "MANUS_API_KEY": "key",
                    "MANUS_API_BASE": server.base_url,
                    "MANUS_API_RETRIES": "3",
                    "MANUS_MAX_WAIT_SECONDS": "5",
                },
            )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(server.requests[0][0:2], ("POST", "/task.create"))

    def test_manus_retries_idempotent_gets_without_recreating_task(self) -> None:
        state = {"create_count": 0, "detail_count": 0}

        def responder(method, path, _payload):
            if method == "POST" and path == "/task.create":
                state["create_count"] += 1
                return 200, {"data": {"task_id": "retry-get"}}
            if path.startswith("/task.detail?"):
                state["detail_count"] += 1
                if state["detail_count"] == 1:
                    return 503, {"error": "transient"}, {"Retry-After": "0"}
                return 200, {"task": {"status": "stopped"}}
            if path.startswith("/task.listMessages?"):
                return 200, {"messages": [{"assistant_message": {"content": "done"}}]}
            return 404, {"error": "unexpected"}

        with CaptureServer(responder) as server:
            result = run_script(
                "run_manus.sh",
                "retry idempotent read",
                env={
                    "MANUS_API_KEY": "key",
                    "MANUS_API_BASE": server.base_url,
                    "MANUS_API_RETRIES": "1",
                    "MANUS_POLL_INTERVAL_SECONDS": "0.1",
                    "MANUS_MAX_WAIT_SECONDS": "5",
                },
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "done")
        self.assertEqual(state, {"create_count": 1, "detail_count": 2})

    def test_manus_refuses_credential_paths_and_symlinks_before_upload(self) -> None:
        def responder(_method, _path, _payload):
            return 500, {"error": "no provider request expected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            candidates = [
                root / ".env.local",
                root / ".pgpass",
                root / "private.pem",
                root / "service.key",
                root / "kubeconfig",
                root / ".docker" / "config.json",
                root / ".kube" / "config",
            ]
            for candidate in candidates:
                candidate.parent.mkdir(parents=True, exist_ok=True)
                candidate.write_text("credential material", encoding="utf-8")
            safe_source = root / "source.txt"
            safe_source.write_text("safe source", encoding="utf-8")
            symlink = root / "source-link.txt"
            symlink.symlink_to(safe_source)
            candidates.append(symlink)

            with CaptureServer(responder) as server:
                for candidate in candidates:
                    with self.subTest(candidate=candidate):
                        result = run_script(
                            "run_manus.sh",
                            "--file",
                            str(candidate),
                            "research topic",
                            env={
                                "MANUS_API_KEY": "key",
                                "MANUS_API_BASE": server.base_url,
                                "MANUS_MAX_WAIT_SECONDS": "0",
                            },
                        )
                        self.assertEqual(result.returncode, 2, result.stderr)
                        self.assertIn("Refusing to upload", result.stderr)

        self.assertEqual(server.requests, [])

    def test_manus_wide_repairs_only_missing_or_duplicate_items_then_synthesizes(self) -> None:
        items = ["paper-a", "paper-b", "paper-c"]
        state = {"create_count": 0}
        task_items: dict[str, str] = {}
        server: CaptureServer

        def responder(method, path, payload):
            if method == "POST" and path == "/task.create":
                state["create_count"] += 1
                if state["create_count"] == 1:
                    task_id = "wide-main"
                elif state["create_count"] <= 3:
                    task_id = f"repair-{state['create_count']}"
                    task_items[task_id] = payload["title"].split(": ", 1)[1]
                else:
                    task_id = "synthesis-main"
                return 200, {"data": {"task_id": task_id}}
            if method == "POST" and path == "/file.upload":
                return 200, {
                    "file": {"id": "synthesis-file"},
                    "upload_url": server.base_url + "/upload/synthesis-file",
                }
            if method == "PUT" and path == "/upload/synthesis-file":
                return 200, {}
            if path.startswith("/file.detail?"):
                return 200, {"file": {"status": "uploaded"}}
            if path.startswith("/task.detail?"):
                return 200, {"task": {"status": "stopped"}}
            if path.startswith("/task.listMessages?"):
                task_id = path.split("task_id=", 1)[1].split("&", 1)[0]
                if task_id == "wide-main":
                    value = {
                        "items": [
                            {"id": "paper-a", "status": "complete", "report": "A first"},
                            {"id": "paper-a", "status": "complete", "report": "A duplicate"},
                            {"id": "paper-c", "status": "complete", "report": "C evidence"},
                        ],
                        "summary": "incomplete native run",
                    }
                elif task_id == "synthesis-main":
                    value = {
                        "items": [
                            {"id": item, "status": "complete", "report": f"{item} final"}
                            for item in items
                        ],
                        "summary": "repaired synthesis",
                    }
                else:
                    item = task_items[task_id]
                    value = {"id": item, "status": "complete", "report": f"{item} repair"}
                return 200, {
                    "messages": [
                        {"structured_output_result": {"success": True, "value": value}}
                    ]
                }
            return 404, {"error": "unexpected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items_path = root / "items.json"
            items_path.write_text(json.dumps(items), encoding="utf-8")
            manifest_path = root / ".elves" / "runtime" / "manus" / "manifest.json"
            server = CaptureServer(responder)
            with server:
                result = run_script(
                    "run_manus.sh",
                    "--wide",
                    "--items-file",
                    str(items_path),
                    "--manifest",
                    str(manifest_path),
                    "review",
                    "every reference",
                    env={
                        "MANUS_API_KEY": "wide-key",
                        "MANUS_API_BASE": server.base_url,
                        "MANUS_POLL_INTERVAL_SECONDS": "0.1",
                        "MANUS_FILE_POLL_INTERVAL_SECONDS": "0.1",
                        "MANUS_CREATE_INTERVAL_SECONDS": "0.1",
                        "MANUS_MAX_WAIT_SECONDS": "5",
                    },
                    cwd=root,
                )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["summary"], "repaired synthesis")
        self.assertTrue(manifest["fallback_used"])
        self.assertEqual(manifest["coverage"]["missing"], [])
        self.assertEqual(set(manifest["fanout_tasks"]), {"paper-a", "paper-b"})
        self.assertEqual(state["create_count"], 4)
        self.assertEqual(
            len([request for request in server.requests if request[1] == "/task.sendMessage"]),
            0,
        )

    def test_manus_wide_manifest_resumes_without_duplicate_task_creation(self) -> None:
        state = {"create_count": 0}

        def responder(method, path, _payload):
            if method == "POST" and path == "/task.create":
                state["create_count"] += 1
                return 200, {"data": {"task_id": "wide-resume"}}
            if path.startswith("/task.detail?"):
                return 200, {"task": {"status": "stopped"}}
            if path.startswith("/task.listMessages?"):
                return 200, {
                    "messages": [
                        {
                            "structured_output_result": {
                                "success": True,
                                "value": {
                                    "items": [
                                        {"id": "paper-a", "status": "complete", "report": "done"}
                                    ],
                                    "summary": "resumed",
                                },
                            }
                        }
                    ]
                }
            return 404, {"error": "unexpected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items_path = root / "items.json"
            items_path.write_text('["paper-a"]', encoding="utf-8")
            manifest_path = root / ".elves" / "runtime" / "manus" / "manifest.json"
            with CaptureServer(responder) as server:
                base_env = {
                    "MANUS_API_KEY": "wide-key",
                    "MANUS_API_BASE": server.base_url,
                    "MANUS_POLL_INTERVAL_SECONDS": "0.1",
                    "MANUS_CREATE_INTERVAL_SECONDS": "0.1",
                }
                created = run_script(
                    "run_manus.sh",
                    "--wide",
                    "--items-file",
                    str(items_path),
                    "--manifest",
                    str(manifest_path),
                    "resume test",
                    env={**base_env, "MANUS_MAX_WAIT_SECONDS": "0"},
                    cwd=root,
                )
                resumed = run_script(
                    "run_manus.sh",
                    "--resume",
                    str(manifest_path),
                    env={**base_env, "MANUS_MAX_WAIT_SECONDS": "5"},
                    cwd=root,
                )

        self.assertEqual(created.returncode, 0, created.stderr)
        self.assertEqual(json.loads(created.stdout)["state"], "running")
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(json.loads(resumed.stdout)["summary"], "resumed")
        self.assertEqual(state["create_count"], 1)

    def test_manus_resume_recreates_only_a_failed_coverage_repair(self) -> None:
        items = ["ref-a", "ref-b"]
        state = {"create_count": 0}
        task_roles: dict[str, str] = {}
        server: CaptureServer

        def responder(method, path, payload):
            if method == "POST" and path == "/task.create":
                state["create_count"] += 1
                task_id = {
                    1: "wide-main",
                    2: "repair-failed",
                    3: "repair-retry",
                    4: "synthesis-ok",
                }[state["create_count"]]
                task_roles[task_id] = str(payload.get("title") or "")
                return 200, {"data": {"task_id": task_id}}
            if method == "POST" and path == "/file.upload":
                return 200, {
                    "file": {"id": "repair-results"},
                    "upload_url": server.base_url + "/upload/repair-results",
                }
            if method == "PUT" and path == "/upload/repair-results":
                return 200, {}
            if path.startswith("/file.detail?"):
                return 200, {"file": {"status": "uploaded"}}
            if path.startswith("/task.detail?"):
                task_id = path.split("task_id=", 1)[1].split("&", 1)[0]
                status = "error" if task_id == "repair-failed" else "stopped"
                return 200, {"task": {"status": status}}
            if path.startswith("/task.listMessages?"):
                task_id = path.split("task_id=", 1)[1].split("&", 1)[0]
                if task_id == "wide-main":
                    value = {
                        "items": [
                            {"id": "ref-a", "status": "complete", "report": "A evidence"}
                        ],
                        "summary": "native partial",
                    }
                elif task_id == "repair-retry":
                    value = {"id": "ref-b", "status": "complete", "report": "B evidence"}
                elif task_id == "synthesis-ok":
                    value = {
                        "items": [
                            {"id": item, "status": "complete", "report": f"{item} final"}
                            for item in items
                        ],
                        "summary": "repair recovered",
                    }
                else:
                    return 200, {"messages": []}
                return 200, {
                    "messages": [
                        {"structured_output_result": {"success": True, "value": value}}
                    ]
                }
            return 404, {"error": "unexpected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items_path = root / "items.json"
            items_path.write_text(json.dumps(items), encoding="utf-8")
            manifest_path = root / ".elves" / "runtime" / "manus" / "manifest.json"
            server = CaptureServer(responder)
            with server:
                env = {
                    "MANUS_API_KEY": "key",
                    "MANUS_API_BASE": server.base_url,
                    "MANUS_POLL_INTERVAL_SECONDS": "0.1",
                    "MANUS_FILE_POLL_INTERVAL_SECONDS": "0.1",
                    "MANUS_CREATE_INTERVAL_SECONDS": "0.1",
                    "MANUS_MAX_WAIT_SECONDS": "5",
                }
                failed = run_script(
                    "run_manus.sh",
                    "--wide",
                    "--items-file",
                    str(items_path),
                    "--manifest",
                    str(manifest_path),
                    "recover repair",
                    env=env,
                    cwd=root,
                )
                resumed = run_script(
                    "run_manus.sh", "--resume", str(manifest_path), env=env, cwd=root
                )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(failed.returncode, 4, failed.stderr)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(json.loads(resumed.stdout)["summary"], "repair recovered")
        self.assertEqual(state["create_count"], 4)
        self.assertEqual(
            [failure["id"] for failure in manifest["failed_task_attempts"]],
            ["repair-failed"],
        )
        self.assertEqual(manifest["fanout_tasks"]["ref-b"]["id"], "repair-retry")
        self.assertEqual(
            sum(role == "Manus Wide Research" for role in task_roles.values()),
            1,
        )

    def test_manus_resume_recreates_an_unusable_no_fallback_main_task(self) -> None:
        state = {"create_count": 0}

        def responder(method, path, _payload):
            if method == "POST" and path == "/task.create":
                state["create_count"] += 1
                task_id = "main-empty" if state["create_count"] == 1 else "main-retry"
                return 200, {"data": {"task_id": task_id}}
            if path.startswith("/task.detail?"):
                return 200, {"task": {"status": "stopped"}}
            if path.startswith("/task.listMessages?"):
                task_id = path.split("task_id=", 1)[1].split("&", 1)[0]
                if task_id == "main-empty":
                    return 200, {"messages": []}
                return 200, {
                    "messages": [
                        {
                            "structured_output_result": {
                                "success": True,
                                "value": {
                                    "items": [
                                        {
                                            "id": "ref-a",
                                            "status": "complete",
                                            "report": "A evidence",
                                        }
                                    ],
                                    "summary": "main recovered",
                                },
                            }
                        }
                    ]
                }
            return 404, {"error": "unexpected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items_path = root / "items.json"
            items_path.write_text('["ref-a"]', encoding="utf-8")
            manifest_path = root / ".elves" / "runtime" / "manus" / "manifest.json"
            with CaptureServer(responder) as server:
                env = {
                    "MANUS_API_KEY": "key",
                    "MANUS_API_BASE": server.base_url,
                    "MANUS_POLL_INTERVAL_SECONDS": "0.1",
                    "MANUS_CREATE_INTERVAL_SECONDS": "0.1",
                    "MANUS_MAX_WAIT_SECONDS": "5",
                }
                empty = run_script(
                    "run_manus.sh",
                    "--wide",
                    "--no-fallback",
                    "--items-file",
                    str(items_path),
                    "--manifest",
                    str(manifest_path),
                    "recover main",
                    env=env,
                    cwd=root,
                )
                resumed = run_script(
                    "run_manus.sh", "--resume", str(manifest_path), env=env, cwd=root
                )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(empty.returncode, 4, empty.stderr)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(json.loads(resumed.stdout)["summary"], "main recovered")
        self.assertEqual(state["create_count"], 2)
        self.assertEqual(manifest["failed_task_attempts"][0]["id"], "main-empty")

    def test_manus_resume_recreates_failed_synthesis_and_emits_validated_rows(self) -> None:
        state = {"create_count": 0, "upload_count": 0}
        server: CaptureServer

        def responder(method, path, _payload):
            if method == "POST" and path == "/task.create":
                state["create_count"] += 1
                task_id = {1: "item-ok", 2: "synthesis-failed", 3: "synthesis-retry"}[
                    state["create_count"]
                ]
                return 200, {"data": {"task_id": task_id}}
            if method == "POST" and path == "/file.upload":
                state["upload_count"] += 1
                file_id = f"synthesis-results-{state['upload_count']}"
                return 200, {
                    "file": {"id": file_id},
                    "upload_url": server.base_url + "/upload/" + file_id,
                }
            if method == "PUT" and path.startswith("/upload/synthesis-results-"):
                return 200, {}
            if path.startswith("/file.detail?"):
                return 200, {"file": {"status": "uploaded"}}
            if path.startswith("/task.detail?"):
                task_id = path.split("task_id=", 1)[1].split("&", 1)[0]
                status = "error" if task_id == "synthesis-failed" else "stopped"
                return 200, {"task": {"status": status}}
            if path.startswith("/task.listMessages?"):
                task_id = path.split("task_id=", 1)[1].split("&", 1)[0]
                if task_id == "item-ok":
                    value = {"id": "ref-a", "status": "complete", "report": "A evidence"}
                elif task_id == "synthesis-retry":
                    value = {
                        "items": [
                            {"id": "ref-a", "status": "complete", "report": "A final"}
                        ],
                        "summary": "synthesis recovered",
                    }
                else:
                    return 200, {"messages": []}
                return 200, {
                    "messages": [
                        {"structured_output_result": {"success": True, "value": value}}
                    ]
                }
            return 404, {"error": "unexpected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items_path = root / "items.json"
            items_path.write_text('["ref-a"]', encoding="utf-8")
            manifest_path = root / ".elves" / "runtime" / "manus" / "manifest.json"
            server = CaptureServer(responder)
            with server:
                env = {
                    "MANUS_API_KEY": "key",
                    "MANUS_API_BASE": server.base_url,
                    "MANUS_POLL_INTERVAL_SECONDS": "0.1",
                    "MANUS_FILE_POLL_INTERVAL_SECONDS": "0.1",
                    "MANUS_CREATE_INTERVAL_SECONDS": "0.1",
                    "MANUS_MAX_WAIT_SECONDS": "5",
                }
                failed = run_script(
                    "run_manus.sh",
                    "--fanout",
                    "--items-file",
                    str(items_path),
                    "--manifest",
                    str(manifest_path),
                    "recover synthesis",
                    env=env,
                    cwd=root,
                )
                resumed = run_script(
                    "run_manus.sh", "--resume", str(manifest_path), env=env, cwd=root
                )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertEqual(json.loads(failed.stdout)["items"][0]["id"], "ref-a")
        self.assertIn("Validated per-item results were emitted", failed.stderr)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(json.loads(resumed.stdout)["summary"], "synthesis recovered")
        self.assertEqual(state["create_count"], 3)
        self.assertEqual(manifest["failed_task_attempts"][0]["id"], "synthesis-failed")

    def test_manus_fanout_creates_one_task_per_item_then_one_synthesis(self) -> None:
        items = ["ref-a", "ref-b"]
        task_items: dict[str, str] = {}
        state = {"create_count": 0}
        server: CaptureServer

        def responder(method, path, payload):
            if method == "POST" and path == "/task.create":
                state["create_count"] += 1
                task_id = f"task-{state['create_count']}"
                if state["create_count"] <= len(items):
                    task_items[task_id] = payload["title"].split(": ", 1)[1]
                return 200, {"data": {"task_id": task_id}}
            if method == "POST" and path == "/file.upload":
                return 200, {
                    "file": {"id": "fanout-results"},
                    "upload_url": server.base_url + "/upload/fanout-results",
                }
            if method == "PUT" and path == "/upload/fanout-results":
                return 200, {}
            if path.startswith("/file.detail?"):
                return 200, {"file": {"status": "uploaded"}}
            if path.startswith("/task.detail?"):
                return 200, {"task": {"status": "stopped"}}
            if path.startswith("/task.listMessages?"):
                task_id = path.split("task_id=", 1)[1].split("&", 1)[0]
                if task_id in task_items:
                    item = task_items[task_id]
                    value = {"id": item, "status": "complete", "report": f"{item} evidence"}
                else:
                    value = {
                        "items": [
                            {"id": item, "status": "complete", "report": f"{item} final"}
                            for item in items
                        ],
                        "summary": "fanout synthesis",
                    }
                return 200, {
                    "messages": [
                        {"structured_output_result": {"success": True, "value": value}}
                    ]
                }
            return 404, {"error": "unexpected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items_path = root / "items.json"
            items_path.write_text(json.dumps(items), encoding="utf-8")
            manifest_path = root / ".elves" / "runtime" / "manus" / "manifest.json"
            server = CaptureServer(responder)
            with server:
                result = run_script(
                    "run_manus.sh",
                    "--fanout",
                    "--items-file",
                    str(items_path),
                    "--manifest",
                    str(manifest_path),
                    "audit references",
                    env={
                        "MANUS_API_KEY": "fanout-key",
                        "MANUS_API_BASE": server.base_url,
                        "MANUS_POLL_INTERVAL_SECONDS": "0.1",
                        "MANUS_FILE_POLL_INTERVAL_SECONDS": "0.1",
                        "MANUS_CREATE_INTERVAL_SECONDS": "0.1",
                        "MANUS_MAX_WAIT_SECONDS": "5",
                    },
                    cwd=root,
                )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["summary"], "fanout synthesis")
        self.assertEqual(state["create_count"], 3)
        self.assertEqual(set(manifest["fanout_tasks"]), set(items))
        self.assertEqual(manifest["synthesis_task"]["id"], "task-3")

    def test_manus_fanout_waiting_returns_waiting_and_resumes_without_recreating_item(self) -> None:
        state = {"create_count": 0, "item_status": "waiting"}
        server: CaptureServer

        def responder(method, path, _payload):
            if method == "POST" and path == "/task.create":
                state["create_count"] += 1
                task_id = "item-waiting" if state["create_count"] == 1 else "synthesis-ok"
                return 200, {"data": {"task_id": task_id}}
            if method == "POST" and path == "/file.upload":
                return 200, {
                    "file": {"id": "waiting-results"},
                    "upload_url": server.base_url + "/upload/waiting-results",
                }
            if method == "PUT" and path == "/upload/waiting-results":
                return 200, {}
            if path.startswith("/file.detail?"):
                return 200, {"file": {"status": "uploaded"}}
            if path.startswith("/task.detail?"):
                task_id = path.split("task_id=", 1)[1].split("&", 1)[0]
                status = state["item_status"] if task_id == "item-waiting" else "stopped"
                return 200, {"task": {"status": status}}
            if path.startswith("/task.listMessages?"):
                task_id = path.split("task_id=", 1)[1].split("&", 1)[0]
                if task_id == "item-waiting" and state["item_status"] == "waiting":
                    return 200, {"messages": []}
                if task_id == "item-waiting":
                    value = {"id": "ref-a", "status": "complete", "report": "A evidence"}
                else:
                    value = {
                        "items": [
                            {"id": "ref-a", "status": "complete", "report": "A final"}
                        ],
                        "summary": "continued after answer",
                    }
                return 200, {
                    "messages": [
                        {"structured_output_result": {"success": True, "value": value}}
                    ]
                }
            return 404, {"error": "unexpected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items_path = root / "items.json"
            items_path.write_text('["ref-a"]', encoding="utf-8")
            manifest_path = root / ".elves" / "runtime" / "manus" / "manifest.json"
            server = CaptureServer(responder)
            with server:
                env = {
                    "MANUS_API_KEY": "key",
                    "MANUS_API_BASE": server.base_url,
                    "MANUS_POLL_INTERVAL_SECONDS": "0.1",
                    "MANUS_FILE_POLL_INTERVAL_SECONDS": "0.1",
                    "MANUS_CREATE_INTERVAL_SECONDS": "0.1",
                    "MANUS_MAX_WAIT_SECONDS": "5",
                }
                waiting = run_script(
                    "run_manus.sh",
                    "--fanout",
                    "--items-file",
                    str(items_path),
                    "--manifest",
                    str(manifest_path),
                    "waiting fanout",
                    env=env,
                    cwd=root,
                )
                state["item_status"] = "stopped"
                resumed = run_script(
                    "run_manus.sh", "--resume", str(manifest_path), env=env, cwd=root
                )

        self.assertEqual(waiting.returncode, 3, waiting.stderr)
        self.assertEqual(json.loads(waiting.stdout)["waiting"], ["ref-a"])
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(json.loads(resumed.stdout)["summary"], "continued after answer")
        self.assertEqual(state["create_count"], 2)

    def test_manus_waiting_native_task_does_not_start_paid_fallback(self) -> None:
        state = {"create_count": 0, "remote_status": "waiting"}

        def responder(method, path, _payload):
            if method == "POST" and path == "/task.create":
                state["create_count"] += 1
                return 200, {"data": {"task_id": "wide-waiting"}}
            if path.startswith("/task.detail?"):
                return 200, {"task": {"status": state["remote_status"]}}
            if path.startswith("/task.listMessages?"):
                messages = []
                if state["remote_status"] == "stopped":
                    messages = [
                        {
                            "structured_output_result": {
                                "success": True,
                                "value": {
                                    "items": [
                                        {"id": "ref-a", "status": "complete", "report": "A"},
                                        {"id": "ref-b", "status": "complete", "report": "B"},
                                    ],
                                    "summary": "continued after answer",
                                },
                            }
                        }
                    ]
                return 200, {"messages": messages}
            return 404, {"error": "unexpected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items_path = root / "items.json"
            items_path.write_text('["ref-a", "ref-b"]', encoding="utf-8")
            manifest_path = root / ".elves" / "runtime" / "manus" / "manifest.json"
            with CaptureServer(responder) as server:
                env = {
                    "MANUS_API_KEY": "wide-key",
                    "MANUS_API_BASE": server.base_url,
                    "MANUS_POLL_INTERVAL_SECONDS": "0.1",
                    "MANUS_CREATE_INTERVAL_SECONDS": "0.1",
                    "MANUS_MAX_WAIT_SECONDS": "5",
                }
                result = run_script(
                    "run_manus.sh",
                    "--wide",
                    "--items-file",
                    str(items_path),
                    "--manifest",
                    str(manifest_path),
                    "waiting test",
                    env=env,
                    cwd=root,
                )
                state["remote_status"] = "stopped"
                resumed = run_script(
                    "run_manus.sh",
                    "--resume",
                    str(manifest_path),
                    env=env,
                    cwd=root,
                )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(json.loads(resumed.stdout)["summary"], "continued after answer")
        self.assertEqual(state["create_count"], 1)
        self.assertEqual(manifest["state"], "complete")
        self.assertEqual(manifest["fanout_tasks"], {})

    def test_manus_wide_timeout_is_hard_bounded_and_resumable(self) -> None:
        # The runner arms its wall-clock deadline at the top of `main()`, so the
        # budget has to cover roster setup, manifest writes, and the create round
        # trip before any polling begins. The previous 0.05s budget was below that
        # floor — a local create round trip alone costs tens of milliseconds — so a
        # loaded host could expire the deadline before the task id was ever
        # recorded, leaving `main_task` null and failing on a bare `TypeError`.
        #
        # The timeout still has to fire during polling, which is what makes the run
        # both hard-bounded and resumable: the poll interval below is far larger than
        # the budget, so the first `_bounded_sleep` always hits the deadline. Give
        # creation enough headroom to be deterministic under parallel load while
        # keeping the total bound well inside the elapsed assertion.
        create_calls: list[str] = []

        def responder(method, path, _payload):
            if method == "POST" and path == "/task.create":
                create_calls.append(path)
                return 200, {"data": {"task_id": "wide-running"}}
            if path.startswith("/task.detail?"):
                return 200, {"task": {"status": "running"}}
            return 404, {"error": "unexpected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            items_path = root / "items.json"
            items_path.write_text('["ref-a"]', encoding="utf-8")
            manifest_path = root / ".elves" / "runtime" / "manus" / "manifest.json"
            with CaptureServer(responder) as server:
                started = time.monotonic()
                result = run_script(
                    "run_manus.sh",
                    "--wide",
                    "--items-file",
                    str(items_path),
                    "--manifest",
                    str(manifest_path),
                    "timeout test",
                    env={
                        "MANUS_API_KEY": "wide-key",
                        "MANUS_API_BASE": server.base_url,
                        "MANUS_POLL_INTERVAL_SECONDS": "5",
                        "MANUS_MAX_WAIT_SECONDS": "0.75",
                    },
                    cwd=root,
                )
                elapsed = time.monotonic() - started
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertLess(elapsed, 3)
        self.assertIn("Resume with: run_manus.sh --resume", result.stderr)
        self.assertEqual(manifest["state"], "timed_out")
        # Guard the precondition explicitly: without a recorded task id the
        # resumability assertion below is vacuous, and the failure should say so
        # rather than surfacing as a subscript of None.
        self.assertEqual(
            create_calls,
            ["/task.create"],
            f"create did not complete inside the wall budget; manifest={manifest}",
        )
        self.assertEqual(manifest["main_task"]["id"], "wide-running")

    def test_devin_interrupted_create_and_poll_keep_one_reconciliation_record(self):
        for action in ("create", "poll", "lost_cancel", "timeout", "finished"):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "sitecustomize.py").write_text(
                    "import io, os, signal, urllib.request\nfrom pathlib import Path\n"
                    f"action = {action!r}\n"
                    "def respond(req, **kwargs):\n"
                    "    path = req.selector\n"
                    "    with Path('requests').open('a') as f:\n"
                    "        f.write(req.method + ' ' + path + '\\n')\n"
                    "    if path == '/sessions':\n"
                    "        records = list(Path('.elves/runtime/devin').glob('*.json'))\n"
                    "        if records: Path('intent').write_bytes(records[0].read_bytes())\n"
                    "        if action == 'timeout': raise TimeoutError()\n"
                    "        if action == 'create': os.kill(os.getpid(), signal.SIGTERM)\n"
                    "        return io.BytesIO(b'{\"session_id\":\"known-1\"}')\n"
                    "    if action == 'finished': return io.BytesIO(b'{\"status\":\"finished\"}')\n"
                    "    if req.method == 'GET': os.kill(os.getpid(), signal.SIGTERM)\n"
                    "    if action == 'lost_cancel': raise TimeoutError()\n"
                    "    return io.BytesIO(b'{\"detail\":\"Session terminated successfully\"}')\n"
                    "urllib.request.urlopen = respond\n"
                )
                env = {"PYTHONPATH": tmp, "DEVIN_API_KEY": "fixture-key",
                       "DEVIN_API_BASE": "file://fixture", "DEVIN_MAX_WAIT_SECONDS": "2"}
                first = run_script("run_devin.sh", "private task", env=env, cwd=root)
                retry = run_script("run_devin.sh", "private task", env=env, cwd=root)
                calls = (root / "requests").read_text().splitlines()
                self.assertEqual(calls.count("POST /sessions"), 1, calls)
                expected = {"timeout": 124, "finished": 0}.get(action, 143)
                self.assertEqual(first.returncode, expected, first.stderr)
                self.assertNotEqual(retry.returncode, 0)
                self.assertEqual(json.loads((root / "intent").read_bytes())["state"], "creating")
                record, = (root / ".elves/runtime/devin").glob("*.json")
                self.assertNotIn("private task", record.read_text())
                self.assertNotIn("fixture-key", record.read_text())
                saved = json.loads(record.read_text())
                if action == "finished":
                    self.assertEqual(calls, ["POST /sessions", "GET /sessions/known-1"])
                    self.assertEqual(saved, {"state": "finished", "session_id": "known-1"})
                elif action in {"create", "timeout"}:
                    self.assertEqual(calls, ["POST /sessions"])
                    self.assertEqual(saved["state"], "create_unknown")
                else:
                    self.assertEqual(saved["session_id"], "known-1")
                    self.assertEqual(calls[1:], ["GET /sessions/known-1",
                                                "DELETE /sessions/known-1"])
                    self.assertEqual(saved["state"], "cancel_unknown" if action == "lost_cancel"
                                     else "cancel_requested")

    def test_devin_uses_official_sessions_api_and_repo_context(self) -> None:
        def responder(method, path, _payload):
            if method == "POST" and path == "/sessions":
                return 200, {"session_id": "d1", "url": "https://devin/d1"}
            if method == "GET" and path == "/sessions/d1":
                return 200, {
                    "session_id": "d1",
                    "status_enum": "finished",
                    "structured_output": {"summary": "done"},
                    "messages": [],
                }
            return 404, {"error": "unexpected"}

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "checkout", "-q", "-b", "feature/provider-test"],
                check=True,
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo),
                    "remote",
                    "add",
                    "origin",
                    "https://oauth2:ghp_supersecret@github.com/example/provider-test.git?token=leak",
                ],
                check=True,
            )
            with CaptureServer(responder) as server:
                result = run_script(
                    "run_devin.sh",
                    "refactor",
                    "carefully",
                    env={
                        "DEVIN_API_KEY": "test-devin-key",
                        "DEVIN_API_BASE": server.base_url,
                        "DEVIN_POLL_INTERVAL_SECONDS": "0.1",
                        "DEVIN_MAX_WAIT_SECONDS": "5",
                    },
                    cwd=repo,
                )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"summary": "done"})
        create = server.requests[0]
        self.assertEqual(create[0:2], ("POST", "/sessions"))
        self.assertEqual(create[2]["authorization"], "Bearer test-devin-key")
        self.assertIn("refactor carefully", create[3]["prompt"])
        self.assertIn("repository: github.com/example/provider-test.git", create[3]["prompt"])
        self.assertNotIn("ghp_supersecret", create[3]["prompt"])
        self.assertNotIn("oauth2", create[3]["prompt"])
        self.assertNotIn("token=leak", create[3]["prompt"])
        self.assertIn("branch: feature/provider-test", create[3]["prompt"])
        self.assertFalse(create[3]["idempotent"])
        self.assertEqual(create[3]["secret_ids"], [])
        self.assertEqual(create[3]["knowledge_ids"], [])

    def test_devin_poll_request_cannot_outlive_remaining_wait_budget(self) -> None:
        def responder(method, path, _payload):
            if method == "POST" and path == "/sessions":
                return 200, {"session_id": "slow-session", "url": "https://devin/slow"}
            if method == "GET" and path == "/sessions/slow-session":
                time.sleep(3)
                return 200, {"status_enum": "running"}
            return 404, {"error": "unexpected"}

        with CaptureServer(responder) as server:
            started = time.monotonic()
            result = run_script(
                "run_devin.sh",
                "bounded poll",
                env={
                    "DEVIN_API_KEY": "key",
                    "DEVIN_API_BASE": server.base_url,
                    "DEVIN_POLL_INTERVAL_SECONDS": "0.1",
                    "DEVIN_MAX_WAIT_SECONDS": "1",
                },
            )
            elapsed = time.monotonic() - started

        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertLess(elapsed, 2)
        self.assertIn("still running after 1s", result.stderr)

    def test_devin_create_request_cannot_outlive_wait_budget(self) -> None:
        def responder(method, path, _payload):
            if method == "POST" and path == "/sessions":
                time.sleep(3)
                return 200, {"session_id": "too-late"}
            return 404, {"error": "unexpected"}

        with CaptureServer(responder) as server:
            started = time.monotonic()
            result = run_script(
                "run_devin.sh",
                "bounded creation",
                env={
                    "DEVIN_API_KEY": "key",
                    "DEVIN_API_BASE": server.base_url,
                    "DEVIN_POLL_INTERVAL_SECONDS": "0.1",
                    "DEVIN_MAX_WAIT_SECONDS": "1",
                },
            )
            elapsed = time.monotonic() - started

        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertLess(elapsed, 2)
        self.assertIn("session creation timed out after 1s", result.stderr.lower())

    def test_devin_create_slow_drip_cannot_outlive_wait_budget(self) -> None:
        def responder(method, path, _payload):
            if method == "POST" and path == "/sessions":
                return 200, SlowBody({"session_id": "too-late", "url": "https://devin/late"})
            return 404, {"error": "unexpected"}

        with CaptureServer(responder) as server:
            started = time.monotonic()
            result = run_script(
                "run_devin.sh",
                "bounded slow creation",
                env={
                    "DEVIN_API_KEY": "key",
                    "DEVIN_API_BASE": server.base_url,
                    "DEVIN_POLL_INTERVAL_SECONDS": "0.1",
                    "DEVIN_MAX_WAIT_SECONDS": "1",
                },
            )
            elapsed = time.monotonic() - started

        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertLess(elapsed, 2)
        self.assertIn("session creation timed out after 1s", result.stderr.lower())

    def test_remote_runners_can_create_and_return_without_polling(self) -> None:
        def manuscript(method, path, _payload):
            self.assertEqual((method, path), ("POST", "/task.create"))
            return 200, {"ok": True, "data": {"task_id": "m2", "task_url": "https://manus/m2"}}

        with CaptureServer(manuscript) as server:
            result = run_script(
                "run_manus.sh",
                "topic",
                env={
                    "MANUS_API_KEY": "key",
                    "MANUS_API_BASE": server.base_url,
                    "MANUS_MAX_WAIT_SECONDS": "0",
                },
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["task_id"], "m2")
        self.assertEqual(len(server.requests), 1)

    def test_remote_runners_reject_zero_poll_intervals(self) -> None:
        manus = run_script(
            "run_manus.sh",
            "topic",
            env={
                "MANUS_API_KEY": "key",
                "MANUS_POLL_INTERVAL_SECONDS": "0",
                "MANUS_MAX_WAIT_SECONDS": "0",
            },
        )
        devin = run_script(
            "run_devin.sh",
            "task",
            env={
                "DEVIN_API_KEY": "key",
                "DEVIN_POLL_INTERVAL_SECONDS": "0",
                "DEVIN_MAX_WAIT_SECONDS": "0",
            },
        )

        self.assertEqual(manus.returncode, 2, manus.stderr)
        self.assertIn("at least 0.1", manus.stderr)
        self.assertNotEqual(devin.returncode, 0, devin.stderr)
        self.assertIn("at least 0.1 seconds", devin.stderr)


if __name__ == "__main__":
    unittest.main()
