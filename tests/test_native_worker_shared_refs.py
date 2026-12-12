"""Native-worker shared-ref launch and authority diagnostics regressions (#284)."""
from __future__ import annotations

import contextlib
import concurrent.futures
import os
import threading
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / 'scripts'))
from cobbler_runtime import native_worker as worker
from cobbler_runtime.schema import ValidationIssue


class SharedRefsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'repo'
        self.git(self.root, 'init', str(self.repo))
        self.git(self.repo, 'config', 'user.email', 'test@example.com')
        self.git(self.repo, 'config', 'user.name', 'Test')
        (self.repo / '.gitignore').write_text('.elves/\n')
        self.git(self.repo, 'add', '.')
        self.git(self.repo, 'commit', '-m', 'initial')
        self.git(self.repo, 'switch', '-c', 'feature/a')

    def git(self, cwd, *args):
        return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    def record(self, repo, run_id, status, branch='feature/a', **extra):
        path, _ = worker.native_worker_paths(repo, run_id)
        worker._write_private_json(path, {'run_id': run_id, 'status': status,
            'assigned_branch': branch, 'worktree': str(repo), **extra})
        return path

    def launch(self, repo, run_id, repo_root=None):
        packet = self.root / 'packet.md'
        packet.write_text('fixture packet')
        spec = worker.NativeWorkerSpec(host='fixture', profile='fixture', effort='low',
            model_policy='exact', requested_model='fixture', separate_session=True,
            cwd=str(repo), argv=(sys.executable,), stdin_packet=True, session_id_source='stream')
        def publish_identity(_delay=None):
            path, _ = worker.native_worker_paths(repo_root or repo, run_id)
            # time.sleep is patched for the whole launch, including Git's own waits.
            try:
                state = json.loads(path.read_text())
            except (FileNotFoundError, json.JSONDecodeError):
                return None
            state['pid'] = 123
            worker._write_private_json(path, state)
        real_popen = subprocess.Popen
        def start(argv, **kwargs):
            if argv[0] == 'git':
                return real_popen(argv, **kwargs)
            return mock.Mock(pid=123)
        with mock.patch.object(worker.subprocess, 'Popen', side_effect=start), \
             mock.patch.object(worker, '_process_start', return_value='fixture-start'), \
             mock.patch.object(worker.time, 'sleep', side_effect=publish_identity):
            return worker.launch_native_worker(repo_root=repo_root or repo, run_id=run_id, spec=spec,
                packet=packet, cli_path=REPO_ROOT / 'scripts/cobbler_agents.py')

    def test_refused_or_cancelled_supervisor_leaves_a_retryable_failure(self):
        packet = self.root / "packet.md"
        packet.write_text("input")
        spec = worker.build_native_worker_spec(host="fixture", worktree=self.repo, effort="low",
                                               requested_model="fixture", fixture_script=packet)
        popen = subprocess.Popen
        for run_id, refusal in (("refused", OSError), ("cancelled", KeyboardInterrupt)):
            def start(argv, **kwargs):
                if "_supervise" in argv:
                    raise refusal()
                return popen(argv, **kwargs)
            with mock.patch.object(worker.subprocess, "Popen", side_effect=start):
                with self.assertRaises(refusal):
                    worker.launch_native_worker(repo_root=self.repo, run_id=run_id, spec=spec,
                                                packet=packet, cli_path=REPO_ROOT / "scripts/cobbler_agents.py")
            failed = json.loads(worker.native_worker_paths(self.repo, run_id)[0].read_text())
            self.assertEqual(failed["status"], "failed")
            self.assertEqual(failed["spawn_stage"], "not_started")
        self.assertEqual(self.launch(self.repo, "fresh")["status"], "running")

    @mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
    def test_missing_identity_is_terminal_and_distinct_run_binds_source(self):
        self.git(self.repo, "config", "--unset", "user.email")
        script = self.root / "local.py"
        def provider(session):
            event = json.dumps({"type": "thread.started", "thread_id": session})
            script.write_text(f"print({event!r})\n")
        provider("fixture-source")
        packet = self.root / "packet.md"
        packet.write_text("input")
        spec = worker.NativeWorkerSpec(host="codex", profile="codex", effort="high",
            model_policy="exact", requested_model="fixture", separate_session=True,
            cwd=str(self.repo), argv=(sys.executable, str(script)), stdin_packet=True,
            session_id_source="thread.started.thread_id", session_id="fixture-source")
        def launch(run_id, **kwargs):
            return worker.launch_native_worker(repo_root=self.repo, run_id=run_id, spec=spec,
                packet=packet, cli_path=REPO_ROOT / "scripts/cobbler_agents.py", **kwargs)
        first = launch("first")
        self.assertEqual(first["failure_reason"], "full_run_git_identity_unavailable")
        self.assertEqual(first["status"], "failed")
        self.assertEqual(first["spawn_stage"], "not_started")
        original = worker.native_worker_paths(self.repo, "first")[0].read_bytes()
        self.git(self.repo, "config", "user.email", "fixed@example.invalid")
        second = launch("continued", source_run_id="first")
        self.assertEqual(second["source_run_id"], "first")
        self.assertEqual(second["source_session_id"], "fixture-source")
        self.assertEqual(second["source_state_sha256"], hashlib.sha256(original).hexdigest())
        self.assertEqual(second["original_run_id"], "first")
        self.assertEqual(second["source_branch"], "feature/a")
        self.assertEqual(second["observed_session_id"], "fixture-source")
        self.assertEqual(second["run_id"], "continued")
        self.assertEqual(second["assigned_branch"], "feature/a")
        self.assertEqual(worker.follow_native_worker(self.repo, "continued", output=io.StringIO(),
                                                     timeout_seconds=5)["status"], "complete")
        provider("foreign-session")
        launch("wrong", source_run_id="first")
        wrong = worker.follow_native_worker(self.repo, "wrong", output=io.StringIO(), timeout_seconds=5)
        self.assertEqual(wrong["failure_reason"], "native_worker_session_mismatch")
        self.assertEqual(original, worker.native_worker_paths(self.repo, "first")[0].read_bytes())

    def test_second_launch_from_linked_worktree_is_refused(self):
        linked = self.root / 'linked'
        self.git(self.repo, 'worktree', 'add', '-b', 'feature/b', str(linked))
        self.launch(self.repo, 'run-a')
        with self.assertRaises(ValidationIssue) as caught:
            self.launch(linked, 'run-b')
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_active_run')
        for text in ('run-a', 'run-b', str(self.repo), 'clone --bare'):
            self.assertIn(text, str(caught.exception))
        self.assertFalse(worker.native_worker_paths(linked, 'run-b')[0].exists())

    def test_same_run_id_from_linked_worktree_is_refused(self):
        linked = self.root / 'linked'
        self.git(self.repo, 'worktree', 'add', '-b', 'feature/b', str(linked))
        # Record the active run directly; a mocked fixture launch's status is host-timing dependent.
        self.record(self.repo, 'same', 'executing')
        with self.assertRaises(ValidationIssue) as caught:
            self.launch(linked, 'same')
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_active_run')
        with self.assertRaises(ValidationIssue) as caught:
            self.launch(self.repo, 'same')
        self.assertEqual(caught.exception.code, 'native_worker_run_exists')

    def test_state_root_must_be_registered_in_same_repository(self):
        unrelated = self.root / 'unrelated'
        self.git(self.root, 'init', str(unrelated))
        for state_root in (unrelated, self.root, self.repo / '.elves'):
            state_root.mkdir(exist_ok=True)
            with self.subTest(state_root=state_root):
                with self.assertRaises(ValidationIssue) as caught:
                    self.launch(self.repo, 'outside', repo_root=state_root)
                self.assertEqual(caught.exception.code, 'native_worker_state_repository_mismatch')
                self.assertFalse(worker.native_worker_paths(state_root, 'outside')[0].exists())

    def test_launch_holds_common_lock_through_first_state_write(self):
        write = worker._write_private_json
        checked = []
        def check_first_write(path, state):
            if not checked:
                with (worker._git_common_dir(self.repo) / 'elves-native-worker-launch.lock').open('a') as lock:
                    with self.assertRaises(BlockingIOError):
                        worker.fcntl.flock(lock.fileno(), worker.fcntl.LOCK_EX | worker.fcntl.LOCK_NB)
                checked.append(True)
            return write(path, state)
        with mock.patch.object(worker, '_write_private_json', side_effect=check_first_write):
            self.launch(self.repo, 'locked')
        self.assertEqual(checked, [True])

    def test_concurrent_launch_scan_waits_for_initial_registration(self):
        linked = self.root / 'linked'
        self.git(self.repo, 'worktree', 'add', '-b', 'feature/b', str(linked))
        attempting = threading.Event()
        scanned = threading.Event()
        def second_registration():
            attempting.set()
            with worker._native_worker_launch_lock(linked, linked):
                scanned.set()
                worker._check_shared_refs_active_run(linked, 'second')
                self.record(linked, 'second', 'launching')
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            with worker._native_worker_launch_lock(self.repo, self.repo):
                worker._check_shared_refs_active_run(self.repo, 'first')
                pending = pool.submit(second_registration)
                self.assertTrue(attempting.wait(5))
                self.assertFalse(scanned.wait(0.1))
                self.record(self.repo, 'first', 'launching')
            with self.assertRaises(ValidationIssue) as caught:
                pending.result(timeout=5)
            self.assertEqual(caught.exception.code, 'native_worker_shared_refs_active_run')
        self.assertFalse(worker.native_worker_paths(linked, 'second')[0].exists())

    def test_all_active_phases_block(self):
        for status in ('staged', 'launching', 'running', 'launching_prewalk', 'prewalking',
                       'transition_ready', 'launching_execution', 'executing', 'execution_backoff'):
            with self.subTest(status=status):
                self.record(self.repo, 'run-a', status)
                with self.assertRaises(ValidationIssue):
                    self.launch(self.repo, 'run-b')

    def test_separate_clones_both_launch(self):
        clones = []
        for lane in ('a', 'b'):
            mirror = self.root / f'{lane}.git'
            clone = self.root / lane
            self.git(self.root, 'clone', '--bare', str(self.repo), str(mirror))
            self.git(self.root, 'clone', str(mirror), str(clone))
            clones.append(clone)
        for lane, clone in zip(('a', 'b'), clones):
            self.assertEqual(self.launch(clone, f'run-{lane}')['status'], 'running')

    def test_terminal_runs_do_not_block(self):
        for status in ('complete', 'failed'):
            with self.subTest(status=status):
                self.record(self.repo, 'run-a', status)
                self.assertEqual(self.launch(self.repo, f'after-{status}')['status'], 'running')
                self.record(self.repo, f'after-{status}', 'complete')

    def assert_unreadable_state_blocks(self, repo, path, run_id='new', *, advice=None):
        with self.assertRaises(ValidationIssue) as caught:
            self.launch(repo, run_id)
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_unreadable_state')
        message = str(caught.exception)
        self.assertIn(str(path), message)
        self.assertIn(run_id, message)
        self.assertIn(advice or (
            'Inspect and repair that state file, or remove it only if no worker is running.'
        ), message)
        self.assertEqual(Path(caught.exception.path).resolve(), Path(path).resolve())
        self.assertFalse(worker.native_worker_paths(repo, run_id)[0].exists())
        return message

    def fail_worktree_list(self, *, after=0, stderr='fatal: not a git repository'):
        real_run = subprocess.run
        seen = {'count': 0}

        def run(*args, **kwargs):
            command = args[0] if args else kwargs.get('args')
            listed = isinstance(command, (list, tuple)) and list(command[:4]) == [
                'git', 'worktree', 'list', '--porcelain',
            ]
            if listed:
                seen['count'] += 1
                if seen['count'] > after:
                    return subprocess.CompletedProcess(list(command), 128, '', stderr)
            return real_run(*args, **kwargs)

        return seen, mock.patch.object(worker.subprocess, 'run', side_effect=run)

    def test_unreadable_or_malformed_state_blocks_launch(self):
        cases = (
            ('malformed json', '{broken', False),
            ('non-object', '[]', False),
            ('null', 'null', False),
            ('empty object', '{}', False),
            ('null status', '{"status": null, "run_id": "broken"}', False),
            ('missing run_id', '{"status": "executing"}', False),
            ('non-string run_id', '{"status": "executing", "run_id": null}', False),
            ('directory', None, True),
        )
        for name, text, as_directory in cases:
            with self.subTest(name=name):
                path = self.record(self.repo, f'broken-{name}', 'executing')
                if as_directory:
                    path.unlink()
                    path.mkdir()
                else:
                    path.write_text(text)
                try:
                    self.assert_unreadable_state_blocks(self.repo, path, f'new-{name}')
                finally:
                    if path.is_dir():
                        path.rmdir()
                    elif path.exists():
                        path.unlink()
                    run_dir = path.parent
                    if run_dir.is_dir() and not any(run_dir.iterdir()):
                        run_dir.rmdir()

    def test_malformed_pid_is_unreadable_state(self):
        cases = (
            ('string pid', {'pid': 'abc'}),
            ('list pid', {'pid': ['nope']}),
            ('empty list pid', {'pid': []}),
            ('string supervisor pid', {'supervisor_pid': 'abc'}),
            ('list supervisor pid', {'supervisor_pid': [4343]}),
            ('fractional pid', {'pid': 999999.75}),
            ('string-digit pid', {'pid': '4343'}),
        )
        for name, fields in cases:
            with self.subTest(name=name):
                slug = name.replace(' ', '-')
                path = self.record(self.repo, f'bad-{slug}', 'executing', **fields)
                try:
                    message = self.assert_unreadable_state_blocks(
                        self.repo, path, f'new-{slug}',
                    )
                    self.assertIn('malformed', message)
                finally:
                    if path.is_dir():
                        path.rmdir()
                    elif path.exists():
                        path.unlink()
                    run_dir = path.parent
                    if run_dir.is_dir() and not any(run_dir.iterdir()):
                        run_dir.rmdir()

    def _raise_on_native_worker_scandir(self, directory):
        real_scandir = os.scandir

        def scandir(target, *args, **kwargs):
            if Path(target).resolve() == directory.resolve():
                raise OSError(13, 'Permission denied', str(directory))
            return real_scandir(target, *args, **kwargs)

        return mock.patch.object(worker.os, 'scandir', side_effect=scandir)

    def test_scandir_oserror_on_native_worker_directory_blocks_launch(self):
        path = self.record(self.repo, 'hidden', 'executing')
        directory = path.parent.parent
        with self._raise_on_native_worker_scandir(directory):
            self.assert_unreadable_state_blocks(self.repo, directory, 'new-scan')

    def test_unlistable_native_worker_directory_warns_when_not_fail_closed(self):
        path = self.record(self.repo, 'hidden', 'executing')
        directory = path.parent.parent
        output = io.StringIO()
        with self._raise_on_native_worker_scandir(directory), contextlib.redirect_stderr(output):
            self.assertEqual(worker._repository_native_worker_runs(self.repo, fail_closed=False), [])
        warning = output.getvalue()
        self.assertIn('Warning: cannot read native worker state', warning)
        self.assertIn(str(directory), warning)
        self.assertNotIn('native_worker_shared_refs_unreadable_state', warning)

    @unittest.skipIf(os.geteuid() == 0, 'directory mode does not constrain root')
    def test_unreadable_native_worker_directory_blocks_launch(self):
        linked = self.root / 'linked'
        self.git(self.repo, 'worktree', 'add', '-b', 'feature/b', str(linked))
        path = self.record(linked, 'hidden', 'executing')
        directory = path.parent.parent
        directory.chmod(0)
        self.addCleanup(directory.chmod, 0o700)
        self.assert_unreadable_state_blocks(self.repo, directory, 'new-mode')

    @unittest.skipIf(os.geteuid() == 0, 'directory mode does not constrain root')
    def test_unreadable_run_directory_state_file_blocks_like_unreadable_state(self):
        path = self.record(self.repo, 'hidden', 'executing')
        path.parent.chmod(0)
        self.addCleanup(path.parent.chmod, 0o700)
        self.assert_unreadable_state_blocks(self.repo, path, 'new-run-dir')

    def test_unreadable_state_in_linked_worktree_blocks(self):
        linked = self.root / 'linked'
        self.git(self.repo, 'worktree', 'add', '-b', 'feature/b', str(linked))
        path = self.record(linked, 'broken', 'executing')
        path.write_text('{broken')
        self.assert_unreadable_state_blocks(self.repo, path)

    def test_non_git_checkout_skips_unreadable_state(self):
        scratch = self.root / 'scratch'
        scratch.mkdir()
        planted = scratch / '.elves' / 'runtime' / 'native-worker' / 'not-a-run' / 'state.json'
        planted.parent.mkdir(parents=True)
        planted.write_text('{broken')
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            worker._check_shared_refs_active_run(scratch, 'fixture-run')
            self.assertEqual(self.launch(scratch, 'fixture-run')['status'], 'running')
        self.assertNotIn('native_worker_shared_refs_unreadable_state', output.getvalue())
        self.assertNotIn(str(planted), output.getvalue())
        self.assertEqual(worker._repository_native_worker_runs(scratch), [])

    def test_git_worktree_list_failure_fails_closed_for_a_real_checkout(self):
        seen, patched = self.fail_worktree_list()
        with patched:
            with self.assertRaises(ValidationIssue) as caught:
                worker._repository_native_worker_runs(self.repo, launch_run_id='new')
        self.assertEqual(seen['count'], 1)
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_unreadable_state')
        message = str(caught.exception)
        self.assertIn('git worktree list --porcelain', message)
        self.assertIn('new', message)
        self.assertIn(str(self.repo), message)
        self.assertEqual(Path(caught.exception.path).resolve(), Path(self.repo).resolve())
        self.assertIn(
            'Inspect the Git checkout and retry after git worktree list --porcelain succeeds.',
            message,
        )

        output = io.StringIO()
        seen, patched = self.fail_worktree_list(stderr='fatal: unable to read worktrees')
        with patched, contextlib.redirect_stderr(output):
            self.assertEqual(
                worker._repository_native_worker_runs(self.repo, fail_closed=False, launch_run_id='new'),
                [],
            )
        warning = output.getvalue()
        self.assertIn('Warning: cannot read native worker state', warning)
        self.assertIn(str(self.repo), warning)
        self.assertNotIn('native_worker_shared_refs_unreadable_state', warning)

    def test_git_worktree_list_failure_during_launch_scan_fails_closed(self):
        seen, patched = self.fail_worktree_list(after=1, stderr='fatal: unable to read worktrees')
        with patched:
            with self.assertRaises(ValidationIssue) as caught:
                self.launch(self.repo, 'new')
        self.assertGreaterEqual(seen['count'], 2)
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_unreadable_state')
        self.assertIn('git worktree list --porcelain', str(caught.exception))
        self.assertIn('new', str(caught.exception))
        self.assertFalse(worker.native_worker_paths(self.repo, 'new')[0].exists())

    def test_git_worktree_list_failure_during_launch_lock_fails_closed(self):
        # The preliminary listing runs before the active-run scan. A real Git
        # launch must not report a repository mismatch when that listing fails.
        packet = self.root / 'packet.md'
        packet.write_text('fixture packet')
        spec = worker.NativeWorkerSpec(
            host='codex', profile='codex', effort='low', model_policy='exact',
            requested_model='gpt-5.4', separate_session=True, cwd=str(self.repo),
            argv=(sys.executable,), stdin_packet=True, session_id_source='stream',
        )
        seen, patched = self.fail_worktree_list(stderr='fatal: unable to read worktrees')
        with patched:
            with self.assertRaises(ValidationIssue) as caught:
                worker.launch_native_worker(
                    repo_root=self.repo, run_id='new', spec=spec, packet=packet,
                    cli_path=REPO_ROOT / 'scripts/cobbler_agents.py',
                )
        self.assertEqual(seen['count'], 1)
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_unreadable_state')
        message = str(caught.exception)
        self.assertIn('git worktree list --porcelain', message)
        self.assertIn('new', message)
        self.assertIn(str(self.repo), message)
        self.assertEqual(Path(caught.exception.path).resolve(), Path(self.repo).resolve())
        self.assertIn(
            'Inspect the Git checkout and retry after git worktree list --porcelain succeeds.',
            message,
        )
        self.assertFalse(worker.native_worker_paths(self.repo, 'new')[0].exists())

    def _patch_worktree_list(self, responses):
        """Return a patch that answers worktree-list calls and runs other git for real."""
        real_run = subprocess.run
        calls = []

        def run(*args, **kwargs):
            command = list(args[0] if args else kwargs.get('args'))
            if command[:4] == ['git', 'worktree', 'list', '--porcelain']:
                calls.append(command)
                kind = 'z' if command[-1:] == ['-z'] else 'plain'
                stdout, stderr, code = responses[kind]
                return subprocess.CompletedProcess(command, code, stdout, stderr)
            return real_run(*args, **kwargs)

        return calls, mock.patch.object(worker.subprocess, 'run', side_effect=run)

    def test_nul_porcelain_keeps_paths_that_contain_newlines(self):
        odd = self.root / 'odd\nname'
        run_dir = odd / '.elves' / 'runtime' / 'native-worker' / 'hidden'
        run_dir.mkdir(parents=True)
        (run_dir / 'state.json').write_text(json.dumps({
            'run_id': 'hidden', 'status': 'executing', 'assigned_branch': 'feature/a',
            'worktree': str(odd),
        }))
        stdout = f'worktree {odd}\0HEAD abc\0detached\0\0'
        calls, patched = self._patch_worktree_list({
            'z': (stdout, '', 0),
            'plain': ('', 'fallback should not run', 1),
        })
        with patched:
            with self.assertRaises(ValidationIssue) as caught:
                worker._check_shared_refs_active_run(self.repo, 'new')
        self.assertEqual(calls, [['git', 'worktree', 'list', '--porcelain', '-z']])
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_active_run')
        self.assertIn('hidden', str(caught.exception))

    def test_plain_porcelain_fallback_when_z_is_unsupported(self):
        linked = self.root / 'linked'
        self.git(self.repo, 'worktree', 'add', '-b', 'feature/b', str(linked))
        plain = (
            f'worktree {self.repo}\n'
            'HEAD abc\n'
            'bare\n'
            '\n'
            f'worktree {linked}\n'
            'HEAD def\n'
            'detached\n'
            'locked\n'
            '\n'
            f'worktree {self.root / "with space"}\n'
            'HEAD ghi\n'
            'branch refs/heads/feature/a\n'
            'locked reason here\n'
            'prunable gitdir file points to non-existent location\n'
            '\n'
        )
        calls, patched = self._patch_worktree_list({
            'z': ('', "error: unknown switch `z'\n", 129),
            'plain': (plain, '', 0),
        })
        with patched:
            result, paths = worker._git_worktree_list(self.repo)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls, [
            ['git', 'worktree', 'list', '--porcelain', '-z'],
            ['git', 'worktree', 'list', '--porcelain'],
        ])
        self.assertEqual(paths, [self.repo, linked, self.root / 'with space'])

    def test_ambiguous_plain_porcelain_fails_closed(self):
        plain = f'worktree {self.root}/has\nnewline\nHEAD abc\nbranch refs/heads/feature/a\n'
        calls, patched = self._patch_worktree_list({
            'z': ('', "error: unknown switch `z'\n", 129),
            'plain': (plain, '', 0),
        })
        with patched:
            with self.assertRaises(ValidationIssue) as caught:
                worker._repository_native_worker_runs(self.repo, launch_run_id='new')
        self.assertEqual(len(calls), 2)
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_unreadable_state')
        message = str(caught.exception)
        self.assertIn('new', message)
        self.assertIn(str(self.repo), message)
        self.assertIn('unrecognized line', message)
        self.assertEqual(Path(caught.exception.path).resolve(), self.repo.resolve())
        self.assertIn(
            'Inspect the Git checkout and retry after git worktree list --porcelain succeeds.',
            message,
        )

        output = io.StringIO()
        with patched, contextlib.redirect_stderr(output):
            self.assertEqual(
                worker._repository_native_worker_runs(self.repo, fail_closed=False, launch_run_id='new'),
                [],
            )
        warning = output.getvalue()
        self.assertIn('Warning: cannot read native worker state', warning)
        self.assertIn(str(self.repo), warning)
        self.assertNotIn('native_worker_shared_refs_unreadable_state', warning)

        with patched:
            with self.assertRaises(ValidationIssue) as caught:
                with worker._native_worker_launch_lock(self.repo, self.repo, launch_run_id='new'):
                    pass
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_unreadable_state')
        self.assertIn('unrecognized line', str(caught.exception))

    def test_genuine_worktree_list_failure_does_not_fall_back(self):
        calls, patched = self._patch_worktree_list({
            'z': ('', 'fatal: unable to read worktrees', 128),
            'plain': ('worktree should-not-be-used\n', '', 0),
        })
        with patched:
            with self.assertRaises(ValidationIssue) as caught:
                worker._repository_native_worker_runs(self.repo, launch_run_id='new')
        self.assertEqual(calls, [['git', 'worktree', 'list', '--porcelain', '-z']])
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_unreadable_state')
        self.assertIn('git worktree list --porcelain', str(caught.exception))
        self.assertNotIn('should-not-be-used', str(caught.exception))

    def test_plain_porcelain_nonzero_still_fails_closed(self):
        calls, patched = self._patch_worktree_list({
            'z': ('', "error: unknown switch `z'\n", 129),
            'plain': ('', 'fatal: unable to read worktrees', 128),
        })
        with patched:
            with self.assertRaises(ValidationIssue) as caught:
                worker._repository_native_worker_runs(self.repo, launch_run_id='new')
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1], ['git', 'worktree', 'list', '--porcelain'])
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_unreadable_state')
        message = str(caught.exception)
        self.assertIn('exited 128', message)
        self.assertIn('unable to read worktrees', message)

    def test_missing_state_json_blocks_except_the_launching_run_directory(self):
        linked = self.root / 'linked'
        self.git(self.repo, 'worktree', 'add', '-b', 'feature/b', str(linked))
        missing = self.record(linked, 'other', 'executing')
        missing.unlink()
        advice = 'Inspect the run directory, or remove it only if no worker is running.'
        message = self.assert_unreadable_state_blocks(
            self.repo, missing.parent, 'new-missing', advice=advice,
        )
        self.assertIn('has no state.json', message)
        missing.parent.rmdir()

        sibling = worker.native_worker_paths(linked, 'new')[0]
        sibling.parent.mkdir(parents=True)
        own = worker.native_worker_paths(self.repo, 'new')[0]
        own.parent.mkdir(parents=True)
        with self.assertRaises(ValidationIssue) as caught:
            self.launch(self.repo, 'new')
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_unreadable_state')
        self.assertEqual(Path(caught.exception.path).resolve(), Path(sibling.parent).resolve())
        self.assertIn(advice, str(caught.exception))
        self.assertFalse(own.exists())
        sibling.parent.rmdir()

        self.assertEqual(self.launch(linked, 'new', repo_root=self.repo)['status'], 'running')
        self.assertTrue(own.is_file())

    def test_symlinked_runtime_entries_fail_closed(self):
        runtime = self.repo / '.elves' / 'runtime'
        runtime.mkdir(parents=True)
        real = self.root / 'real-native'
        hidden = real / 'hidden-run'
        hidden.mkdir(parents=True)
        state = hidden / 'state.json'
        state.write_text(json.dumps({
            'run_id': 'hidden', 'status': 'executing', 'assigned_branch': 'feature/a',
            'worktree': str(self.repo),
        }))

        runtime_link = runtime / 'native-worker'
        runtime_link.symlink_to(real, target_is_directory=True)
        self.assert_unreadable_state_blocks(self.repo, runtime_link, 'new-runtime-link')
        runtime_link.unlink()

        broken = runtime / 'native-worker'
        broken.symlink_to(self.root / 'missing-native', target_is_directory=True)
        self.assert_unreadable_state_blocks(self.repo, broken, 'new-broken-runtime')
        broken.unlink()

        native = runtime / 'native-worker'
        native.mkdir()
        run_link = native / 'hidden-run'
        run_link.symlink_to(hidden, target_is_directory=True)
        message = self.assert_unreadable_state_blocks(self.repo, run_link, 'new-run-link')
        self.assertIn('is a symlink', message)
        run_link.unlink()

        holder = native / 'holder'
        holder.mkdir()
        state_link = holder / 'state.json'
        state_link.symlink_to(state)
        message = self.assert_unreadable_state_blocks(self.repo, state_link, 'new-state-link')
        self.assertIn('is a symlink', message)

    def test_launching_run_symlink_keeps_current_handling(self):
        native = self.repo / '.elves' / 'runtime' / 'native-worker'
        native.mkdir(parents=True)
        own = worker.native_worker_paths(self.repo, 'new')[0].parent
        target = self.root / 'own-target'
        target.mkdir()
        (target / 'state.json').write_text(json.dumps({
            'run_id': 'hidden', 'status': 'executing', 'assigned_branch': 'feature/a',
            'worktree': str(self.repo),
        }))
        own.symlink_to(target, target_is_directory=True)
        # A symlink at the launching run's own directory is still skipped.
        worker._check_shared_refs_active_run(self.repo, 'new')

        sibling = native / 'sibling'
        (self.root / 'sibling-target').mkdir()
        sibling.symlink_to(self.root / 'sibling-target', target_is_directory=True)
        with self.assertRaises(ValidationIssue) as caught:
            worker._check_shared_refs_active_run(self.repo, 'new')
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_unreadable_state')
        self.assertIn(str(sibling), str(caught.exception))
        self.assertIn('is a symlink', str(caught.exception))
        sibling.unlink()
        own.unlink()

        own_state = worker.native_worker_paths(self.repo, 'follow')[0]
        own_state.parent.mkdir()
        payload = self.root / 'payload.json'
        payload.write_text(json.dumps({
            'run_id': 'other', 'status': 'executing', 'assigned_branch': 'feature/a',
            'worktree': str(self.repo),
        }))
        own_state.symlink_to(payload)
        with self.assertRaises(ValidationIssue) as caught:
            worker._check_shared_refs_active_run(self.repo, 'follow')
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_active_run')
        self.assertIn('other', str(caught.exception))

    def test_only_recognized_terminal_statuses_are_exempt(self):
        for status in ('paused', 'cancelled', 'archived'):
            with self.subTest(status=status):
                self.record(self.repo, 'run-a', status)
                with self.assertRaises(ValidationIssue) as caught:
                    self.launch(self.repo, 'run-b')
                self.assertEqual(caught.exception.code, 'native_worker_shared_refs_active_run')
                self.assertIn('run-a', str(caught.exception))
                self.assertFalse(worker.native_worker_paths(self.repo, 'run-b')[0].exists())
                worker.native_worker_paths(self.repo, 'run-a')[0].unlink()

        self.record_dead_pair(self.repo, 'run-a', status='paused')
        with mock.patch.object(worker, '_process_identity_matches', return_value=False):
            with self.assertRaises(ValidationIssue) as caught:
                self.launch(self.repo, 'run-c')
        self.assertEqual(caught.exception.code, 'native_worker_shared_refs_active_run')
        self.assertFalse(worker.native_worker_paths(self.repo, 'run-c')[0].exists())

    def record_dead_pair(self, repo, run_id, status='executing'):
        return self.record(
            repo, run_id, status, pid=4242, pid_start='worker-start',
            supervisor_pid=4343, supervisor_pid_start='supervisor-start',
        )

    def test_stale_active_run_does_not_block(self):
        linked = self.root / 'linked'
        self.git(self.repo, 'worktree', 'add', '-b', 'feature/b', str(linked))
        cases = (
            ('same checkout', self.repo, 'crashed-same', 'new-same'),
            ('linked worktree', linked, 'crashed-linked', 'new-linked'),
        )
        for name, home, stale_id, new_id in cases:
            with self.subTest(name=name):
                path = self.record_dead_pair(home, stale_id)
                output = io.StringIO()
                with mock.patch.object(worker, '_process_identity_matches', return_value=False), \
                     contextlib.redirect_stderr(output):
                    self.assertEqual(self.launch(self.repo, new_id)['status'], 'running')
                warning = output.getvalue()
                self.assertIn('Warning:', warning)
                self.assertIn(stale_id, warning)
                self.assertIn('supervisor and worker processes are gone', warning)
                self.assertEqual(json.loads(path.read_text())['status'], 'executing')
                self.record(self.repo, new_id, 'complete')

    def test_stale_decision_uses_process_identity_helper(self):
        path = self.record_dead_pair(self.repo, 'crashed')
        seen = []

        def match(pid, start):
            seen.append((pid, start))
            return False

        output = io.StringIO()
        with mock.patch.object(worker, '_process_identity_matches', side_effect=match), \
             contextlib.redirect_stderr(output):
            worker._check_shared_refs_active_run(self.repo, 'new')
        self.assertEqual(seen, [(4343, 'supervisor-start'), (4242, 'worker-start')])
        self.assertIn('crashed', output.getvalue())

        seen.clear()
        with mock.patch.object(worker, '_process_start', return_value=None), \
             mock.patch.object(worker.os, 'kill', side_effect=ProcessLookupError), \
             contextlib.redirect_stderr(output):
            worker._check_shared_refs_active_run(self.repo, 'new')
        self.assertEqual(json.loads(path.read_text())['status'], 'executing')

    def test_partial_or_live_identity_still_blocks(self):
        def identities(mapping):
            def match(pid, start):
                return mapping.get((pid, start))
            return mock.patch.object(worker, '_process_identity_matches', side_effect=match)

        both = ((4343, 'supervisor-start'), (4242, 'worker-start'))
        cases = (
            ('supervisor dead, worker alive', {'status': 'executing', 'pid': 4242, 'pid_start': 'worker-start',
                'supervisor_pid': 4343, 'supervisor_pid_start': 'supervisor-start'},
                {both[0]: False, both[1]: True}),
            ('supervisor alive, worker dead', {'status': 'running', 'pid': 4242, 'pid_start': 'worker-start',
                'supervisor_pid': 4343, 'supervisor_pid_start': 'supervisor-start'},
                {both[0]: True, both[1]: False}),
            ('identity unavailable', {'status': 'executing', 'pid': 4242, 'pid_start': 'worker-start',
                'supervisor_pid': 4343, 'supervisor_pid_start': 'supervisor-start'},
                {both[0]: None, both[1]: False}),
            ('worker pid not recorded', {'status': 'running', 'supervisor_pid': 4343,
                'supervisor_pid_start': 'supervisor-start'},
                {both[0]: False, (None, None): None}),
            ('no pid info', {'status': 'launching'}, {}),
            ('staged without pids', {'status': 'staged'}, {}),
        )
        for name, fields, mapping in cases:
            with self.subTest(name=name):
                self.record(self.repo, 'run-a', fields.pop('status'), **fields)
                with identities(mapping):
                    with self.assertRaises(ValidationIssue) as caught:
                        self.launch(self.repo, 'run-b')
                self.assertEqual(caught.exception.code, 'native_worker_shared_refs_active_run')
                self.assertFalse(worker.native_worker_paths(self.repo, 'run-b')[0].exists())
                worker.native_worker_paths(self.repo, 'run-a')[0].unlink()

    def test_unreadable_state_does_not_hide_authority_detail(self):
        broken = self.record(self.repo, 'broken', 'executing')
        broken.write_text('{broken')
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            detail = self.terminalize_moved_branch('feature/b', sibling=True)
        self.assertEqual(detail, 'The branch of another native worker run (other-run) moved in this repository. '
            'Two native workers cannot share one repository.')
        warning = output.getvalue()
        self.assertIn('Warning: cannot read native worker state', warning)
        self.assertIn(str(broken), warning)

    def terminalize_moved_branch(self, branch, sibling=False):
        self.git(self.repo, 'branch', branch)
        if sibling:
            linked = self.root / 'linked'
            self.git(self.repo, 'worktree', 'add', str(linked), branch)
            self.record(linked, 'other-run', 'complete', branch)
        state = {'run_id': 'current', 'status': 'executing', 'git_authority_mode': 'feature_only',
                 **worker._native_git_contract(self.repo)}
        new_tip = self.git(self.repo, 'commit-tree', 'HEAD^{tree}', '-p', 'HEAD', '-m', 'other commit')
        self.git(self.repo, 'update-ref', f'refs/heads/{branch}', new_tip)
        path, _ = worker.native_worker_paths(self.repo, 'current')
        result = worker._terminalize_native_worker(state_path=path, state=state,
            worktree=self.repo, exit_code=0)
        self.assertEqual(result, 1)
        final = worker.native_worker_status(self.repo, 'current')
        self.assertEqual(final['status'], 'failed')
        self.assertEqual(final['failure_reason'], 'native_worker_git_authority_violation')
        self.assertTrue(any('protected ref moved' in error for error in final['authority_errors']))
        return final['failure_detail']

    def test_moved_sibling_branch_still_fails_with_detail(self):
        self.assertEqual(self.terminalize_moved_branch('feature/b', sibling=True),
            'The branch of another native worker run (other-run) moved in this repository. '
            'Two native workers cannot share one repository.')

    def test_unrelated_ref_failure_detail(self):
        self.assertEqual(self.terminalize_moved_branch('driver'),
            'refs/heads/driver moved outside this worker\'s assigned branch. '
            'A running worker treats every other ref in the repository as protected. '
            'Do not commit, branch, fetch, or push in this repository while it runs.')
