import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from cobbler_runtime.team_callbacks import CallbackAdapter
from cobbler_runtime.teams import contributor, reviewer_check, readiness_check, brainstorm, resolved_team_lanes, helper_packet, canonical_root, callback_for, driver_parked
from cobbler_runtime.schema import ValidationIssue, ResolvedConfig
from cobbler_runtime.dispatch_models import LaneSpec, CouncilResult
from cobbler_runtime.delegated_git import reconcile_worker_report
from cobbler_runtime.preferences import set_preference, load_preferences

DRIVER = {'kind': 'codex', 'model': 'gpt-6-astra', 'session_id': 'driver-exact'}
HELPER = {'kind': 'claude-code', 'model': 'claude-fable-5-1', 'session_id': 'helper-exact'}
REVIEWER = {**DRIVER, 'session_id': 'reviewer-fresh'}


def session():
    return {'team': {'version': 1, 'driver': DRIVER, 'contributors': [{**DRIVER, 'role':'lead'}], 'helpers': {}}}


def team_command(root, state, *args, data=None):
    import argparse
    from cobbler_runtime import teams

    parser = argparse.ArgumentParser()
    teams.add_parser(parser.add_subparsers())
    source = root / "input.json"
    if data is not None:
        source.write_text(json.dumps(data))
        args = (*args, "--input", str(source))
    parsed = parser.parse_args(["team", *args, "--repo-root", str(root)])
    return teams._run(parsed, state, lambda: (root / "session.json").write_text(json.dumps(state)))


class TeamTests(unittest.TestCase):
    def test_contributors_cannot_review_same_family_fresh_can(self):
        state = session()
        contributor(state, HELPER, 'investigator')
        for candidate in (DRIVER, HELPER):
            with self.assertRaises(ValidationIssue) as cm:
                reviewer_check(state, candidate)
            self.assertEqual(cm.exception.code, 'team_reviewer_contributor')
        result = reviewer_check(state, REVIEWER)
        self.assertTrue(result['independent'])
        self.assertFalse(result['different_family'])

    def test_clone_helper_and_interrupted_discussion_exclude_the_original_sessions(self):
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            clone = root / "clone"
            subprocess.run(["git", "clone", "-q", str(root), str(clone)], check=True,
                           stderr=subprocess.PIPE)
            state = dict(session(), worktree_path=str(root), run_id="r")
            result, code = team_command(root, state, "add-helper", data={
                "task_id": "independent", "task": f"Write in {clone}", "role": "implementer",
                "identity": HELPER, "owned_surfaces": ["src"]})
            self.assertEqual(code, 0, result)
            with self.assertRaises(ValidationIssue):
                reviewer_check(state, HELPER)
            runs = state["team"]["discussion_runs"] = {"d": {"state": "running", "phases": {}}}
            artifact = root / ".elves/runtime/team-discussions" / hashlib.sha256(b"d").hexdigest()
            artifact.mkdir(parents=True)
            (artifact / "proposals.json").write_text(json.dumps({"lane_results": [{
                "process_launched": True, "adapter": "codex", "actual_model": DRIVER["model"],
                "native_session_id": "proposer", "execution_id": "first"}]}))
            result, code = team_command(root, state, "discussion-resolve", "--discussion-id", "d",
                                        data={"outcome": "cancelled", "evidence": "checked stopped sessions",
                                              "contributors": [dict(HELPER, session_id="critic", execution_id="second")]})
            self.assertEqual(code, 0, result)
            self.assertEqual(runs["d"]["state"], "cancelled")
            saved = json.loads((root / "session.json").read_text())
            for candidate in (dict(DRIVER, session_id="proposer"), dict(HELPER, session_id="critic"),
                              dict(REVIEWER, execution_id="first"), dict(REVIEWER, execution_id="second")):
                with self.subTest(candidate=candidate), self.assertRaises(ValidationIssue):
                    reviewer_check(saved, candidate)
            self.assertTrue(reviewer_check(saved, REVIEWER)["independent"])

    def test_worker_report_cannot_remove_ledger_or_callback(self):
        state = {**session(), 'team_callback': {'protocol':1}}
        report = {'session_id':'worker', 'branch':'feat/a', 'team':{}, 'team_callback':{'executable':'evil'}}
        merged = reconcile_worker_report(state, report, expected_session_id='worker', expected_branch='feat/a')
        self.assertEqual(merged['team'], state['team'])
        self.assertEqual(merged['team_callback'], state['team_callback'])

    def test_readiness_requires_report_exact_head_and_artifact(self):
        state = session()
        with self.assertRaises(ValidationIssue) as missing:
            readiness_check(state, 'a'*40)
        self.assertEqual(missing.exception.code, 'team_review_incomplete')
        with tempfile.TemporaryDirectory() as tmp:
            import hashlib
            artifact = Path(tmp) / 'review.md'
            artifact.write_text('Inspected code, tests, and docs. No findings.')
            state['team']['review'] = {'identity': REVIEWER, 'head':'a'*40, 'clean':True, 'artifact':str(artifact), 'sha256':hashlib.sha256(artifact.read_bytes()).hexdigest()}
            readiness_check(state, 'a'*40)
            with self.assertRaises(ValidationIssue): readiness_check(state, 'b'*40)
            artifact.write_text('changed')
            with self.assertRaises(ValidationIssue): readiness_check(state, 'a'*40)
        readiness_check({}, 'a'*40)

    def test_independent_proposals_precede_critique(self):
        calls = []
        def dispatch(lanes, **kwargs):
            calls.append(kwargs)
            return CouncilResult(run_id='r', ok=True, council_verified=True, blocked=False, confidence='high', successful_reports=[{'proposal':'one'},{'proposal':'two'}])
        lanes = [LaneSpec('one','architect','host-native','host-native'), LaneSpec('two','critic','host-native','host-native')]
        result = brainstorm(lanes, repo_root=Path('.'), task='Improve checkout', dispatch=dispatch)
        self.assertTrue(result['ok'])
        self.assertNotIn('"proposal": "one"', calls[0]['task'])
        self.assertIn('"proposal": "one"', calls[1]['task'])
        self.assertEqual([x['phase'] for x in calls], ['planning','review'])

    def test_no_critique_after_incomplete_proposal(self):
        calls = []
        def dispatch(*args, **kwargs):
            calls.append(kwargs)
            return CouncilResult(run_id='r', ok=False, council_verified=False, blocked=True, confidence='blocked')
        lanes = [LaneSpec(str(i),'architect','host-native','host-native') for i in range(2)]
        result = brainstorm(lanes, repo_root=Path('.'), task='task', dispatch=dispatch)
        self.assertFalse(result['ok'])
        self.assertEqual(len(calls), 1)

    def test_missing_named_profile_fails_without_substitution(self):
        with self.assertRaises(ValidationIssue): resolved_team_lanes(ResolvedConfig(), ['not-installed','planning'], 10)

    def test_preferences_save_roles_without_authority(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'config.json'
            set_preference('team.proposer','claude-code-planning',path=path)
            self.assertEqual(load_preferences(path)['team']['proposer'], 'claude-code-planning')
            with self.assertRaises(ValidationIssue): set_preference('team.merge','yes',path=path)

    def test_public_route_detects_team_without_explicit_session(self):
        cli = Path(__file__).resolve().parents[1] / 'scripts/cobbler_agents.py'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'.elves-session.json').write_text(json.dumps(session()))
            command = [sys.executable,str(cli),'review-route','--repo-root',str(root),'--host','codex','--json']
            missing = subprocess.run(command,capture_output=True,text=True)
            self.assertNotEqual(missing.returncode,0)
            self.assertIn('team_reviewer_identity_missing',missing.stdout)
            candidate=root/'candidate.json'; candidate.write_text(json.dumps(DRIVER))
            excluded=subprocess.run(command+['--reviewer-identity',str(candidate)],capture_output=True,text=True)
            self.assertIn('team_reviewer_contributor',excluded.stdout)
            candidate.write_text(json.dumps(REVIEWER))
            accepted=subprocess.run(command+['--reviewer-identity',str(candidate)],capture_output=True,text=True)
            self.assertEqual(accepted.returncode,0,accepted.stdout+accepted.stderr)
            candidate.write_text(json.dumps(HELPER))
            mismatch=subprocess.run(command+['--reviewer-identity',str(candidate)],capture_output=True,text=True)
            self.assertIn('team_reviewer_route_mismatch',mismatch.stdout)

    def test_helper_packet_uses_own_credential_and_bound_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            state=session(); state['run_id']='run'; state['worktree_path']=str(root)
            driver_cred=root/'driver-credential.json'; helper_cred=root/'helper-credential.json'
            driver_actor={**DRIVER,'actor_id':'driver','role':'driver','run_id':'run','server_id':'server','generation':'shared-run','task_ids':['task'],'peers':['helper']}
            helper_actor={**HELPER,'actor_id':'helper','role':'helper','run_id':'run','server_id':'server','generation':'shared-run','task_ids':['task'],'peers':['driver']}
            driver_cred.write_text(json.dumps({'protocol':1,'actor':driver_actor,'token':'private-driver-token'}))
            helper_cred.write_text(json.dumps({'protocol':1,'actor':helper_actor,'token':'private-helper-token'}))
            state['team_callback']={'protocol':1,'executable':str(root/'mailbox.py'),'state_dir':str(root),'actor_credential':str(driver_cred)}
            state['team']['helpers']['task']={'task':'Read database code','role':'investigator','identity':HELPER,'intent':'Find cause','build_on':['src'],'owned_surfaces':['analysis'],'forbidden_surfaces':['product writes'],'acceptance':['Cite query evidence'],'callback':{**state['team_callback'],'actor_credential':str(helper_cred)}}
            packet=helper_packet(state,'task',root)
            self.assertIn('team-report',packet)
            self.assertIn('Before exit, publish completion',packet)
            self.assertNotIn('private-driver-token',packet)
            self.assertNotIn('private-helper-token',packet)
            self.assertNotIn(str(driver_cred),packet)
            for field in ('run_id','server_id','generation'):
                changed={**helper_actor,field:'other'}
                helper_cred.write_text(json.dumps({'protocol':1,'actor':changed,'token':'private-helper-token'}))
                with self.assertRaises(ValidationIssue) as mismatch: helper_packet(state,'task',root)
                self.assertEqual(mismatch.exception.code,'team_helper_scope')
            helper_cred.write_text(json.dumps({'protocol':1,'actor':helper_actor,'token':'private-helper-token'}))
            state['team']['helpers']['task']['callback']['actor_credential']=str(driver_cred)
            with self.assertRaises(ValidationIssue): helper_packet(state,'task',root)
            state['team']['helpers']['task']['callback']['actor_credential']=str(helper_cred)
            helper_actor['session_id']='changed'
            helper_cred.write_text(json.dumps({'protocol':1,'actor':helper_actor,'token':'private-helper-token'}))
            with self.assertRaises(ValidationIssue): helper_packet(state,'task',root)

    def test_public_validation_does_not_persist_phantom_discussion_or_packet_proof(self):
        cli=Path(__file__).resolve().parents[1]/'scripts/cobbler_agents.py'
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve(); path=root/'.elves-session.json'
            state={**session(),'run_id':'r','worktree_path':str(root)}
            path.write_text(json.dumps(state))
            command=[sys.executable,str(cli),'team']
            result=subprocess.run(command+['brainstorm','--repo-root',str(root),'--roles','planning','--task','x'],capture_output=True,text=True)
            self.assertIn('team_size_invalid',result.stdout)
            self.assertNotIn('discussion_runs',json.loads(path.read_text())['team'])
            packet=root/'fake.md'; packet.write_text('not an original packet')
            import hashlib
            data=root/'helper.json'; data.write_text(json.dumps({'task_id':'t','task':'Read code','role':'investigator','identity':HELPER,'packet_path':str(packet),'packet_sha256':hashlib.sha256(packet.read_bytes()).hexdigest()}))
            result=subprocess.run(command+['add-helper','--repo-root',str(root),'--input',str(data)],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            saved=json.loads(path.read_text())['team']['helpers']['t']
            self.assertNotIn('packet_path',saved); self.assertNotIn('packet_sha256',saved)
            data.write_text(json.dumps({'identity':HELPER,'state':'running'}))
            result=subprocess.run(command+['helper-state','--repo-root',str(root),'--task-id','t','--input',str(data)],capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('team_packet_missing',result.stdout)

    def test_malformed_optional_session_and_missing_reviewer_fail_without_traceback(self):
        cli=Path(__file__).resolve().parents[1]/'scripts/cobbler_agents.py'
        from cobbler_runtime.teams import checkpoint_guard
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); path=root/'.elves-session.json'; path.write_text('{')
            command=[sys.executable,str(cli),'review-route','--repo-root',str(root),'--host','codex','--json']
            result=subprocess.run(command,capture_output=True,text=True)
            self.assertIn('team_input_invalid',result.stdout)
            self.assertNotIn('Traceback',result.stderr)
            with self.assertRaises(ValidationIssue) as caught: checkpoint_guard(root,'before-review')
            self.assertEqual(caught.exception.code,'team_input_invalid')
            path.write_text(json.dumps(session()))
            result=subprocess.run(command+['--reviewer-identity',str(root/'missing.json')],capture_output=True,text=True)
            self.assertIn('team_input_invalid',result.stdout)
            self.assertNotIn('Traceback',result.stderr)

    def test_onboard_reports_bad_preferences_without_losing_inventory(self):
        from cobbler_runtime.onboard import build_onboarding_packet
        with tempfile.TemporaryDirectory() as tmp:
            with patch('cobbler_runtime.onboard.preference_snapshot',side_effect=ValidationIssue('invalid_global_preferences','Bad JSON')):
                packet=build_onboarding_packet(Path(tmp),fake_presence={})
            self.assertEqual(packet.team_roles,{})
            self.assertTrue(any('Saved team preferences' in warning for warning in packet.warnings))
            self.assertTrue(packet.inventory)

    def test_public_parser_route_packet_and_resolution_need_no_message_id(self):
        from cobbler_agents import build_parser
        parser=build_parser()
        self.assertEqual(parser.parse_args(['team','route','--role','proposer']).team_action,'route')
        self.assertEqual(parser.parse_args(['team','helper-packet','--task-id','t','--output','packet.md']).team_action,'helper-packet')
        self.assertEqual(parser.parse_args(['team','discussion-resolve','--discussion-id','d','--input','result.json']).team_action,'discussion-resolve')

    def test_canonical_worktree_missing_and_wrong_root_fail_closed(self):
        with self.assertRaises(ValidationIssue) as cm: canonical_root({})
        self.assertEqual(cm.exception.code,'team_worktree_missing')
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValidationIssue): canonical_root({'worktree_path':tmp},Path(tmp)/'other')

    def test_unqualified_model_session_still_cannot_review(self):
        state=session()
        state['team']['unqualified_contributor_sessions']=[HELPER['session_id']]
        with self.assertRaises(ValidationIssue): reviewer_check(state,HELPER)

    def test_unconfigured_session_cannot_execute_callback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            state={'run_id':'r','worktree_path':str(root),'team_callback':{'protocol':1,'executable':str(root/'bad.py'),'state_dir':str(root/'state'),'actor_credential':str(root/'actor')}}
            with patch('cobbler_runtime.teams.CallbackAdapter') as adapter:
                with self.assertRaises(ValidationIssue) as cm: callback_for(state,root)
                self.assertEqual(cm.exception.code,'team_callback_not_configured')
                adapter.assert_not_called()

    def test_stale_healthy_state_reconciles_through_existing_supervisor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); path=root/'.elves/runtime/implement/full-run/id/state.json';path.parent.mkdir(parents=True)
            state={'session_id':'exact-worker','status':'healthy','next_action':'parked_monitor','start_head':'a'*40,'worktree':str(root)}
            path.write_text(json.dumps(state))
            with patch('cobbler_runtime.full_run_monitor.monitor_full_run',return_value={'state':'failed','next_action':'driver_wake_error'}) as monitor:
                self.assertFalse(driver_parked({'start_head':'a'*40},root))
                monitor.assert_called_once_with(root,session_id='exact-worker')
            with patch('cobbler_runtime.full_run_monitor.monitor_full_run') as monitor:
                self.assertFalse(driver_parked({'start_head':'b'*40},root))
                monitor.assert_not_called()

    def test_public_helper_packet_accepts_checkout_entry_alias(self):
        cli=Path(__file__).resolve().parents[1]/'scripts/cobbler_agents.py'
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve(); checkout=root/'checkout'; checkout.mkdir(); alias=root/'entry'; alias.symlink_to(checkout,target_is_directory=True)
            state=session(); state.update(run_id='run',worktree_path=str(checkout))
            state['team']['helpers']['task']={'task':'Inspect checkout','role':'investigator','identity':HELPER,'intent':'Find cause','build_on':['src'],'owned_surfaces':['analysis'],'forbidden_surfaces':['product edits'],'acceptance':['Cite evidence'],'state':'assigned'}
            (checkout/'.elves-session.json').write_text(json.dumps(state))
            target=alias/'.elves/runtime/packet.md'
            result=subprocess.run([sys.executable,str(cli),'team','helper-packet','--repo-root',str(alias),'--session',str(alias/'.elves-session.json'),'--task-id','task','--output',str(target)],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertTrue(target.is_file())


class CallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = {'protocol':1, 'executable':str(self.root/'fake.py'), 'state_dir':str(self.root/'mailbox'), 'actor_credential':str(self.root/'actor.json'), 'timeout_seconds':0.01}
        self.adapter = CallbackAdapter(self.config, self.root/'runtime')
        self.msg = {'message_id':'m1', 'run_id':'r1', 'task_id':'t1', 'recipient':'driver', 'kind':'progress', 'body':{'text':'ready'}}

    def tearDown(self): self.tmp.cleanup()

    def local_mailbox(self):
        root = self.root.resolve()
        state = dict(session(), worktree_path=str(root), run_id="r1")
        self.config["timeout_seconds"] = 10
        mailbox = Path(self.config["state_dir"])
        mailbox.mkdir()
        Path(self.config["actor_credential"]).write_text(json.dumps({"actor": dict(DRIVER, role="driver")}))
        Path(self.config["executable"]).write_text("""import json, sys
from pathlib import Path
args = sys.argv
root = Path(args[2])
action = args[3]
with (root / "calls").open("a") as log:
    print(action, file=log)
def arg(name):
    return args[args.index("--" + name) + 1]
if action == "capabilities":
    reply = {"protocol": 1, "delivery": "checkpoint", "automatic_wake": False}
elif action == "receive":
    messages = []
    for path in root.glob("*.queued"):
        messages.append(dict(json.loads(path.read_bytes()), receipt="claim", status="claimed"))
        path.rename(path.with_suffix(".claimed"))
    reply = {"messages": messages, "unresolved": []}
elif action == "post":
    raw = Path(arg("input")).read_bytes()
    mid = json.loads(raw)["message_id"]
    old = next(root.glob(mid + ".*"), None)
    if old:
        assert old.read_bytes() == raw
    else:
        (root / (mid + ".queued")).write_bytes(raw)
    reply = {"message_id": mid, "status": old.suffix[1:] if old else "queued"}
elif action in ("ack", "reconcile"):
    mid = arg("message-id")
    if action == "ack" and mid == "expired-ack":
        print(json.dumps({"error": "expired"}))
        sys.exit(1)
    if action == "reconcile":
        assert arg("outcome") == "consumed"
    (root / (mid + ".claimed")).rename(root / (mid + ".consumed"))
    reply = {"message_id": mid, "status": "consumed"}
else:
    raise AssertionError(action)
print(json.dumps(reply))
""")
        env = patch.dict(os.environ, {"XDG_CONFIG_HOME": str(root)})
        env.start()
        self.addCleanup(env.stop)
        self.assertEqual(team_command(root, state, "configure-callback", data=self.config)[1], 0)
        helper = root / "helper.json"
        helper.write_text(json.dumps({"actor": dict(HELPER, role="helper")}))
        sender = CallbackAdapter(dict(self.config, actor_credential=str(helper)), root / "sender")
        return root, state, sender, callback_for(state, root), mailbox

    def test_protocol_receives_explicit_positive_expiry(self):
        _, _, sender, _, mailbox = self.local_mailbox()
        for invalid in (0, -1, True):
            with self.assertRaises(ValidationIssue):
                sender.post(dict(self.msg, ttl_seconds=invalid))
        sender.post(dict(self.msg, ttl_seconds=604801))
        self.assertEqual(json.loads((mailbox / "m1.queued").read_bytes())["ttl_seconds"], 604801)

    def test_explicit_retry_observes_consumption_and_later_expiry(self):
        _, _, sender, driver, mailbox = self.local_mailbox()
        self.assertEqual(sender.post(self.msg)["status"], "queued")
        driver.checkpoint("before-review")
        driver.consume("m1", {"recorded": True})
        with self.subTest(result="consumed"):
            self.assertEqual(sender.retry("m1")["status"], "consumed")
        sender.post(dict(self.msg, message_id="m2"))
        (mailbox / "m2.queued").rename(mailbox / "m2.expired")
        with self.assertRaises(ValidationIssue):
            sender.retry("m2")
        self.assertEqual(sender.status()["outbox"][-1]["status"], "expired")

    def test_driver_credential_cannot_acknowledge_through_team_report(self):
        root, state, sender, driver, mailbox = self.local_mailbox()
        sender.post(self.msg)
        driver.checkpoint("before-review")
        state["team_parked"] = True
        config, decision = root / "config.json", root / "decision.json"
        config.write_text(json.dumps(self.config))
        decision.write_text('{"decision": "done"}')
        calls = (mailbox / "calls").read_bytes()
        script = Path(__file__).resolve().parents[1] / "scripts/cobbler_agents.py"
        for action in (["checkpoint", "--checkpoint", "before-review"],
                       ["reconcile", "--message-id", "m1", "--outcome", "consumed"],
                       ["consume", "--message-id", "m1", "--input", str(decision)]):
            with self.subTest(action=action[0]):
                result = subprocess.run([sys.executable, str(script), "team-report", *action,
                                         "--config", str(config), "--runtime", str(driver.path.parent)],
                                        cwd=root, capture_output=True, timeout=30)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"team_helper_credential", result.stdout)
        self.assertEqual((mailbox / "calls").read_bytes(), calls)
        self.assertEqual(driver.status()["inbox"][0]["status"], "received")

    def test_lost_receive_and_reconcile_replies_retain_the_decision(self):
        def protocol(*args):
            if args[0] == "capabilities":
                return {"protocol": 1, "delivery": "checkpoint", "automatic_wake": False}
            if args[0] == "receive":
                return {"messages": [], "unresolved": ["m1"]}
            self.assertEqual(args[0], "reconcile")
            raise ValidationIssue("team_callback_ambiguous", "lost reply")

        with patch.object(self.adapter, "call", side_effect=protocol):
            self.assertEqual(self.adapter.checkpoint("before-review")["unresolved"], ["m1"])
            with self.assertRaises(ValidationIssue) as unknown:
                self.adapter.reconcile("typo", "consumed")
            self.assertEqual(unknown.exception.code, "team_callback_message_missing")
            self.assertEqual(self.adapter.status()["inbox"], [])
            with self.assertRaises(ValidationIssue):
                self.adapter.reconcile("m1", "consumed")
        restarted = CallbackAdapter(self.config, self.root / "runtime")
        self.assertEqual(restarted.status()["inbox"], [{"message_id": "m1", "status": "decided"}])
        reply = {"message_id": "m1", "status": "consumed"}
        with patch.object(restarted, "call", return_value=reply) as call:
            self.assertEqual(restarted.reconcile("m1", "consumed"), reply)
            self.assertTrue(restarted.reconcile("m1", "consumed")["duplicate"])
            call.assert_called_once()
        self.assertEqual(restarted.status()["inbox"][0]["status"], "consumed")

    def test_reconcile_consumed_settles_received_and_decided_inbox(self):
        root, state, sender, driver, mailbox = self.local_mailbox()
        for mid in ("m1", "expired-ack"):
            sender.post(dict(self.msg, message_id=mid))
        driver.checkpoint("before-review")
        with self.assertRaises(ValidationIssue):
            driver.consume("expired-ack", {"decision": "done"})
        for mid in ("m1", "expired-ack"):
            result, code = team_command(root, state, "reconcile", "--message-id", mid,
                                        "--outcome", "consumed")
            self.assertEqual(code, 0, result)
        recovered = callback_for(state, root)
        with self.subTest(state="received"):
            self.assertEqual(recovered.checkpoint("before-readiness")["messages"], [])
        with self.subTest(state="decided"):
            self.assertEqual({r["status"] for r in recovered.status()["inbox"]}, {"consumed"})
        import hashlib
        artifact = root / "review.md"
        artifact.write_text("PASS @ " + "a" * 40)
        state["team"]["review"] = {"identity": REVIEWER, "head": "a" * 40, "clean": True,
                                   "artifact": str(artifact), "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest()}
        readiness_check(state, "a" * 40)
        self.assertEqual((mailbox / "calls").read_text().splitlines().count("ack"), 1)

    def test_ambiguous_send_persists_id_and_retry_uses_same_content(self):
        sent = []
        def call(*args):
            if args[0] == 'capabilities': return {'protocol':1,'delivery':'checkpoint','automatic_wake':False}
            sent.append(json.loads(Path(args[-1]).read_text()))
            if len(sent) == 1: raise ValidationIssue('team_callback_ambiguous','timeout')
            return {'message_id':'m1','status':'queued'}
        with patch.object(self.adapter, 'call', side_effect=call):
            with self.assertRaises(ValidationIssue): self.adapter.post(self.msg)
            recovered = CallbackAdapter(self.config, self.root/'runtime')
            with patch.object(recovered,'call',side_effect=call): recovered.retry('m1')
        self.assertEqual(sent[0],sent[1])
        self.assertEqual(recovered.status()['outbox'][0]['status'],'stored')

    def test_duplicate_id_mismatch_rejected_before_call(self):
        with patch.object(self.adapter,'retry',return_value={}): self.adapter.post(self.msg)
        with self.assertRaises(ValidationIssue): self.adapter.post({**self.msg,'body':{'text':'changed'}})

    def test_parked_driver_cannot_ack_and_lost_reply_preserves_one_decision(self):
        from cobbler_runtime.teams import callback_for
        root = self.root.resolve()
        state = dict(session(), worktree_path=str(root), run_id="r1")
        incoming = {**self.msg, "receipt": "first", "sender": HELPER, "status": "claimed"}
        acks = []

        def call(*args):
            if args[0] == "capabilities":
                return {"protocol": 1, "delivery": "checkpoint", "automatic_wake": False}
            if args[0] == "receive":
                return {"messages": [incoming]}
            acks.append(args)
            if len(acks) == 1:
                raise ValidationIssue("team_callback_ambiguous", "reply lost")
            return {"message_id": "m1", "status": "consumed"}

        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(root)}), patch.object(CallbackAdapter, "call", side_effect=call):
            self.assertEqual(team_command(root, state, "configure-callback", data=self.config)[1], 0)
            adapter = callback_for(state, root)
            adapter.checkpoint("before-review")
            args = ("consume", "--message-id", "m1")
            state["team_parked"] = True
            self.assertEqual(team_command(root, state, *args, data={"decision": "held"})[1], 1)
            self.assertEqual(acks, [])
            self.assertEqual(adapter.status()["inbox"][0]["status"], "received")
            state["team_parked"] = False
            self.assertEqual(team_command(root, state, *args, data={"decision": "done"})[1], 1)
            self.assertEqual(adapter.status()["inbox"][0]["status"], "decided")
            self.assertEqual(team_command(root, state, *args, data={"decision": "changed"})[1], 1)
            self.assertEqual(team_command(root, state, *args, data={"decision": "done"})[1], 0)
            self.assertEqual(acks, [("ack", "--actor", self.config["actor_credential"],
                                     "--message-id", "m1", "--receipt", "first")] * 2)
            self.assertEqual(adapter.status()["inbox"][0]["status"], "consumed")

    def test_driver_can_resolve_failed_delivery_without_posting_again(self):
        from cobbler_runtime.teams import callback_for
        root = self.root.resolve()
        state = dict(session(), worktree_path=str(root), run_id="r1")
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(root)}), patch.object(CallbackAdapter, "call") as call:
            call.return_value = {"protocol": 1, "delivery": "checkpoint", "automatic_wake": False}
            self.assertEqual(team_command(root, state, "configure-callback", data=self.config)[1], 0)
            adapter = callback_for(state, root)
            for status in ("expired", "retired", "unresolved"):
                call.side_effect = [call.return_value, {"message_id": status, "status": status}]
                with self.assertRaises(ValidationIssue):
                    adapter.post(dict(self.msg, message_id=status))
                call.reset_mock()
                args = ("resolve-delivery", "--message-id", status)
                proof = {"driver": DRIVER, "outcome": "abandoned", "status": status,
                         "evidence": "inspected transport and stopped task"}
                for invalid in (dict(proof, driver=HELPER), dict(proof, evidence="")):
                    self.assertEqual(team_command(root, state, *args, data=invalid)[1], 1)
                self.assertEqual(team_command(root, state, *args, data=proof)[1], 0)
                self.assertEqual(team_command(root, state, *args, data=proof)[1], 0)
                self.assertEqual(adapter.retry(status)["status"], "resolved")
                self.assertEqual(adapter.post(dict(self.msg, message_id=status))["status"], "resolved")
                call.assert_not_called()
            self.assertEqual({row["status"] for row in adapter.status()["outbox"]}, {"resolved"})

    def test_busy_checkpoint_never_calls_transport(self):
        with patch.object(self.adapter,'call') as call:
            with self.assertRaises(ValidationIssue): self.adapter.checkpoint('batch-boundary',parked=True)
            call.assert_not_called()

    def test_receive_is_persistent_until_host_consumes(self):
        incoming = {**self.msg, 'receipt':'receipt', 'sender':HELPER, 'status':'claimed'}
        def call(*args):
            if args[0] == 'capabilities': return {'protocol':1,'delivery':'checkpoint','automatic_wake':False}
            if args[0] == 'receive': return {'messages':[incoming],'unresolved':[]}
            return {'status':'consumed'}
        with patch.object(self.adapter,'call',side_effect=call):
            self.assertEqual(len(self.adapter.checkpoint('before-review')['messages']),1)
            self.adapter.consume('m1', {'decision':'recorded'})
            self.assertEqual(self.adapter.checkpoint('before-review')['messages'],[])
            with self.assertRaises(ValidationIssue): self.adapter.consume('m1', {'decision':'different'})

    def test_real_subprocess_timeout_and_closed_stdin(self):
        script = Path(self.config['executable'])
        script.write_text('#!'+sys.executable+'\nimport sys,time\nassert sys.stdin.read()==""\ntime.sleep(0.1)\n')
        script.chmod(0o700)
        with self.assertRaises(ValidationIssue) as cm: self.adapter.probe()
        self.assertEqual(cm.exception.code,'team_callback_ambiguous')

    def test_protocol_mismatch(self):
        with patch.object(self.adapter,'call',return_value={'protocol':2,'delivery':'checkpoint','automatic_wake':False}):
            with self.assertRaises(ValidationIssue): self.adapter.probe()

    def test_failed_probe_does_not_poison_config(self):
        with patch.object(self.adapter,'call',side_effect=ValidationIssue('bad','failed')):
            with self.assertRaises(ValidationIssue): self.adapter.probe()
        corrected={**self.config,'executable':str(self.root/'correct.py')}
        recovered=CallbackAdapter(corrected,self.root/'runtime')
        with patch.object(recovered,'call',return_value={'protocol':1,'delivery':'checkpoint','automatic_wake':False}): recovered.probe()
        with self.assertRaises(ValidationIssue): CallbackAdapter(self.config,self.root/'runtime')

    def test_expired_or_unresolved_outbox_remains_blocked(self):
        for status in ('expired','unresolved','retired'):
            def call(*args):
                if args[0]=='capabilities': return {'protocol':1,'delivery':'checkpoint','automatic_wake':False}
                return {'message_id':status,'status':status}
            with patch.object(self.adapter,'call',side_effect=call):
                with self.assertRaises(ValidationIssue): self.adapter.post({**self.msg,'message_id':status})
        self.assertEqual({row['status'] for row in self.adapter.status()['outbox']},{'expired','unresolved','retired'})

    def test_subprocess_does_not_inherit_provider_secrets(self):
        script=Path(self.config['executable'])
        script.write_text('import os,json\nassert "XAI_API_KEY" not in os.environ\nassert "ANTHROPIC_API_KEY" not in os.environ\nprint(json.dumps({"protocol":1,"delivery":"checkpoint","automatic_wake":False}))\n')
        self.adapter.config['timeout_seconds']=10
        with patch.dict(os.environ,{'XAI_API_KEY':'private-test-value','ANTHROPIC_API_KEY':'private-test-value'}): self.adapter.probe()

    def test_reclaimed_consumed_message_only_acknowledges(self):
        incoming={**self.msg,'receipt':'first','sender':HELPER,'status':'claimed'}
        receipts=[]
        def call(*args):
            if args[0]=='capabilities': return {'protocol':1,'delivery':'checkpoint','automatic_wake':False}
            if args[0]=='receive': return {'messages':[incoming],'unresolved':[]}
            receipts.append(args[-1]); return {'status':'consumed'}
        with patch.object(self.adapter,'call',side_effect=call):
            self.adapter.checkpoint('before-review'); self.adapter.consume('m1',{'done':True})
            incoming['receipt']='second'
            self.assertEqual(self.adapter.checkpoint('before-review')['messages'],[])
            self.assertEqual(receipts,['first','second'])


class CallbackConcurrencyTests(unittest.TestCase):
    def test_100_reports_persist_without_loss(self):
        from concurrent.futures import ThreadPoolExecutor
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = {'protocol':1,'executable':str(root/'fake'),'state_dir':str(root/'state'),'actor_credential':str(root/'cred')}
            adapter = CallbackAdapter(config, root/'runtime')
            def call(*args):
                if args[0] == 'capabilities': return {'protocol':1,'delivery':'checkpoint','automatic_wake':False}
                message = json.loads(Path(args[-1]).read_text())
                return {'message_id':message['message_id'],'status':'queued'}
            with patch.object(adapter,'call',side_effect=call):
                def post(index):
                    return adapter.post({'message_id':str(index),'run_id':'r','task_id':'t','recipient':'driver','kind':'progress','body':{'index':index}})
                with ThreadPoolExecutor(max_workers=8) as pool:
                    self.assertEqual(len(list(pool.map(post, range(100)))),100)
            self.assertEqual(len(adapter.status()['outbox']),100)
            self.assertTrue(all(row['status']=='stored' for row in adapter.status()['outbox']))

    def test_message_limit_precedes_transport(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = {'protocol':1,'executable':str(root/'fake'),'state_dir':str(root/'state'),'actor_credential':str(root/'cred')}
            adapter = CallbackAdapter(config,root/'runtime')
            with patch.object(adapter,'call') as call:
                with self.assertRaises(ValidationIssue): adapter.post({'message_id':'too-large','body':{'text':'x'*65536}})
                call.assert_not_called()


@unittest.skipUnless(os.environ.get('ELVES_TEST_LANTERN_MAILBOX'), 'Set ELVES_TEST_LANTERN_MAILBOX for cross-repository protocol qualification')
class LiveLanternProtocolTests(unittest.TestCase):
    def test_near_limit_batch_remains_consumable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); state=root/'mailbox'; state.mkdir()
            exe=Path(os.environ['ELVES_TEST_LANTERN_MAILBOX']).resolve()
            for actor, peer in [('driver','helper'),('helper','driver')]:
                definition={'actor_id':actor,'run_id':'r','role':actor,'server_id':'server','pane_id':actor,'session_id':actor+'-session','kind':'codex','model':'gpt-6-astra','generation':'g','task_ids':['t'],'peers':[peer]}
                source=root/(actor+'.json'); source.write_text(json.dumps(definition))
                command=[sys.executable,str(exe),'--state-dir',str(state),'register','--input',str(source),'--output',str(state/(actor+'-credential.json'))]
                subprocess.run(command,check=True,stdout=subprocess.DEVNULL)
            def make(actor):
                return CallbackAdapter({'protocol':1,'executable':str(exe),'state_dir':str(state),'actor_credential':str(state/(actor+'-credential.json'))},root/(actor+'-runtime'))
            helper=make('helper'); driver=make('driver')
            for index in range(20):
                helper.post({'message_id':str(index),'run_id':'r','task_id':'t','recipient':'driver','kind':'progress','body':{'text':'x'*58000}})
            seen=[]
            for _ in range(20):
                messages=driver.checkpoint('before-review')['messages']
                if not messages: break
                for message in messages:
                    seen.append(message['message_id'])
                    driver.consume(message['message_id'], {'recorded':True})
            self.assertEqual(len(seen),20)
            self.assertEqual(len(set(seen)),20)
            self.assertEqual(helper.retry('0')['status'],'consumed')


if __name__ == '__main__': unittest.main()
