"""Local tests for patrol state, no Mail or network needed."""
import importlib.util
import os
from pathlib import Path
import secrets
import signal
import sys
import time
from types import SimpleNamespace as NS
import fcntl
import tempfile
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("prototype", Path(__file__).resolve().parents[1]/"bin/boardwatcher.py")
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)
_loader = importlib.machinery.SourceFileLoader("orrery_board_beside_the_watcher", str(Path(__file__).resolve().parents[1]/"bin/orrery-board"))
BOARD = importlib.util.module_from_spec(importlib.util.spec_from_loader(_loader.name, _loader))
_kept, sys.dont_write_bytecode = sys.dont_write_bytecode, True
_loader.exec_module(BOARD)  # what the stand-in boards take from the real one: how a usage limit is read
sys.dont_write_bytecode = _kept


class Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/"test.json"
        # Never the real folder: a sticker puts its sender's credential there.
        self.runtime = Path(temp.name)/"orrery-runtime"
        self.runtime.mkdir(mode=0o700)
        env = patch.dict(os.environ, AGENTSTACK_RUNTIME_DIR=str(self.runtime))
        env.start()
        self.addCleanup(env.stop)
        self.cfg = dict(board="demo", coordinator="Alpha", targets={"Alpha": 10, "Beta": 11},
                        id=12, name="BlueBell", project_id=1, secret="dummy")
        self.d = dict(events={}, pending={}, timeout=60, history=[])
        self.ready = set(self.cfg["targets"])
        self.obs = {"x": dict(agent="Beta", route="direct", code="run_exited", key="Beta:run_exited", action="check")}
        self.client = Mock()
        self.client.send.return_value = 123
        self.client.name_available.return_value = True
        hide = patch.object(w, "emit")
        hide.start()
        self.addCleanup(hide.stop)

    def go(self, t=100):
        return w.advance(self.d, self.obs, self.ready, self.cfg, t)

    def send(self):
        self.go()
        with patch.object(w.time, "time", return_value=100):
            return w.dispatch(self.client, self.cfg, self.d, self.path, "Beta", ["x"])

    def test_direct_and_no_repeat(self):
        self.send()
        self.d = w.read(self.path)
        self.assertEqual(self.go(145), {})
        self.assertEqual(self.d["events"]["x"]["mid"], 123)

    def test_escalation_once(self):
        self.send()
        groups = self.go(161)
        self.assertEqual(groups, {"Alpha": ["x"]})
        with patch.object(w.time, "time", return_value=161):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", ["x"])
        self.assertEqual(self.d["events"]["x"]["state"], "escalated")
        self.assertFalse(self.go(201))
        self.assertFalse(self.go(222))
        self.assertEqual(self.d["events"]["x"]["state"], "owner")

    def test_ack_buys_time_but_is_not_resolution(self):
        result = self.send()
        e = self.d["events"]["x"]
        args = NS(action="ack", id=e["id"], ref=result["ref"], by="Beta")
        with patch.object(w.time, "time", return_value=106):
            w.handle_event(args, self.d, self.path)
        self.assertEqual(self.go(172), {})
        self.assertEqual(self.go(226), {"Alpha": ["x"]})

    def test_wrong_ref(self):
        self.send()
        e = self.d["events"]["x"]
        with self.assertRaises(w.Stop):
            w.handle_event(NS(action="ack", id=e["id"], ref="old", by="Beta"), self.d, self.path)

    def test_resolved_then_new_episode(self):
        self.send()
        old = self.d["events"]["x"]["id"]
        w.advance(self.d, {}, self.ready, self.cfg, 110)
        self.assertEqual(self.d["history"][-1]["state"], "resolved")
        self.go(135)
        self.assertNotEqual(old, self.d["events"]["x"]["id"])

    def test_dismiss_until_absent(self):
        self.send()
        e = self.d["events"]["x"]
        w.handle_event(NS(action="dismiss", id=e["id"], board="demo", confirm="demo"), self.d, self.path)
        self.assertFalse(self.go(1000))
        self.assertEqual(e["state"], "dismissed")

    def test_unpinned_recipient_goes_to_coordinator(self):
        self.cfg["targets"].pop("Beta")
        self.assertEqual(self.go(), {"Alpha": ["x"]})

    def test_deferral(self):
        self.ready.remove("Beta")
        self.assertFalse(self.go())
        self.assertEqual(self.go(161), {"Alpha": ["x"]})

    def test_no_coordinator(self):
        self.ready.clear()
        self.assertFalse(self.go())
        self.assertFalse(self.go(161))
        self.assertEqual(self.d["events"]["x"]["state"], "owner")

    def test_owner_no_mail(self):
        self.obs["x"]["route"] = "owner"
        self.assertFalse(self.go())
        self.assertEqual(self.d["events"]["x"]["state"], "owner")

    def test_batch(self):
        self.obs["y"] = dict(self.obs["x"], code="log_missing")
        self.assertEqual(len(self.go()), 1)
        b = w.make_batch(self.d, ["x", "y"], "Beta", 100)
        self.assertEqual(b["counts"], {"run_exited": 1, "log_missing": 1})

    def uncertain(self):
        self.client.send.side_effect = TimeoutError("private response")
        with self.assertRaisesRegex(w.Stop, "^uncertain-delivery-bw-[0-9a-f]+$"):
            self.send()
        self.d = w.read(self.path)
        self.assertFalse(self.go(1111))
        return next(iter(self.d["pending"]))

    def test_unknown_then_delivered(self):
        ref = self.uncertain()
        submitted = self.d["pending"][ref]["at"]
        with patch.object(w.time, "time", return_value=submitted+65):
            w.resolve(NS(ref=ref, verdict="delivered", mid=19), self.d, self.path)
        self.assertEqual(self.d["events"]["x"]["mid"], 19)
        self.assertEqual(self.d["history"][-1]["at"], submitted+65)
        self.assertEqual(self.go(submitted+65), {"Alpha": ["x"]})
        self.assertFalse(self.d["pending"])

    def test_unknown_then_not_delivered(self):
        ref = self.uncertain()
        w.resolve(NS(ref=ref, verdict="not-delivered"), self.d, self.path)
        self.assertEqual(self.go(109), {"Beta": ["x"]})

    def test_new_run(self):
        item = self.obs["x"]
        a = w.key_for(item, {"Beta": dict(pid=1, running_since="today")})
        self.assertEqual(a, w.key_for(dict(item, tail="private"), {"Beta": dict(pid=1, running_since="today")}))
        self.assertNotEqual(a, w.key_for(item, {"Beta": dict(pid=1, running_since="tomorrow")}))

    def test_non_instance_and_wrong_server(self):
        for scope, host in [("project", "a"), ("instance", "b"), ("instance", " ")]:
            m = w.Mail(1)
            m.call = Mock(return_value=dict(status="ok", scope_mode=scope, server_instance_id=host))
            with self.assertRaises(w.Stop):
                m.preflight("a")

    def test_changed_recipient(self):
        m = w.Mail(1)
        m.lookup = Mock(return_value=dict(id=99, project_id=1))
        with self.assertRaises(w.Stop):
            m.recipient(self.cfg, "Beta")

    def test_instance_requests_omit_project_key_even_when_schema_lists_it(self):
        client = w.Mail(1)
        client.rpc = Mock(return_value={"structuredContent": {"ok": True}})
        for name in w.CAPS:
            client.call(name)
            self.assertNotIn("project_key", client.rpc.call_args.args[1]["arguments"])
        with self.assertRaises(w.Stop):
            client.call("whois", project_key=None)
        self.assertEqual(client.rpc.call_count, len(w.CAPS))

    def test_receipt_uses_numeric_project_id_and_nonempty_delivery_project(self):
        client = w.Mail(1)
        self.go()
        batch = w.make_batch(self.d, ["x"], "Beta", 100)
        payload = {"id": 9, "project_id": 1, "sender_id": 12, "from": "BlueBell", "to": ["Beta"],
                   "topic": "bw-demo", "subject": "[BoardWatcher] demo " + batch["ref"]}
        delivery = dict(project="/canonical", payload=payload)
        client.call = Mock(return_value=dict(verified_sender=True, count=1, deliveries=[delivery]))
        self.assertEqual(client.send(self.cfg, batch), 9)
        for key in ("", " ", None, 7):
            with patch.dict(delivery, project=key), self.assertRaises(w.Stop):
                client.send(self.cfg, batch)
        with patch.dict(payload, project_id=999), self.assertRaises(w.Stop):
            client.send(self.cfg, batch)

    def test_retire_rejects_unexpected_project_and_incomplete_receipt(self):
        self.installed("off")
        with patch.object(w, "Mail") as mail:
            m = mail.return_value
            m.owner.return_value = False
            for extra in ({}, {"project_key": "/alias"}):
                m.call.return_value = dict(status="retired", agent_name="BlueBell", **extra)
                with self.assertRaisesRegex(w.Stop, "retirement-uncertain"):
                    self.command("retire", confirm="BlueBell")
                self.assertEqual(w.read(self.owner)["phase"], "ready")
            self.local.set_watcher_mark.assert_not_called()

    def test_invalid_receipt(self):
        m = w.Mail(1)
        m.call = Mock(return_value=dict(verified_sender=False))
        self.go()
        with self.assertRaises(w.Stop):
            m.send(self.cfg, w.make_batch(self.d, ["x"], "Beta", 50))

    def test_unhealthy_watcher(self):
        for row in [{}, dict(status="red", watcher_running=True),
                    dict(status="green", watcher_running=False), dict(status="green", watcher_running=True,
                                                                       signal_sessions_known=False)]:
            with self.assertRaises(w.Stop):
                w.delivery_health(NS(dashboard=lambda _: row))

    def test_bad_permissions(self):
        w.save(self.path, {})
        self.path.chmod(0o644)
        with self.assertRaises(w.Stop):
            w.private(self.path)

    def test_review_hint_and_private_action(self):
        self.obs["x"]["action"] = "local-only"
        self.go()
        mail = w.Mail(1)
        mail.call = Mock(return_value=dict(verified_sender=False))
        for target in ("Alpha", "Beta"):
            with self.assertRaises(w.Stop):
                mail.send(self.cfg, w.make_batch(self.d, ["x"], target, 100))
            body, subject = (mail.call.call_args.kwargs[k] for k in ("body_md", "subject"))
            ref = subject.split()[-1]
            self.assertIn("`orrery-board watcher take demo %s --by %s`" % (ref, target), body)
            self.assertEqual("窓口向け" in body, target == "Alpha")
            self.assertNotIn("local-only", body)

    def test_complete_mail_schema_and_nullable_fields(self):
        def schema(fields):
            props = {k: {"type": kind} for k, kind in fields.items()}
            if "to" in props:
                props["to"]["items"] = {"type": "string"}
            return {"type": "object", "properties": props}

        m = w.Mail(1)
        m.call = Mock(return_value=dict(status="ok", scope_mode="instance", server_instance_id="test"))
        specs = {name: schema(fields) for name, fields in w.CAPS.items()}
        listing = {"tools": [dict(name=name, inputSchema=s) for name, s in specs.items()]}
        m.rpc = Mock(return_value=listing)
        registration = specs["register_agent"]
        registration["properties"]["existing_agent_id"] = {"anyOf": [{"type": "integer"}, {"type": "null"}]}
        self.assertEqual(m.preflight(), "test")
        for tool, key in (("send_message", "body_md"), ("send_message", "auto_contact_if_blocked"),
                          ("whois", "include_recent_commits"), ("retire_agent", "registration_token")):
            prop = specs[tool]["properties"].pop(key)
            with self.assertRaises(w.Stop):
                m.preflight()
            specs[tool]["properties"][key] = prop
        with patch.dict(registration, required=["name"]):
            self.assertEqual(m.preflight(), "test")
        for obj, change in [(listing, dict(nextCursor="next")), (registration, dict(required=["existing_agent_id"])),
                            (registration, dict(required=["project_key"])),
                            (specs["health_check"], dict(required=["key"])),
                            (specs["send_message"]["properties"], dict(to={"type": "array", "items": {"type": "integer"}})),
                            (registration["properties"], dict(existing_agent_id={"type": "string"}))]:
            with patch.dict(obj, change), self.assertRaises(w.Stop):
                m.preflight()

    def installed(self, mode="active"):
        self.d.update(version=3, board="demo", mode=mode, interval=300, changed=time.time(),
                      scope="instance", instance="test", root=str(self.path.parent.resolve()), created="start",
                      targets=self.cfg["targets"].copy())
        self.cfg.update(port=1, scope="instance", instance="test", interval=300, timeout=60, patrol_created=True,
                        root=str(self.path.parent.resolve()), created="start", phase="ready", secret=secrets.token_hex(32))
        self.owner = self.path.parent/"owner.json"
        self.local = NS(load=Mock(return_value=(self.path.parent/".orrery-board"/"demo",
                                                dict(name="demo", created_at="start", mail_instance_id="test"), {}, {})),
                        set_watcher_mark=Mock(), WATCHER_MARK="watcher.json", read_cache=Mock(return_value={}),
                        watcher_summary=Mock(return_value=None))
        self.local.board_dir = Mock(side_effect=lambda _: self.local.load.return_value[0])
        self.local.read_json = Mock(side_effect=lambda p, default: self.local.load.return_value[1]
                                    if p.name == "board.json" else default)
        w.save(self.owner, self.cfg)
        w.save(self.path, self.d)

    def command(self, action, **args):
        return w.command(self.local, NS(board="demo", action=action, **args), self.path.parent, self.path)

    def test_patrol_targets_are_valid_unique_and_match_owner_before_mail(self):
        self.installed()
        with patch.object(w, "Mail") as mail:
            for bad in (None, [], {}, {"": 10}, {"Alpha": True}, {"Alpha": 0}, {"Alpha": 10, "Beta": 10}):
                with self.assertRaisesRegex(w.Stop, "invalid-patrol"):
                    w.validate_patrol(dict(self.d, targets=bad))
            for other in ({"Alpha": 10}, {"Alpha": 11, "Beta": 10}, {"Alpha": 10, "Beta": 99}):
                w.save(self.path, dict(self.d, targets=other))
                with self.assertRaisesRegex(w.Stop, "invalid-owner"):
                    self.command("tick", apply=True)
                self.assertEqual(w.read(self.path)["failures"], 1)
            mail.assert_not_called()

    def test_damaged_identity_stops_before_mail_and_counts_failure(self):
        self.installed()
        with patch.object(w, "Mail") as mail:
            for change in [dict(id=None), dict(id=True), dict(project_id=0), dict(name=""), dict(phase="enrolling"),
                           dict(targets={"Alpha": 12}), dict(targets={"Beta": 11}), dict(targets={"Alpha": 10, "Beta": 10})]:
                w.save(self.owner, dict(self.cfg, **change))
                with self.assertRaises(w.Stop):
                    self.command("tick", apply=True)
            self.owner.unlink()
            with self.assertRaises(FileNotFoundError):
                self.command("tick", apply=True)
            self.assertEqual(w.read(self.path)["failures"], 9)
            self.command("mode", to="off")
            self.command("tick", apply=True)
            self.assertEqual(w.read(self.path)["mode"], "off")
            mail.assert_not_called()

    def test_no_unsafe_patrol_or_dangling_pending(self):
        self.installed()
        ref, key = self.persist_uncertain()
        w.validate_patrol(self.d)
        for change in [dict(mode="unexpected"), dict(timeout=False), dict(interval=59), dict(events={}),
                       dict(last_ok=time.time()+301), dict(last_mail=float("inf")), dict(changed=float("nan"))]:
            with self.assertRaises(w.Stop):
                w.validate_patrol(dict(self.d, **change))
        self.d["pending"][ref]["keys"].append(key)
        with self.assertRaises(w.Stop):
            w.validate_patrol(self.d)

    def test_retire_can_finish_locally_only_after_exact_authentication(self):
        self.installed("off")
        retired = dict(name="BlueBell", id=12, project_id=1, program=w.PROGRAM, retired_at="yesterday")
        with patch.object(w.Mail, "preflight") as preflight, patch.object(w.Mail, "call") as call:
            call.return_value = dict(retired, id=999)
            with self.assertRaises(w.Stop):
                self.command("retire", confirm="BlueBell")
            self.assertEqual(w.read(self.owner)["phase"], "ready")
            call.return_value = retired
            with self.assertRaises(w.Stop):
                w.connect(self.cfg, [])
            self.command("retire", confirm="BlueBell")
            preflight.assert_called_with("test")
            self.assertEqual([c.args[0] for c in call.call_args_list], ["register_agent"]*3)
            self.assertEqual(w.read(self.owner)["phase"], "retired")
            self.assertNotIn("secret", w.read(self.owner))
            with self.assertRaises(w.Stop):
                self.command("check")

    def test_ready_owner_survives_interrupted_patrol_creation(self):
        self.installed("shadow")
        w.save(self.owner, dict(self.cfg, patrol_created=False))
        self.path.unlink()
        with patch.object(w.Mail, "preflight"), patch.object(w.Mail, "call") as call:
            profile = dict(name="BlueBell", id=12, project_id=1, program=w.PROGRAM)
            call.return_value = profile
            self.command("check")
            self.assertEqual(w.emit.call_args.kwargs["mode"], "absent")
            with self.assertRaises(w.Stop):
                self.command("retire", confirm="SomeoneElse")
            with self.assertRaises(FileNotFoundError):
                self.command("tick", apply=True)
            call.side_effect = [profile, dict(status="retired", agent_name="BlueBell", project_key=None),
                                dict(profile, retired_at="today")]
            self.command("retire", confirm="BlueBell")
            self.assertFalse(self.path.exists())
            self.assertEqual(w.read(self.owner)["phase"], "retired")
            self.assertNotIn("secret", w.read(self.owner))

    def test_missing_patrol_requires_positive_evidence_of_first_save_interruption(self):
        self.installed("off")
        self.path.unlink()
        legacy = dict(self.cfg)
        legacy.pop("patrol_created")
        with patch.object(w, "Mail") as client:
            for owner, mode in ((self.cfg, None), (legacy, None),
                                (dict(self.cfg, patrol_created=False), "active"),
                                (dict(self.cfg, patrol_created=False), "shadow")):
                if mode:
                    self.local.read_json = Mock(return_value=dict(version=2, mode=mode, scope="instance", instance="test"))
                w.save(self.owner, owner)
                for action in ("check", "retire"):
                    with self.assertRaisesRegex(w.Stop, "restore-patrol-and-review-deliveries"):
                        self.command(action, confirm="BlueBell")
            client.assert_not_called()

    def test_namesake_cannot_access_or_change_any_private_state(self):
        self.installed()
        folder, board, members, plan = self.local.load.return_value
        commands = (("events", {}), ("ack", {}), ("dismiss", {}), ("resolve", {}),
                    ("mode", dict(to="off")), ("mode", dict(to="shadow")),
                    ("retire", dict(confirm="BlueBell")), ("check", {}), ("plist", dict(job="tick")),
                    ("plist", dict(job="guard")), ("tick", dict(apply=True)))
        before = self.path.read_bytes()
        with patch.object(w, "Mail") as mail, patch.object(w, "save") as save:
            for place, record in [(folder, dict(board, created_at="new")), (folder, dict(board, name="other")),
                                  (folder.parent/"changed"/"demo", board)]:
                self.local.load.return_value = (place, record, members, plan)
                for command, args in commands:
                    with self.subTest(command=command), self.assertRaisesRegex(w.Stop, "watcher-board-mismatch"):
                        self.command(command, **args)
            save.assert_not_called()
            mail.assert_not_called()
            self.local.set_watcher_mark.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)

    def test_unavailable_board_allows_inspection_and_local_stop(self):
        self.installed()
        self.local.load.side_effect = SystemExit("no board")
        self.local.board_dir = Mock(side_effect=SystemExit("unknown"))
        self.command("events", history=False)
        self.assertEqual(w.emit.call_args.kwargs["events"], [])
        for action in ("tick", "check", "retire"):
            with self.assertRaisesRegex(w.Stop, "watcher-board-unavailable"):
                self.command(action, apply=True, confirm="BlueBell")
        self.command("mode", to="off")
        self.assertFalse(w.emit.call_args.kwargs["mark_updated"])
        saved = w.read(self.path)
        self.assertEqual((saved["mode"], saved["switching"]["to"]), ("off", "off"))
        self.local.set_watcher_mark.assert_not_called()
        self.local.load.side_effect = None
        self.command("mode", to="off")
        self.assertNotIn("switching", w.read(self.path))

    def test_missing_board_allows_safe_retirement_without_writing_a_mark(self):
        for no_patrol in (False, True):
            self.installed("off")
            if no_patrol:
                w.save(self.owner, dict(self.cfg, patrol_created=False))
                self.path.unlink()
            self.local.load.side_effect = SystemExit("missing")
            self.local.board_dir.side_effect = SystemExit("deleted")
            with patch.object(w, "Mail") as mail:
                mail.return_value.owner.return_value = True
                self.command("retire", confirm="BlueBell")
            self.assertEqual(w.emit.call_args.kwargs["result"], "retired")
            self.assertFalse(w.emit.call_args.kwargs["mark_updated"])
            self.assertEqual(w.read(self.owner)["phase"], "retired")
            self.local.set_watcher_mark.assert_not_called()

    def test_stop_with_no_owner_and_unusable_binding_never_writes_a_board_mark(self):
        for damage in (dict(root=None), dict(created=42), dict(root=[], created={}), dict(root="", created="")):
            self.installed()
            self.owner.unlink()
            w.save(self.path, dict(self.d, **damage))
            self.command("mode", to="off")
            state = w.read(self.path)
            self.assertEqual(state["mode"], "off")
            self.assertEqual(state["switching"]["from"], "active")
            self.assertIs(w.emit.call_args.kwargs["mark_updated"], False)
            self.local.set_watcher_mark.assert_not_called()

    def test_missing_one_binding_field_still_rejects_a_known_namesake(self):
        self.installed()
        self.owner.unlink()
        for damage in (dict(root=None, created="other"), dict(root="/elsewhere", created=None)):
            w.save(self.path, dict(self.d, **damage))
            with self.assertRaisesRegex(w.Stop, "watcher-board-mismatch"):
                self.command("mode", to="off")
            self.assertEqual(w.read(self.path)["mode"], "active")

    def test_private_patrol_creation_must_be_persisted_before_operation(self):
        b = self.demo_board()
        self.d.update(mode="shadow")
        w.save(self.path, self.d)
        w.save(self.owner, dict(self.cfg, patrol_created=False))
        args = NS(action="mode", board="demo", to="shadow")
        with patch.object(w, "save", side_effect=OSError("full")), self.assertRaises(OSError):
            w.command(b, args, self.path.parent, self.path)
        b.set_watcher_mark.assert_not_called()
        self.assertFalse(w.read(self.owner)["patrol_created"])
        w.command(b, args, self.path.parent, self.path)
        self.assertTrue(w.read(self.owner)["patrol_created"])
        self.path.unlink()
        b.watcher_summary.return_value = None
        with patch.object(w, "Mail") as mail, self.assertRaisesRegex(w.Stop, "restore-patrol"):
            w.command(b, NS(action="retire", board="demo", confirm="BlueBell"), self.path.parent, self.path)
        mail.assert_not_called()

    def test_bound_plan_error_counts_failure_before_any_send(self):
        self.installed("shadow")
        self.local.load.side_effect = SystemExit("damaged plan")
        with patch.object(w, "Mail") as mail, self.assertRaises(SystemExit):
            self.command("tick", apply=True)
        self.assertEqual(w.read(self.path)["failures"], 1)
        mail.assert_not_called()

    def test_off_ticks_do_not_need_the_board_or_owner(self):
        self.installed("off")
        self.owner.unlink()
        self.local.load.side_effect = SystemExit("missing")
        with patch.object(w, "Mail") as mail, patch.object(w, "save") as save:
            for apply in (True, False):
                self.command("tick", apply=apply)
                self.assertEqual(w.emit.call_args.kwargs, {"result": "off"})
            self.local.load.assert_not_called()
            mail.assert_not_called()
            save.assert_not_called()

    def test_repeated_off_with_unreadable_board_does_not_change_switching(self):
        self.installed("off")
        self.local.load.side_effect = SystemExit("missing")
        self.local.board_dir = Mock(side_effect=OSError())
        for extra in ({}, {"switching": {"from": "active", "to": "off", "at": time.time()-30}}):
            w.save(self.path, dict(self.d, **extra))
            before = self.path.read_bytes()
            with patch.object(w, "save") as save:
                self.command("mode", to="off")
                save.assert_not_called()
            self.assertEqual(before, self.path.read_bytes())
            self.assertIs(w.emit.call_args.kwargs["mark_updated"], False)

    def test_non_object_board_file_cannot_prevent_local_stop(self):
        for record in (None, ["name", "created_at"], "name", 7):
            self.installed()
            self.local.load.side_effect = SystemExit("broken")
            self.local.board_dir = Mock(return_value=self.local.load.return_value[0])
            self.local.read_json = Mock(return_value=record)
            self.command("mode", to="off")
            self.assertEqual(w.read(self.path)["mode"], "off")
            self.assertEqual(w.emit.call_args.kwargs["result"], "stopped-locally")
            self.local.set_watcher_mark.assert_not_called()

    def test_unreadable_namesake_is_still_a_different_registry(self):
        self.installed()
        self.local.load.side_effect = OSError()
        self.local.board_dir = Mock(return_value=self.path.parent/"other"/".orrery-board"/"demo")
        with self.assertRaisesRegex(w.Stop, "watcher-board-mismatch"):
            self.command("mode", to="off")
        self.local.board_dir.return_value = self.local.load.return_value[0]
        self.local.read_json = Mock(return_value=dict(name="demo", created_at="reused"))
        with self.assertRaisesRegex(w.Stop, "watcher-board-mismatch"):
            self.command("mode", to="off")
        self.assertEqual(w.read(self.path)["mode"], "active")

    def test_corrupt_patrol_is_not_a_missing_patrol(self):
        self.installed("active")
        w.save(self.path, [])
        with patch.object(w, "Mail") as client:
            for action in ("check", "retire"):
                with self.assertRaises(w.Stop):
                    self.command(action, confirm="BlueBell")
            client.assert_not_called()

    def test_retirement_refuses_an_unfinished_legacy_stop(self):
        self.installed("off")
        with patch.object(w, "Mail") as mail, patch.object(w, "save") as save:
            for mode in ("active", "shadow"):
                self.local.read_json = Mock(return_value=dict(version=2, mode=mode, scope="instance", instance="test"))
                with self.assertRaisesRegex(w.Stop, "rerun-mode-off-to-refresh-mark"):
                    self.command("retire", confirm="BlueBell")
            mail.assert_not_called()
            save.assert_not_called()

    def test_retirement_clears_owner_before_mark_and_retries_only_the_mark(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                self.installed("off")
                if missing:
                    w.save(self.owner, dict(self.cfg, patrol_created=False))
                    self.path.unlink()
                def blocked_mark(*args):
                    stored = w.read(self.owner)
                    self.assertEqual(stored["phase"], "retired")
                    self.assertNotIn("secret", stored)
                    raise PermissionError()
                self.local.set_watcher_mark.side_effect = blocked_mark
                with patch.object(w, "Mail") as mail:
                    mail.return_value.owner.side_effect = [False, True]
                    mail.return_value.call.return_value = dict(status="retired", agent_name="BlueBell",
                                                               project_key=None)
                    self.command("retire", confirm="BlueBell")
                    self.assertEqual(w.emit.call_args.kwargs["result"], "retired")
                    self.assertIs(w.emit.call_args.kwargs["mark_updated"], False)
                    self.assertEqual(w.emit.call_args.kwargs["reason"], "watcher-mark-write-failed-retired")
                    self.local.set_watcher_mark.side_effect = None
                    with self.assertRaises(w.Stop):
                        self.command("retire", confirm="WrongOwner")
                    self.command("retire", confirm="BlueBell")
                    self.assertIs(w.emit.call_args.kwargs["mark_updated"], True)
                    self.assertEqual(self.local.set_watcher_mark.call_count, 2)
                    self.assertEqual(mail.call_count, 1)
                    self.assertEqual(mail.return_value.call.call_count, 1)
                    with self.assertRaises(w.Stop):
                        self.command("check")

    def test_abort_registration_never_retires_a_different_profile(self):
        self.installed()
        profile = dict(name="BlueBell", id=12, project_id=1, program=w.PROGRAM, task_description="new label")
        for change in (dict(id=88), dict(project_id=99), dict(program="other"), dict(task_description="other")):
            self.client.lookup.return_value = dict(profile, **change)
            with self.assertRaisesRegex(w.Stop, "registration-mismatch-manual-review"):
                w.undo_registration(self.client, self.cfg, "new label", self.owner)
        self.client.call.assert_not_called()

    def test_alert_throttles_when_missing_and_works_while_patrol_is_locked(self):
        root = self.path.parent/"absent"
        self.addCleanup(os.umask, os.umask(0o077))
        # Test the throttle directly. No CLI invocation and no real Mac notification.
        with patch.object(w.subprocess, "run") as run:
            def alert(stamp):
                with patch.object(w.time, "time", return_value=stamp):
                    w.notify(root, "demo")

            alert(100)
            self.assertEqual(run.call_count, 1)
            self.assertFalse((root/"patrol.json").exists())
            self.assertFalse((root/"owner.json").exists())
            self.assertEqual((root/"guard-last.json").stat().st_mode & 0o777, 0o600)
            with (root/"lock").open("a") as lock:
                w.fcntl.flock(lock, w.fcntl.LOCK_EX)
                alert(1899)
                self.assertEqual(run.call_count, 1)
                alert(1900)
                self.assertEqual(run.call_count, 2)
            with (root/"guard.lock").open("a") as lock:
                w.fcntl.flock(lock, w.fcntl.LOCK_EX)
                alert(3700)
                self.assertEqual(run.call_count, 2)
            alert(1000)  # the clock moved back more than the allowed slack
            self.assertEqual(run.call_count, 3)
            run.side_effect = OSError
            with self.assertRaises(OSError):
                alert(2900)
            self.assertEqual(w.read(root/"guard-last.json")["at"], 1000)

    def test_locked_patrol_allows_events_and_refuses_other_writes(self):
        root = self.path.parent
        self.installed()
        board = self.local
        board.watcher_dir = lambda _: root
        self.addCleanup(os.umask, os.umask(0o077))
        w.save(root/"patrol.json", dict(self.d, version=3, board="demo", mode="active"))
        with (root/"lock").open("a") as lock:
            w.fcntl.flock(lock, w.fcntl.LOCK_EX)
            w.main(board, ["events", "demo"])
            self.assertEqual(w.emit.call_args.kwargs["events"], [])
            with self.assertRaises(SystemExit) as exit:
                w.main(board, ["mode", "demo", "off"])
            self.assertEqual(exit.exception.code, 2)
            self.assertEqual(w.emit.call_args.kwargs["reason"], "watcher-busy-retry-later")

    def test_plist_only_tick_needs_the_registry_and_board(self):
        root = self.path.parent
        (root/"Library"/"Logs").mkdir(parents=True)
        board = NS(__file__="/app/board", launchd_unreadable=Mock(side_effect=[None, None, "/protected"]),
                   registry_path=Mock(return_value="/boards.json"), board_dir=Mock(return_value="/protected"))
        with patch.object(Path, "home", return_value=root), self.assertRaisesRegex(w.Stop, "launchd-unreadable-board"):
            w.plist(board, NS(job="tick", board="demo", notify=False, sticker=False), dict(interval=60), root)
        board.launchd_unreadable.assert_called_with("/boards.json", "/protected")
        board.launchd_unreadable.side_effect = [None, None, None, None]
        with patch.object(Path, "home", return_value=root), patch.object(w.sys, "stdout"):
            w.plist(board, NS(job="guard", board="demo", notify=False, sticker=False), dict(interval=60), root)
        self.assertEqual(board.board_dir.call_count, 1)
        self.assertEqual(board.registry_path.call_count, 1)

    def test_plist_requires_private_state_and_valid_owner(self):
        self.installed()
        for job in ("tick", "guard"):
            w.save(self.owner, dict(self.cfg, phase="retired"))
            with self.assertRaisesRegex(w.Stop, "not-enrolled"):
                self.command("plist", job=job)
            self.owner.unlink()
            with self.assertRaises(FileNotFoundError):
                self.command("plist", job=job)
        b = self.demo_board()
        b.load.return_value[1]["closed"] = True
        with self.assertRaisesRegex(w.Stop, "board-closed-or-rounds-stopped"):
            w.command(b, NS(action="plist", job="tick", board="demo"), self.path.parent, self.path)

    def test_tick_checks_absolute_agentstack_home_but_guard_does_not_need_it(self):
        root = self.path.parent
        (root/"Library"/"Logs").mkdir(parents=True)
        expected = os.path.abspath("relative/stack")
        board = NS(__file__="/app/board", registry_path=lambda: "/registry", board_dir=lambda _: "/workspace",
                   launchd_unreadable=lambda *paths: expected if expected in paths else None)
        with patch.dict(os.environ, AGENTSTACK_HOME="relative/stack"), patch.object(Path, "home", return_value=root):
            with self.assertRaisesRegex(w.Stop, "launchd-unreadable-agentstack-home"):
                w.plist(board, NS(job="tick", board="demo", notify=False, sticker=False), dict(interval=60), root)
            with patch.object(w.sys, "stdout") as output:
                w.plist(board, NS(job="guard", board="demo", notify=False, sticker=False), dict(interval=60), root)
                env = w.plistlib.loads(output.buffer.write.call_args.args[0])["EnvironmentVariables"]
                self.assertEqual(env["AGENTSTACK_HOME"], expected)

    def test_unwritable_launchd_parent_or_output_file_refuses_generation(self):
        home = self.path.parent
        logs = home/"Library"/"Logs"
        logs.mkdir(parents=True)
        b = NS(__file__="/app/board", launchd_unreadable=lambda *paths: None)
        args = NS(board="demo", job="guard", notify=False, sticker=False)
        err = logs/"local.orrery-board.watcher.demo.guard.err"
        err.touch()
        for blocked in (logs, err):
            with patch.object(Path, "home", return_value=home), patch.object(
                    w.os, "access", side_effect=lambda path, flags: path != blocked):
                with self.assertRaisesRegex(w.Stop, "launchd-unwritable-"):
                    w.plist(b, args, dict(interval=60), home)

    def demo_board(self):
        self.installed()
        root = self.path.parent
        board = dict(dir=str(root), name="demo", created_at="start", coordinator="Alpha", mail_instance_id="test")
        members = {"members": {who: dict(desired="active") for who in self.ready}}
        live = {who: dict(name=who, running=True, act_state="wait", mail_linked=True, mail_instance_id="test",
                          mail_agent_id=self.cfg["targets"][who], observation={"state": "observed"})
                for who in self.ready}
        health = dict(status="green", watcher_running=True, signal_sessions_known=True,
                      stuck_recipients=[], stalled_recipients=[], blocked_recipients=[])
        rows = [dict(agent=who, turn=False, flags=[], missed=None) for who in ("Alpha", "Beta")]
        return NS(AGENT=w.AGENT, load=Mock(return_value=(root/".orrery-board"/"demo", board, members, {})),
                  watcher_mark_ignored=Mock(return_value=True), handled_outside=Mock(return_value={}),
                  set_watcher_mark=Mock(), watcher_summary=Mock(return_value=dict(mode="active", scope="instance", instance="test")),
                  read_rounds=Mock(return_value={}), note_runs=Mock(), read_json=Mock(side_effect=lambda p, default: default),
                  live_states=Mock(return_value=live), dashboard=Mock(return_value=health),
                  ROSTER=dict(answered=True, scope="instance", project=None, instance="test"),
                  WATCHER_MARK="watcher.json", board_dir=Mock(return_value=root/".orrery-board"/"demo"),
                  quota_of=lambda row: (row or {}).get("provider"),
                  same_mail=lambda board, row: row.get("mail_instance_id") == board.get("mail_instance_id"),
                  without_mail=lambda row: row.get("resume_mode") == "conversation_only" or
                                           row.get("mail_status") == "unavailable",
                  retired_in_mail=lambda row: row.get("retired") or row.get("retired_but_alive"),
                  limit_reset=BOARD.limit_reset, limit_over=BOARD.limit_over, limit_soon=BOARD.limit_soon, limits_back=lambda live, members: live,
                  limit_until=lambda row, now=None: BOARD.limit_until(row, {"providers": []}, now),  # no limits read
                  LIMIT_NEAR=BOARD.LIMIT_NEAR, LIMIT_SETTLE=BOARD.LIMIT_SETTLE, ROUND_ACTIONS=BOARD.ROUND_ACTIONS,
                  shown_time=BOARD.shown_time, iso_time=BOARD.iso_time,
                  dashboard_instance=Mock(return_value=(True, "test")),
                  last_agreed=Mock(return_value=1.0), summaries_told=Mock(), read_history=Mock(return_value=[]),
                  taken_left=Mock(return_value={}), taken_filed=Mock(), epoch=BOARD.epoch,
                  plan_finished=Mock(return_value=False), standstill=Mock(return_value=None),
                  work_in_hand=Mock(return_value=("not_begun", [])), normal_plan=lambda plan: plan,
                  scan_rounds=Mock(return_value=([], rows, live, True, None)))

    def at_work(self, b, who="Beta", since=124):
        """``who`` is in a turn, and has been at work since ``since`` as far as the looks at the dashboard saw."""
        b.live_states.return_value[who]["act_state"] = "work"
        next(row for row in b.scan_rounds.return_value[1] if row["agent"] == who).update(turn=True, working_since=since)

    def test_scope_and_rounds_guards_precede_run_history(self):
        b = self.demo_board()
        members = b.load.return_value[2]["members"]
        members["Gamma"] = dict(desired="active")
        extra = dict(b.live_states.return_value["Beta"], name="Gamma")
        b.live_states.return_value["Gamma"] = extra
        for obj, change in [(b.ROSTER, dict(project="/other")), (b.ROSTER, dict(scope="project")),
                            (b.load.return_value[1], dict(mail_instance_id="other")),
                            (extra, dict(project_key=None)), (extra, dict(project_key="/other")),
                            (extra, dict(mail_instance_id="other")),
                            (b.live_states.return_value["Beta"], dict(project_key="/other")),
                            (b.live_states.return_value["Beta"], dict(mail_instance_id="other")),
                            (b.live_states.return_value["Beta"], dict(mail_agent_id=99)),
                            (b.live_states.return_value["Beta"], dict(running="true"))]:
            with patch.dict(obj, change), self.assertRaises(w.Stop):
                w.scan(b, "demo", self.cfg, active=True)
        b.read_rounds.side_effect = ValueError
        with self.assertRaisesRegex(w.Stop, "invalid-rounds"):
            w.scan(b, "demo", self.cfg, active=True)
        b.read_rounds.assert_called_with(b.load.return_value[0], strict=True)
        b.note_runs.assert_not_called()
        b.scan_rounds.assert_not_called()

    def test_preview_rejects_unbound_board_or_version_failure(self):
        b = self.demo_board()
        board = b.load.return_value[1]
        for value in (None, "", "   ", 1):
            with patch.dict(board, mail_instance_id=value), self.assertRaisesRegex(w.Stop, "board-mail-instance-not-recorded"):
                w.scan(b, "demo")
        for version in ((None, None), (True, None), (True, "different")):
            b.dashboard_instance.return_value = version
            with self.assertRaisesRegex(w.Stop, "dashboard-scope-unavailable"):
                w.scan(b, "demo")
        b.scan_rounds.assert_not_called()

    def test_target_id_required_and_observation_is_a_delivery_condition(self):
        b = self.demo_board()
        row = b.live_states.return_value["Beta"]
        for wrong in (None, 12, "11", True):
            with patch.dict(row, mail_agent_id=wrong), self.assertRaisesRegex(w.Stop, "dashboard-recipient-id-mismatch"):
                w.scan(b, "demo", self.cfg)
        del row["mail_agent_id"]
        with self.assertRaisesRegex(w.Stop, "dashboard-recipient-id-mismatch"):
            w.scan(b, "demo", self.cfg)
        row["mail_agent_id"] = 11
        for state in ("unknown", None):
            row["observation"] = dict(state=state)
            if state is None:
                del row["observation"]
            _, ready, compare, _ = w.scan(b, "demo", self.cfg)
            self.assertNotIn("Beta", ready)
            self.assertFalse(w.eligible(b, "Beta", self.cfg, compare))

    def test_departed_targets_are_not_queried_at_check_or_cutover(self):
        b = self.demo_board()
        b.load.return_value[2]["members"]["Beta"]["desired"] = "left"
        b.live_states.return_value["Beta"].update(retired=True, mail_agent_id=None)
        with patch.object(w, "connect") as connect:
            w.command(b, NS(board="demo", action="check"), self.path.parent, self.path)
            self.assertEqual(connect.call_args.args[1], ["Alpha"])
            b.watcher_summary.return_value["mode"] = "shadow"
            self.d.update(mode="shadow", last_ok=time.time(), shadow_ready=True)
            w.mode(b, NS(to="active", confirm="BlueBell", legacy_off=True), self.cfg, self.d, self.path)
            self.assertEqual(connect.call_args.args[1], ["Alpha"])

    def test_after_rebind_only_our_own_stop_and_retirement_marks_are_allowed(self):
        b = self.demo_board()
        b.load.return_value[1]["mail_instance_id"] = "new"
        b.read_json = Mock(return_value=dict(version=2, mode="active", scope="instance", instance="test"))
        for mode in ("active", "shadow"):
            with self.assertRaisesRegex(w.Stop, "board-rebound-to-different-mail"):
                w.mark_board(b, self.cfg, mode)
        b.set_watcher_mark.assert_not_called()
        for mode in ("off", "retired"):
            w.mark_board(b, self.cfg, mode)
            b.set_watcher_mark.assert_called_with(b.load.return_value[0], mode, "test")
            for damage in (dict(version=1), dict(instance=""), dict(mode="unknown"), dict(scope="project")):
                with patch.dict(b.read_json.return_value, damage), self.assertRaisesRegex(w.Stop, "watcher-mark"):
                    w.mark_board(b, self.cfg, mode)
        self.assertEqual(b.set_watcher_mark.call_count, 2)

    def test_rebind_without_own_mark_finishes_off_and_allows_retirement(self):
        for mode in (None, "shadow", "active", "off", "retired"):
            with self.subTest(mode=mode), patch.object(w, "Mail") as mail:
                self.installed()
                self.local.load.return_value[1]["mail_instance_id"] = "new"
                if mode:
                    self.local.read_json = Mock(return_value=dict(version=2, mode=mode, scope="instance", instance="new"))
                for retry in (False, True):
                    if retry:
                        switch = {"from": "active", "to": "off", "at": time.time()}
                        w.save(self.path, dict(w.read(self.path), switching=switch))
                    self.command("mode", to="off")
                    self.assertEqual(w.read(self.path)["mode"], "off")
                    self.assertNotIn("switching", w.read(self.path))
                    self.assertIs(w.emit.call_args.kwargs["mark_updated"], False)
                    self.assertEqual(w.emit.call_args.kwargs["reason"], "board-rebound-no-own-mark")
                mail.assert_not_called()
                mail.return_value.owner.side_effect = [False, True]
                mail.return_value.call.return_value = dict(status="retired", agent_name="BlueBell", project_key=None)
                for _ in range(2):
                    self.command("retire", confirm="BlueBell")
                    self.assertEqual(w.emit.call_args.kwargs["result"], "retired")
                    self.assertIs(w.emit.call_args.kwargs["mark_updated"], False)
                    self.assertEqual(w.emit.call_args.kwargs["reason"], "board-rebound-no-own-mark")
                mail.return_value.preflight.assert_called_once_with("test")
                self.local.set_watcher_mark.assert_not_called()
                self.assertNotIn("secret", w.read(self.owner))

    def test_invalid_mark_or_unconfirmed_rebind_cannot_clear_switching(self):
        foreign = dict(version=2, mode="active", scope="instance", instance="new")
        for current, previous in (("new", None), ("new", {}), ("test", foreign)):
            self.installed()
            self.local.load.return_value[1]["mail_instance_id"] = current
            self.local.read_json = Mock(return_value=previous)
            with self.assertRaisesRegex(w.Stop, "watcher-mark-mismatch"):
                self.command("mode", to="off")
            self.assertIn("switching", w.read(self.path))
            self.local.set_watcher_mark.assert_not_called()

    def test_rebind_does_not_bypass_pending_delivery_review(self):
        self.installed()
        ref, _ = self.persist_uncertain()
        self.local.load.return_value[1]["mail_instance_id"] = "new"
        with patch.object(w, "Mail") as mail:
            self.command("mode", to="off")
            self.assertIn(ref, w.read(self.path)["pending"])
            with self.assertRaisesRegex(w.Stop, "clear-pending"):
                self.command("retire", confirm="BlueBell")
            mail.assert_not_called()
        self.local.set_watcher_mark.assert_not_called()

    def test_legacy_records_are_never_used_for_instance_dispatch(self):
        self.installed()
        with patch.object(w, "Mail") as client:
            for change in (dict(version=2), dict(scope="project"), dict(project="/legacy"), dict(instance="other")):
                w.save(self.path, dict(self.d, **change))
                with self.assertRaises(w.Stop):
                    self.command("tick", apply=True)
            client.assert_not_called()

    def test_instance_change_after_posts_does_not_resolve_or_create_events(self):
        b = self.demo_board()
        self.go()
        w.save(self.path, self.d)
        before = w.read(self.path)
        def gather(*args, **kwargs):
            b.ROSTER["instance"] = "other"
            return b.scan_rounds.return_value
        b.scan_rounds.side_effect = gather
        with patch.object(w, "connect", return_value=self.client), self.assertRaisesRegex(w.Stop, "dashboard-instance"):
            w.patrol(b, self.cfg, self.d, self.path, True)
        saved = w.read(self.path)
        self.assertEqual(saved["events"], before["events"])
        self.assertEqual(saved["history"], before["history"])
        self.assertEqual(saved["failures"], 1)
        self.client.send.assert_not_called()

    def test_quiet_scan_rechecks_mail_before_resolving_or_recording_success(self):
        for mode in ("active", "shadow"):
            b = self.demo_board()
            b.watcher_summary.return_value["mode"] = mode
            self.d.update(mode=mode, last_ok=time.time()-30)
            self.go()
            w.save(self.path, self.d)
            before = w.read(self.path)
            def replace_mail(*args, **kwargs):
                self.client.check_instance.side_effect = w.Stop("different-mail-instance")
                return b.scan_rounds.return_value
            b.scan_rounds.side_effect = replace_mail
            with patch.object(w, "connect", return_value=self.client), self.assertRaisesRegex(w.Stop, "different-mail"):
                w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(w.read(self.path), dict(before, failures=1, error="different-mail-instance"))
            self.client.send.assert_not_called()
            self.client.check_instance.side_effect = None

    def test_cutover_rechecks_mail_before_writing_switching(self):
        b = self.demo_board()
        b.watcher_summary.return_value["mode"] = "shadow"
        self.d.update(mode="shadow", shadow_ready=True, last_ok=time.time())
        w.save(self.path, self.d)
        def health(*args):
            self.client.check_instance.side_effect = w.Stop("different-mail-instance")
            return b.dashboard.return_value
        b.dashboard.side_effect = health
        args = NS(to="active", confirm="BlueBell", legacy_off=True)
        with patch.object(w, "connect", return_value=self.client), self.assertRaisesRegex(w.Stop, "different-mail"):
            w.mode(b, args, self.cfg, self.d, self.path)
        self.client.check_instance.assert_called_once_with("test")
        self.assertEqual(w.read(self.path), self.d)
        b.set_watcher_mark.assert_not_called()

    def registration_reply(self, fields, **changes):
        reply = dict(name=fields["name"], id=19, project_id=1, program=w.PROGRAM,
                     task_description=fields["task_description"], inception_ts=w.datetime.now(w.timezone.utc).isoformat())
        return dict(reply, **changes)

    def test_board_derived_names_satisfy_both_agent_patterns(self):
        b = self.demo_board()
        for board, expected in (("storm-tracker", "StormTrackerWatcher"), ("a--b-3-", "AB3Watcher"),
                                ("42-tasks", "Board42TasksWatcher"), ("a"*41, "A"+"a"*40+"Watcher")):
            name = w.watcher_name(b, self.client, board, {}, set())
            self.assertEqual(name, expected)
            self.assertLessEqual(len(name), 64)
        for board in ("x"*58, "bad_name"):
            with self.assertRaisesRegex(w.Stop, "invalid-watcher-name"):
                w.watcher_name(b, self.client, board, {}, set())
        b.AGENT = w.re.compile("Other")
        with self.assertRaisesRegex(w.Stop, "invalid-watcher-name"):
            w.watcher_name(b, self.client, "demo", {}, set())

    def test_name_selection_skips_board_members_retired_and_pre_cutover_names(self):
        b, m, seen = self.demo_board(), w.Mail(1), set()
        m.rpc = Mock(side_effect=[
            dict(structuredContent=dict(name="demowatcher2", id=7, project_id=1)),
            dict(structuredContent=dict(name="DemoWatcher3", id=8, project_id=1, retired_at="yesterday")),
            dict(isError=True, structuredContent={"error": {"type": "AGENT_ORIGIN_MISMATCH"}}),
            dict(isError=True, structuredContent={"error": {"type": "NOT_FOUND"}})])
        self.assertEqual(w.watcher_name(b, m, "demo", {"DEMOWATCHER": {}}, seen), "DemoWatcher5")
        self.assertEqual(seen, {7, 8})
        for index, call in enumerate(m.rpc.call_args_list, 2):
            self.assertEqual(call.args, ("tools/call", dict(name="whois", arguments=dict(
                agent_name="DemoWatcher%d" % index, include_recent_commits=False))))

    def test_only_typed_whois_absence_permits_a_new_name(self):
        m = w.Mail(1)
        for response in (dict(isError=True, content=[{"text": "not found"}]),
                         dict(isError=True, structuredContent={"error": {"type": "PROJECT_NOT_FOUND"}}),
                         dict(isError=True, structuredContent={"error": {"type": "NOT_FOUND"}, "id": 10}),
                         dict(isError=1, structuredContent={"error": {"type": "NOT_FOUND"}}),
                         dict(structuredContent={"error": {"type": "NOT_FOUND"}}),
                         dict(structuredContent=dict(name="Other", id=5, project_id=1)),
                         dict(structuredContent=dict(name="DemoWatcher", id=True, project_id=1))):
            m.rpc = Mock(return_value=response)
            with self.assertRaises(w.Stop):
                m.name_available("DemoWatcher", set())
        m.rpc = Mock(side_effect=TimeoutError())
        with self.assertRaises(TimeoutError):
            m.name_available("DemoWatcher", set())

    def test_all_nine_names_taken_stops_before_registration(self):
        b = self.demo_board()
        args = NS(board="demo", port=1, direct=[], interval=300, escalate=60, apply=False)
        self.client.preflight.return_value = "test"
        self.client.lookup.return_value = dict(id=10, project_id=1)
        self.client.name_available.return_value = False
        with patch.object(w, "Mail", return_value=self.client), self.assertRaisesRegex(w.Stop, "watcher-names-exhausted"):
            w.registration(b, args, self.path.parent/"new-owner", self.path.parent/"new-patrol")
        self.assertEqual([call.args[0] for call in self.client.name_available.call_args_list],
                         ["DemoWatcher"] + ["DemoWatcher%d" % i for i in range(2, 10)])
        self.client.call.assert_not_called()
        b.set_watcher_mark.assert_not_called()

    def test_changed_or_late_name_collision_requires_a_new_probe(self):
        b, m = self.demo_board(), self.client
        args = NS(board="demo", port=1, direct=[], interval=300, escalate=60, apply=False)
        owner, patrol = self.path.parent/"new-owner", self.path.parent/"new-patrol"
        m.preflight.return_value = "test"
        m.lookup.return_value = dict(id=10, project_id=1)
        with patch.object(w, "Mail", return_value=m):
            w.registration(b, args, owner, patrol)
            self.assertEqual(w.emit.call_args.kwargs["name"], "DemoWatcher")
            args.confirm, args.apply = w.emit.call_args.kwargs["confirm"], True
            for answers in ([False, True], [True, False], [True, TimeoutError()]):
                m.name_available.reset_mock()
                m.name_available.side_effect = answers
                with self.assertRaises((w.Stop, TimeoutError)) as stopped:
                    w.registration(b, args, owner, patrol)
                if isinstance(stopped.exception, w.Stop):
                    self.assertEqual(str(stopped.exception), "check-probe-and-confirm")
                self.assertEqual(m.name_available.call_count, 2)
                self.assertEqual(m.name_available.call_args.args[0], "DemoWatcher2" if not answers[0] else "DemoWatcher")
                self.assertFalse(owner.exists() or patrol.exists())
                m.call.assert_not_called()
        b.set_watcher_mark.assert_not_called()

    def test_registration_requires_a_new_id_exact_label_and_fresh_creation(self):
        b, m = self.demo_board(), self.client
        args = NS(board="demo", port=1, direct=[], interval=300, escalate=60, apply=False)
        m.preflight.return_value = "test"
        m.lookup.return_value = dict(id=10, project_id=1)
        def available(name, known_ids):
            if name == "DemoWatcher":
                known_ids.add(15)
                return False
            return True
        m.name_available.side_effect = available
        with patch.object(w, "Mail", return_value=m), patch.object(w, "undo_registration") as undo:
            w.registration(b, args, self.path.parent/"new-owner", self.path.parent/"new-patrol")
            self.assertEqual(w.emit.call_args.kwargs["name"], "DemoWatcher2")
            args.confirm, args.apply = w.emit.call_args.kwargs["confirm"], True
            for i, change in enumerate((dict(id=10), dict(id=11), dict(id=15), dict(name="AnotherWatcher"),
                                        dict(task_description="other"), dict(program="other"), dict(retired_at="old"),
                                        dict(inception_ts=None), dict(inception_ts="2020-01-01T00:00:00+00:00"),
                                        dict(inception_ts="9999-01-01T00:00:00+00:00"), dict(inception_ts="broken"))):
                owner, patrol = self.path.parent/("owner%d" % i), self.path.parent/"new-patrol"
                m.call.side_effect = lambda tool, **fields: self.registration_reply(fields, **change)
                with self.subTest(change=change), self.assertRaisesRegex(w.Stop, "registration-uncertain-manual-review"):
                    w.registration(b, args, owner, patrol)
                self.assertEqual(m.call.call_args.kwargs["name"], "DemoWatcher2")
                self.assertEqual(w.read(owner)["phase"], "enrolling")
                self.assertFalse(patrol.exists())
                m.owner.assert_not_called()
                undo.assert_not_called()
                b.set_watcher_mark.assert_not_called()
            m.call.side_effect = lambda tool, **fields: self.registration_reply(fields, name="DEMOWATCHER2")
            w.registration(b, args, self.path.parent/"new-owner", patrol)
            self.assertEqual(w.emit.call_args.kwargs["name"], "DEMOWATCHER2")
            self.assertEqual(m.owner.call_args.args[0]["name"], "DEMOWATCHER2")

    def test_registration_instance_change_preserves_label_and_only_unconfirmed_candidate(self):
        b = self.demo_board()
        args = NS(board="demo", port=1, direct=["Beta"], interval=300, escalate=60, apply=False)
        with patch.object(w, "Mail", return_value=self.client):
            self.client.preflight.return_value = "test"
            def lookup(name):
                return dict(id=self.cfg["targets"][name], project_id=1)
            self.client.lookup.side_effect = lookup
            w.registration(b, args, self.path.parent/"unused", self.path.parent/"new")
            args.confirm, args.apply = w.emit.call_args.kwargs["confirm"], True
        for stage in ("last-lookup", "reply", "owner", "refused-owner"):
            m = Mock()
            m.preflight.return_value = "test"
            m.name_available.return_value = True
            owner, patrol = self.path.parent/stage, self.path.parent/"new"
            def replace():
                m.check_instance.side_effect = w.Stop("different-mail-instance")
            def whois(name):
                if stage == "last-lookup" and m.lookup.call_count == 4:
                    replace()
                return lookup(name)
            def register(tool, **fields):
                self.assertEqual(tool, "register_agent")
                if stage == "reply":
                    replace()
                return self.registration_reply(fields)
            def authenticate(*args):
                replace()
                if stage == "refused-owner":
                    raise w.Stop("mail-refused-register_agent")
            m.lookup.side_effect, m.call.side_effect, m.owner.side_effect = whois, register, authenticate
            with self.subTest(stage=stage), patch.object(w, "Mail", return_value=m), \
                    patch.object(w, "undo_registration") as undo, self.assertRaisesRegex(
                        w.Stop, "registration-uncertain-manual-review") as stopped:
                w.registration(b, args, owner, patrol)
            undo.assert_not_called()
            state = w.read(owner)
            self.assertEqual(state["phase"], "enrolling")
            self.assertIn(state["registration_label"], str(stopped.exception))
            self.assertNotIn("name", state)
            self.assertFalse(patrol.exists())
            self.assertEqual(m.call.call_count, int(stage != "last-lookup"))
            self.assertEqual(m.owner.call_count, int(stage in ("owner", "refused-owner")))
            if stage == "last-lookup":
                self.assertNotIn("candidate", state)
            else:
                self.assertEqual(state["candidate"], dict(name="DemoWatcher", id=19))
        b.set_watcher_mark.assert_not_called()

    def test_recheck_instance_before_creating_owner(self):
        b = self.demo_board()
        args = NS(board="demo", port=1, direct=[], interval=300, escalate=60, apply=False)
        with patch.object(w, "Mail") as mail:
            mail.return_value.preflight.return_value = "test"
            mail.return_value.name_available.return_value = True
            mail.return_value.lookup.return_value = dict(id=10, project_id=1)
            new_owner, new_patrol = self.path.parent/"new-owner", self.path.parent/"new-patrol"
            for mode, instance in (("active", "test"), ("shadow", "test"), ("off", "other"), ("retired", "other")):
                mark = dict(version=2, mode=mode, scope="instance", instance=instance)
                with patch.object(b, "read_json", return_value=mark), self.assertRaisesRegex(w.Stop, "already-marked"):
                    w.registration(b, args, new_owner, new_patrol)
            mail.assert_not_called()
            b.watcher_summary.return_value = None
            with patch.dict(b.live_states.return_value["Alpha"], mail_agent_id=99), self.assertRaisesRegex(
                    w.Stop, "dashboard-recipient-id-mismatch"):
                w.registration(b, args, new_owner, new_patrol)
            w.registration(b, args, new_owner, new_patrol)
            self.assertEqual(w.emit.call_args.kwargs["server_instance_id"], "test")
            args.confirm, args.apply = w.emit.call_args.kwargs["confirm"], True
            # A foreign inactive mark may appear while the recipient roster is checked.
            foreign = dict(version=2, mode="retired", scope="instance", instance="other")
            mail.return_value.lookup.reset_mock()
            def read_mark(path, default):
                return foreign if mail.return_value.lookup.called else default
            with patch.object(b, "read_json", side_effect=read_mark), self.assertRaisesRegex(w.Stop, "already-marked"):
                w.registration(b, args, new_owner, new_patrol)
            mail.return_value.lookup.assert_called_once_with("Alpha")
            self.assertFalse(new_owner.exists())
            mail.return_value.call.assert_not_called()
            first = b.live_states.return_value
            b.live_states.side_effect = [first, {"Alpha": dict(first["Alpha"], mail_instance_id="other")}]
            with self.assertRaisesRegex(w.Stop, "dashboard-recipient-mismatch"):
                w.registration(b, args, new_owner, new_patrol)
            self.assertFalse(new_owner.exists())
            mail.return_value.call.assert_not_called()

    def test_enrollment_refuses_a_tracked_or_unignored_mark_before_mail(self):
        b = self.demo_board()
        b.watcher_summary.return_value = None
        b.watcher_mark_ignored.return_value = False
        with patch.object(w, "Mail") as mail, self.assertRaisesRegex(w.Stop, "gitignore"):
            w.registration(b, NS(board="demo"), self.path.parent/"candidate", self.path.parent/"new")
        mail.assert_not_called()
        b.live_states.assert_not_called()

    def test_incomplete_enrollment_exposes_only_public_reconciliation_details(self):
        b = self.demo_board()
        b.watcher_summary.return_value = None
        args = NS(board="demo", port=1, direct=[], interval=300, escalate=60, apply=False)
        with patch.object(w, "Mail", return_value=self.client):
            self.client.preflight.return_value = "test"
            self.client.lookup.return_value = dict(id=10, project_id=1)
            w.registration(b, args, self.path.parent/"candidate", self.path.parent/"new")
            args.confirm, args.apply = w.emit.call_args.kwargs["confirm"], True
            for failure in ("create", "profile", "owner"):
                root = self.path.parent/failure
                root.mkdir()
                owner = root/"owner.json"
                def register(tool, **fields):
                    self.assertEqual(tool, "register_agent")
                    self.assertEqual(w.read(owner)["registration_label"], fields["task_description"])
                    if failure == "create":
                        raise TimeoutError("private")
                    return self.registration_reply(fields, program="different" if failure == "profile" else w.PROGRAM)
                self.client.call.side_effect = register
                self.client.owner.side_effect = TimeoutError("private")
                with self.assertRaisesRegex(w.Stop, "manual-review") as stopped:
                    w.registration(b, args, owner, root/"patrol.json")
                state = w.read(owner)
                self.assertIn(state["registration_label"], str(stopped.exception))
                self.assertFalse(state["secret"] in str(stopped.exception))
                self.assertNotIn("private", str(stopped.exception))
                self.assertNotIn("name", state)
                self.assertEqual(state["phase"], "enrolling")
                if failure != "create":
                    self.assertEqual(state["candidate"], dict(id=19, name="DemoWatcher"))
                    self.assertIn("candidate_id=19", str(stopped.exception))
                with self.assertRaises(w.Stop) as again:
                    w.command(b, NS(board="demo", action="check"), root, root/"patrol.json")
                self.assertEqual(str(again.exception), str(stopped.exception))
        self.assertEqual(self.client.call.call_count, 3)
        self.assertEqual(self.client.owner.call_count, 1)
    def test_delivery_requires_positive_wait_and_health(self):
        b = self.demo_board()
        who = b.live_states.return_value["Alpha"]
        _, ready, compare, _ = w.scan(b, "demo", self.cfg)
        self.assertIn("Alpha", ready)
        self.assertIs(b.scan_rounds.call_args.kwargs["live"], b.live_states.return_value)
        self.assertIs(b.scan_rounds.call_args.kwargs["record"], False)
        self.assertTrue(w.eligible(b, "Alpha", self.cfg, compare))
        for change in [dict(act_state=v) for v in ("work", "ask", "question", "stalled", None, "idle")] + [
                dict(retired=True), dict(retired_but_alive=True), dict(mail_linked=False), dict(running=None),
                dict(running=False), dict(provider_stall={"kind": "limit"}),
                dict(mail_status="unavailable"), dict(resume_mode="conversation_only")]:
            with patch.dict(who, change):
                self.assertFalse(w.eligible(b, "Alpha", self.cfg, compare))
                self.assertNotIn("Alpha", w.scan(b, "demo", self.cfg)[1])
        # Stopped at a usage limit, it can be told nothing until that limit is over; then a notice begins its next turn.
        limit = dict(act_state="stalled", stall_reason_code="usage_limit", stall_at=time.time() - 9000)
        for ago, told in ((600, True), (-600, False)):
            limits = set()
            with patch.dict(who, dict(limit, stall_reset=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(time.time() - ago)))):
                self.assertEqual(w.eligible(b, "Alpha", self.cfg, compare), told)
                self.assertEqual("Alpha" in w.scan(b, "demo", self.cfg, limits=limits)[1], told)
            self.assertEqual(limits, {"Alpha"})
        usual = b.scan_rounds
        room = dict(limit, stall_reset="2099-12-27 14:00 JST", limit_back=True)  # reset by hand: the Board saw room again
        with patch.dict(who, room):
            self.assertTrue(w.eligible(b, "Alpha", self.cfg, compare))
        lies = dict(agent="", code="standstill", kind="look", key="standstill", action="give out what comes next", at=5.)
        for reset, near in ((time.time() + 9 * 3600, False), (time.time() - 3600, False), (time.time() + 600, True)):  # a week's; over an hour ago; soon
            limits = set()
            with patch.dict(who, dict(limit, stall_reset=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(reset)))), \
                    patch.object(b, "standstill", Mock(return_value=dict(still=True, held=True, moved=5.))), \
                    patch.object(b, "scan_rounds", Mock(side_effect=lambda *a, **k: ([lies], *usual(*a, **k)[1:]))):
                found = w.scan(b, "demo", self.cfg, limits=limits)[0]
                self.assertEqual(limits, {"Alpha"} if near else set())
                self.assertEqual([e["code"] for e in found.values()], [] if near else ["standstill"])  # only a short limit accounts for a team at rest
                with patch.dict(b.load.return_value[2]["members"]["Alpha"], desired="paused"):  # nor does one that was put to rest
                    limits.clear()
                    self.assertEqual([e["code"] for e in w.scan(b, "demo", self.cfg, limits=limits)[0].values()], ["standstill"])
                    self.assertEqual(limits, set())
        for key in w.HELD:
            with patch.dict(b.dashboard.return_value, {key: ["Alpha"]}):
                self.assertFalse(w.eligible(b, "Alpha", self.cfg, compare))
            for bad in (None, "Alpha", [True]):
                with patch.dict(b.dashboard.return_value, {key: bad}), self.assertRaises(w.Stop):
                    w.eligible(b, "Alpha", self.cfg, compare)
        b.live_states.return_value = None
        with self.assertRaisesRegex(w.Stop, "incomplete-dashboard-roster"):
            w.eligible(b, "Alpha", self.cfg, compare)

    def test_active_rechecks_coordinator_after_authentication(self):
        b = self.demo_board()
        b.watcher_summary.return_value["mode"] = "shadow"
        self.d.update(mode="shadow", last_ok=time.time(), shadow_ready=True)
        args = NS(to="active", confirm="BlueBell", legacy_off=True)
        member = b.load.return_value[2]["members"]["Alpha"]
        with patch.object(w, "connect") as connect:
            for change in (dict(wake="bcc-only"), dict(desired="paused")):
                with patch.dict(member, change), self.assertRaisesRegex(w.Stop, "coordinator-unavailable"):
                    w.mode(b, args, self.cfg, self.d, self.path)
            connect.side_effect = lambda *_: b.live_states.return_value["Alpha"].update(act_state="ask")
            with self.assertRaisesRegex(w.Stop, "coordinator-unavailable"):
                w.mode(b, args, self.cfg, self.d, self.path)
            self.assertEqual(self.d["mode"], "shadow")

    def test_a_coordinator_in_a_turn_is_enough_for_the_switch_to_active(self):
        """Whether a notice can reach the coordinator, not whether it rests (the owner, 12-24): its test notice waits for its
        rest anyway. One whose state cannot be told still keeps the watcher in shadow."""
        b, _ = self.shadow()
        self.at_work(b, who="Alpha")
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
        self.assertIs(self.d["shadow_ready"], True)
        with patch.object(w, "connect"):
            w.mode(b, NS(to="active", confirm="BlueBell", legacy_off=True), self.cfg, self.d, self.path)
        self.assertEqual(w.read(self.path)["mode"], "active")
        b, _ = self.shadow()
        self.d.update(mode="shadow", shadow_ready=False)
        b.live_states.return_value["Alpha"]["act_state"] = None
        next(row for row in b.scan_rounds.return_value[1] if row["agent"] == "Alpha").update(turn=True)
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
        self.assertIs(self.d["shadow_ready"], False)

    def test_a_bcc_only_member_cannot_be_a_direct_recipient(self):
        """Nothing wakes a member the roster keeps bcc-only, so its test notice could never go out (one board, 12-24)."""
        b, m = self.demo_board(), self.client
        b.load.return_value[2]["members"]["Beta"]["wake"] = "bcc-only"
        args = NS(board="demo", port=1, direct=["Beta"], interval=300, escalate=60, apply=False)
        with patch.object(w, "Mail", return_value=m), self.assertRaisesRegex(w.Stop, "recipient-bcc-only"):
            w.registration(b, args, self.path.parent/"new-owner", self.path.parent/"new-patrol")
        m.preflight.assert_not_called()

    def test_a_test_notice_for_a_recipient_kept_from_waking_is_held_and_gets_no_sticker(self):
        """Set bcc-only after it was added: why its test notice waits is known, so the guard has nothing to show the owner."""
        b = self.demo_board()
        b.load.return_value[2]["members"]["Beta"]["wake"] = "bcc-only"
        self.d.update(untested=["Beta"], changed=900)
        with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time", return_value=5000):
            w.patrol(b, self.cfg, self.d, self.path, True)
        event = next(e for e in self.d["events"].values() if e["code"] == "test_notice" and e["agent"] == "Beta")
        self.assertEqual((event["state"], event.get("held")), ("detected", 5000))
        summary = dict(attention=False, switching=False, mode="active", clock=False, overdue=False, failures=0, unread=0)
        with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time", return_value=5000 + w.TEST_UNSENT):
            w.patrol(b, self.cfg, self.d, self.path, True)  # a look 30 minutes on that still sees it kept from waking
        event = next(e for e in self.d["events"].values() if e["code"] == "test_notice" and e["agent"] == "Beta")
        self.assertEqual((event["state"], event.get("held"), self.d["last_ok"]), ("detected", 5000 + w.TEST_UNSENT, 5000 + w.TEST_UNSENT))
        self.assertEqual(w.troubles(summary, self.d), {})

    def test_the_coordinators_own_test_notice_still_reaches_the_sticker_when_it_is_kept_from_waking(self):
        """Its own matters have nowhere else to go, so it is not held for being bcc-only (review 13)."""
        b = self.demo_board()
        b.load.return_value[2]["members"]["Alpha"]["wake"] = "bcc-only"
        self.d.update(untested=["Alpha"], changed=900)
        summary = dict(attention=False, switching=False, mode="active", clock=False, overdue=False, failures=0, unread=0)
        for at in (5000, 5000 + w.TEST_UNSENT):
            with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time", return_value=at):
                w.patrol(b, self.cfg, self.d, self.path, True)
        event = next(e for e in self.d["events"].values() if e["code"] == "test_notice" and e["agent"] == "Alpha")
        self.assertEqual((event["state"], event.get("held")), ("detected", None))
        self.assertEqual(list(w.troubles(summary, self.d)), ["unsent:" + event["id"]])

    def test_mode_alone_shows_it_and_a_member_of_the_board_cannot_switch_it(self):
        """12-24: h264's coordinator took `watcher mode <board>` for a look, was told a mode was missing and gave one. Alone it
        shows the mode, and nothing changes; one whose $AGENT_NAME is on the roster (the coordinator too) is refused
        whatever the mode; the owner (no name) and an operator who is no member switch as before."""
        b = self.demo_board()
        w.save(self.path.with_name("patrol.json"), self.d)  # where run reads it (the other tests name it test.json)
        self.path = self.path.with_name("patrol.json")
        b.watcher_dir = lambda _: self.path.parent
        self.local, before = b, w.read(self.path)
        with patch.object(w, "run") as run:
            w.main(b, ["mode", "demo"])
        self.assertIsNone(run.call_args.args[1].to)
        look = lambda **more: NS(**dict(dict(board="demo", action="mode", to=None, confirm=None, legacy_off=False), **more))
        w.run(b, look())  # through run's own branch: a look, nothing written
        said = w.emit.call_args.kwargs
        self.assertEqual((said["result"], said["mode"], said["switching"]), ("mode", before["mode"], False))
        self.assertIn("the owner switches it", said["note"])
        self.assertIn("watcher health demo", said["note"])
        self.assertEqual(w.read(self.path), before)
        for more in (dict(confirm="BlueBell"), dict(legacy_off=True)):  # a switch whose mode was left out: no look
            with self.assertRaises(SystemExit):
                w.run(b, look(**more))
            self.assertEqual(w.emit.call_args.kwargs["reason"], "say-which-mode")
        # `mode off` with the board left out: no patrol under "off", and no board of that name
        b.watcher_dir = lambda _: self.path.parent / "none"
        b.board_dir = Mock(side_effect=SystemExit("no board named off (run: orrery-board list)"))
        with self.assertRaisesRegex(SystemExit, "no board named off"):
            w.run(b, look(board="off"))
        b.board_dir = Mock()  # a board with no watcher: absent
        w.run(b, look())
        self.assertEqual(w.emit.call_args.kwargs["mode"], "absent")
        b.watcher_dir = lambda _: self.path.parent
        for who in ("Alpha", "Beta"):  # refused before the lock, whatever the mode
            for to in ("off", "shadow", "active"):
                with patch.dict(os.environ, AGENT_NAME=who), patch("sys.stderr") as err, self.assertRaises(SystemExit):
                    w.run(b, look(to=to, confirm="BlueBell", legacy_off=True))
                self.assertEqual(w.emit.call_args.kwargs["reason"], "members-do-not-switch-the-watcher")
                told = "".join(c.args[0] for c in err.write.call_args_list)
                self.assertIn("a member of board demo", told)
                self.assertNotIn("env -u", told)  # no way around it for one that types what it reads
        self.assertEqual(w.read(self.path), before)
        self.assertFalse((self.path.parent/"lock").exists())  # refused before the lock was taken
        for who in ("SomeOperator", ""):  # an operator who is no member, and the owner (no name), go on
            with patch.dict(os.environ, AGENT_NAME=who):
                w.members_do_not_switch(b, "demo")
        self.command("mode", to="off")
        self.assertEqual(w.read(self.path)["mode"], "off")

    def test_only_the_newly_busy_target_waits(self):
        b = self.demo_board()
        items = b.scan_rounds.return_value[0]
        items.extend([dict(agent="Beta", code="run_exited", kind="wake", action="result", key="Beta:run_exited"),
                      dict(agent="Beta", code="blocked", kind="look", action="look", key="Beta:blocked")])
        live = b.live_states.return_value
        busy = dict(live, Alpha=dict(live["Alpha"], act_state="work"))
        b.live_states.side_effect = [live, live, busy, live]
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(self.client.send.call_count, 1)
            self.assertEqual(self.client.send.call_args.args[1]["target"], "Beta")
            self.assertEqual(self.d["failures"], 0)
            self.assertFalse(self.d["pending"])
            b.live_states.side_effect = None
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(self.client.send.call_count, 2)
            self.assertEqual(self.client.send.call_args.args[1]["target"], "Alpha")

    def test_manual_ack_invalidates_the_scan_and_dispatch(self):
        b = self.demo_board()
        for index, filename in enumerate(("acks.json", "outside.json")):
            b.read_json.side_effect = lambda p, default: default
            _, _, compare, _ = w.scan(b, "demo", self.cfg)
            b.read_json.side_effect = lambda p, _: {"record": 1} if p.name == filename else {}
            with self.assertRaisesRegex(w.Stop, "board-changed-before-send"):
                w.eligible(b, "Alpha", self.cfg, compare)
            responses = [{}, {}, {}, {}]
            responses[2 + index] = {"record": 1}
            b.read_json.side_effect = responses
            with self.assertRaisesRegex(w.Stop, "board-changed-during-scan"):
                w.scan(b, "demo", self.cfg)

    def test_watcher_tracks_only_named_requests_in_broadcasts_until_ack(self):
        b = self.demo_board()
        members = b.load.return_value[2]
        items, rows, _, _, _ = b.scan_rounds.return_value
        posts = [dict(id=n, ts_unix=6000+n, sender="Alpha", subject="[demo] @all " + text,
                      recipients={"Beta": {"kind": "to"}})
                 for n, text in ((44, "@Beta second"), (43, "notice"), (42, "@Beta first"), (41, "notice"))]

        def scan(*acked):
            waiting = BOARD.unanswered_map(members, posts, now_ts=10000, acked={("Beta", str(n)) for n in acked})
            rows[1]["missed"] = waiting.get("Beta")
            rows[1]["flags"] = [dict(waiting["Beta"], code="unanswered")] if waiting else []
            with patch.object(BOARD, "board_dir", return_value=b.load.return_value[0]):
                items[:] = BOARD.round_items("demo", "Alpha", members, rows, [], set())
            found, _, _, retained = w.scan(b, "demo", self.cfg)
            return [e["ids"] for e in found.values() if e["code"] == "unanswered"], retained

        ids, retained = scan()
        self.assertEqual(ids, [[42, 44]])
        self.assertEqual({k for k in retained if ":unanswered:" in k},
                         {"Beta:unanswered:post:42", "Beta:unanswered:post:44"})
        self.assertEqual(scan(42)[0], [[44]])
        self.assertEqual(scan(42, 44)[0], [])

    def test_work_does_not_resolve_or_repeat_the_same_unanswered_post(self):
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        item = dict(agent="Beta", key="Beta:unanswered:42", code="unanswered", kind="read", action="look")
        rows[1]["missed"] = dict(id=42)
        items.append(item)

        def observe(now):
            found, ready, _, missed = w.scan(b, "demo", self.cfg)
            return w.advance(self.d, found, ready, self.cfg, now, missed)

        keys = observe(100)["Alpha"]
        with patch.object(w.time, "time", return_value=100):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", keys)
        incident = self.d["events"][keys[0]]["id"]
        live["Beta"]["act_state"], rows[1]["turn"] = "work", True
        items.clear()
        self.assertFalse(observe(120))
        self.assertEqual(self.d["events"][keys[0]]["state"], "sent")
        live["Beta"]["act_state"], rows[1]["turn"] = "wait", False
        items.append(item)
        self.assertFalse(observe(130))
        self.assertEqual(self.d["events"][keys[0]]["id"], incident)
        rows[1]["missed"] = dict(id=43)
        items.clear()
        self.assertFalse(observe(140))
        self.assertFalse(self.d["events"])
        self.assertEqual(self.d["history"][-1]["state"], "resolved")


    def test_a_matter_of_posts_left_unanswered_goes_on_while_one_it_told_of_is_left(self):
        """Review 15: one matter for each member (vvc, 12-25), while any post it told of is left; one with none left is over."""
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        item = dict(agent="Beta", key="Beta:unanswered:42", code="unanswered", kind="read", action="look", ids=[42])
        rows[1]["missed"] = dict(id=42)
        items.append(item)

        def observe(now):
            found, ready, _, missed = w.scan(b, "demo", self.cfg)
            return w.advance(self.d, found, ready, self.cfg, now, missed)

        keys = observe(100)["Alpha"]
        with patch.object(w.time, "time", return_value=100):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", keys)
        incident = self.d["events"][keys[0]]["id"]
        live["Beta"]["act_state"], rows[1]["turn"] = "work", True
        items.clear()
        self.assertFalse(observe(120))
        self.assertEqual(self.d["events"][keys[0]]["state"], "sent")
        live["Beta"]["act_state"], rows[1]["turn"] = "wait", False
        items.append(item)
        self.assertFalse(observe(130))
        self.assertEqual(self.d["events"][keys[0]]["id"], incident)
        # One matter for each member (vvc, 12-25), while any of the posts it told of is left.
        rows[1]["missed"] = dict(id=42)
        items[:] = [dict(item, ids=[42, 43])]
        self.assertFalse(observe(135))
        self.assertEqual(self.d["events"][keys[0]]["id"], incident)
        # #42 and #43 were taken off, #44 is left: nobody has been told of that, so it is another matter.
        rows[1]["missed"] = dict(id=44)
        items[:] = [dict(item, key="Beta:unanswered:44", ids=[44])]
        self.assertEqual(observe(140), {"Alpha": keys})
        self.assertNotEqual(self.d["events"][keys[0]]["id"], incident)
        rows[1]["missed"] = None  # nothing left unanswered
        items.clear()
        self.assertFalse(observe(150))
        self.assertFalse(self.d["events"])
        self.assertEqual(self.d["history"][-1]["state"], "resolved")

    def test_review_instructions_take_precedence_even_during_a_turn(self):
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        live["Beta"]["act_state"], rows[1]["turn"] = "work", True
        for code, suffix, extra in (("log_quiet", "reported", dict(posted=7)), ("log_quiet", "ordinary", {}), ("run_exited", "over", dict(posted=7))):
            rows[1]["flags"].append(dict(code=code, run=suffix, tail="private", **extra))
            items.append(dict(agent="Beta", key="Beta:%s:%s" % (code, suffix), code=code, kind="look",
                              arrow="private", flag="private", command="private", action="read first"))
        rows[1]["flags"].append(dict(code="eta_passed", task="T", tail="private"))
        items.append(dict(agent="Beta", key="Beta:eta_passed:T", code="eta_passed", kind="look", action="review"))
        found, ready, _, _ = w.scan(b, "demo", self.cfg)
        self.assertNotIn("Beta", ready)
        self.assertEqual({event["key"]: event["route"] for event in found.values()},
                         {"Beta:log_quiet:reported": "coordinator", "Beta:log_quiet:ordinary": "direct",
                          "Beta:run_exited:over": "direct", "Beta:eta_passed:T": "coordinator"})  # its writer knows what #7 told
        self.assertNotIn("private", str(found))
        self.assertIn("read first", str(found))

    def test_same_incident_never_returns_to_direct_after_coordinator_review(self):
        self.obs["x"]["route"] = "coordinator"
        self.ready.remove("Alpha")
        self.assertFalse(self.go())
        self.obs["x"]["route"] = "direct"
        self.ready.add("Alpha")
        self.assertEqual(self.go(110), {"Alpha": ["x"]})
        self.assertEqual(self.d["events"]["x"]["route"], "coordinator")
        w.advance(self.d, {}, self.ready, self.cfg, 120)
        self.assertEqual(self.go(130), {"Beta": ["x"]})

    def test_unreadable_log_preserves_only_its_run_and_sends_eta_to_coordinator(self):
        b = self.demo_board()
        items, rows, _, _, _ = b.scan_rounds.return_value
        for run in ("fit", "other"):
            items.append(dict(agent="Beta", key="Beta:run_exited:"+run, code="run_exited", kind="wake", action="check"))
        first, ready, _, _ = w.scan(b, "demo", self.cfg)
        w.advance(self.d, first, ready, self.cfg, 100)
        original = {e["key"]: e["id"] for e in self.d["events"].values()}
        w.handle_event(NS(action="dismiss", id=original["Beta:run_exited:fit"], confirm="demo", board="demo"),
                       self.d, self.path)
        rows[1]["flags"] = [dict(code="log_unreadable", run="fit")]
        items[:] = [dict(agent="Beta", code="log_unreadable", kind="owner", key="Beta:log_unreadable:fit", action="fix"),
                    dict(agent="Beta", code="eta_passed", kind="wake", key="Beta:eta_passed:T", action="review")]
        items.append(dict(agent="Beta", code="blocked", kind="look", key="Beta:blocked", action="see"))  # it goes along with this
        found, ready, _, held = w.scan(b, "demo", self.cfg, previous=self.d["events"].values())
        groups = w.advance(self.d, found, ready, self.cfg, 110, held)
        self.assertEqual(set(groups), {"Alpha"})
        self.assertEqual([self.d["events"][key]["code"] for key in groups["Alpha"]], ["blocked", "eta_passed"])
        kept = {e["key"]: e for e in self.d["events"].values()}
        self.assertEqual(kept["Beta:run_exited:fit"]["state"], "dismissed")
        self.assertEqual(kept["Beta:log_unreadable:fit"]["state"], "owner")
        self.assertNotIn("Beta:run_exited:other", kept)
        self.assertEqual(kept["Beta:run_exited:fit"]["id"], original["Beta:run_exited:fit"])
        prior = [dict(agent="Beta", code=code, key="Beta:"+code)
                 for code in ("log_quiet", "run_ended", "eta_passed")]
        self.assertEqual(w.unobserved(prior, [], {}, [], unreadable={("Beta", "")}),
                         {e["key"] for e in prior})

    def test_old_outside_message_waits_for_an_explicit_ack_or_adoption(self):
        b = self.demo_board()
        items = b.scan_rounds.return_value[0]
        items.append(dict(agent="", code="outside", kind="look", action="look", key="outside:group", ids=[10, 20]))
        items.append(dict(agent="Beta", code="blocked", kind="look", key="Beta:blocked", action="see"))  # they go along with it
        with patch.object(w, "connect", return_value=self.client), patch.object(w, "SETTLE", 0):
            w.patrol(b, self.cfg, self.d, self.path, True)
            original = {key: e for key, e in w.read(self.path)["events"].items() if e["code"] == "outside"}
            self.assertEqual([e["state"] for e in original.values()], ["sent", "sent"])
            items.clear()  # both fell outside the dashboard window
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(self.d["events"], original)
            b.handled_outside.return_value = {"10": {"how": "seen"}}
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual([event["key"] for event in self.d["events"].values()], ["outside:20"])
            b.handled_outside.return_value["20"] = {"how": "adopted"}
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertFalse(self.d["events"])
            self.assertEqual(self.client.send.call_count, 1)

    def test_observed_outside_action_comes_from_current_scan(self):
        b = self.demo_board()
        items = b.scan_rounds.return_value[0]
        items.append(dict(agent="", code="outside", kind="look", action="new", key="outside:42", ids=[42]))
        old = dict(agent="", code="outside", key="outside:42", route="coordinator", stamp=None)
        for previous in (old, dict(old, action="old")):
            found, _, _, _ = w.scan(b, "demo", self.cfg, previous=[previous])
            self.assertEqual([e["action"] for e in found.values()], ["new"])

    def test_mixed_quota_item_sends_only_the_current_bucket(self):
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        b.read_rounds.return_value = dict(quota=True)
        quota = dict(provider="codex", partial=True, unknown=["weekly"],
                     buckets=[dict(id="5h"), dict(id="weekly")])
        b.scan_rounds.return_value = (items, rows, live, True, [quota])
        items.append(dict(agent="", code="quota_low", kind="look", action="review",
                          key="quota:codex:5h,weekly", provider="codex", buckets=["5h", "weekly"]))
        previous = [dict(agent="", code="quota_low", key="quota:codex:weekly")]
        found, ready, _, held = w.scan(b, "demo", self.cfg, previous=previous)
        self.assertEqual([event["key"] for event in found.values()], ["quota:codex:5h"])
        self.assertEqual(held, {"quota:codex:weekly"})
        self.assertEqual(len(w.advance(self.d, found, ready, self.cfg, 100, held)["Alpha"]), 1)

    def test_unknown_previous_or_partial_quota_does_not_create_or_close_events(self):
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        b.read_rounds.return_value = dict(quota=True)
        q = dict(provider="codex", partial=True, unknown=["5h"], status="ok",
                 buckets=[dict(id="5h", remaining_percent=2, value_status="previous")])
        b.scan_rounds.return_value = (items, rows, live, True, [q])
        items.append(dict(agent="", code="quota_low", kind="look", action="review",
                          key="quota:codex:5h", provider="codex", buckets=["5h"]))
        previous = [dict(agent="", code="quota_low", key="quota:codex:"+bucket) for bucket in ("5h", "weekly")]
        found, _, _, held = w.scan(b, "demo", self.cfg, previous=previous)
        self.assertFalse(found)
        self.assertEqual(held, {"quota:codex:5h", "quota:codex:weekly"})
        q.update(partial=False, status="stale", buckets=[dict(id="5h", remaining_percent=74)])
        self.assertIn("quota:codex:5h", w.scan(b, "demo", self.cfg, previous=previous)[3])

    def test_history_failure_is_detected_even_with_an_unreadable_log(self):
        b = self.demo_board()
        items, rows, _, _, _ = b.scan_rounds.return_value
        rows[1]["flags"] = [dict(code="log_unreadable", run="fit")]
        items.append(dict(agent="Beta", code="run_failed", key="Beta:run_failed:fit",
                          at=150, kind="wake", action="review"))
        found = w.scan(b, "demo", self.cfg)[0]
        self.assertEqual([(e["code"], e["route"]) for e in found.values()], [("run_failed", "direct")])

    def test_unreadable_log_routes_only_the_affected_process_end_for_review(self):
        b = self.demo_board()
        items, rows, _, _, _ = b.scan_rounds.return_value
        rows[1]["flags"] = [dict(code="log_unreadable", run="fit"), dict(code="log_unreadable")]
        for suffix in ("", ":fit", ":other"):
            items.append(dict(agent="Beta", key="Beta:run_ended"+suffix, code="run_ended", kind="wake", action="check"))
        found = w.scan(b, "demo", self.cfg)[0]
        self.assertEqual({e["key"]: e["route"] for e in found.values()},
                         {"Beta:run_ended": "coordinator", "Beta:run_ended:fit": "coordinator",
                          "Beta:run_ended:other": "direct"})

    def test_outside_deadline_continues_after_message_leaves_the_window(self):
        b = self.demo_board()
        items, _, live, _, _ = b.scan_rounds.return_value
        items.append(dict(agent="", code="outside", kind="look", key="outside:75", ids=[75], action="adopt"))
        live["Alpha"]["act_state"] = "work"
        with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time") as now, \
                patch.object(w, "SETTLE", 0):
            now.return_value = 100
            w.patrol(b, self.cfg, self.d, self.path, True)
            event = next(iter(self.d["events"].values()))
            first = event["id"]
            self.assertEqual((event["state"], event["since"]), ("detected", 100))
            items.clear()
            live["Alpha"]["act_state"] = "wait"
            now.return_value = 161
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual((event["id"], event["state"], event["since"]), (first, "detected", 100))  # no reason to wake it
            items.append(dict(agent="Beta", code="blocked", kind="look", key="Beta:blocked", action="see"))
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual((event["id"], event["state"], event["target"]), (first, "sent", "Alpha"))
            items.clear()
            now.return_value = 222
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual((event["id"], event["state"]), (first, "sent"))  # the board's bookkeeping: not the owner's
            self.assertEqual(self.client.send.call_count, 1)
            b.handled_outside.return_value = {"75": {"how": "seen"}}
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertFalse(self.d["events"])

    def test_missing_user_row_keeps_the_last_provider_until_departure(self):
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        live["Beta"]["provider"] = "codex"
        b.read_rounds.return_value["quota"] = True
        providers = [dict(provider="codex", status="ok", buckets=[dict(id="weekly")])]
        b.scan_rounds.return_value = (items, rows, live, True, providers)
        low = dict(agent="", code="quota_low", kind="look", action="review",
                   key="quota:codex:weekly", provider="codex", buckets=["weekly"])
        items.append(low)
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
            before = w.read(self.path)
            self.assertEqual(before["quota_providers"], {"Beta": "codex"})
            worker = live.pop("Beta")
            providers.clear()
            items.clear()
            for _ in range(2):
                w.patrol(b, self.cfg, w.read(self.path), self.path, True)
                self.assertEqual(w.read(self.path)["events"], before["events"])
            live["Beta"] = worker
            worker["provider"] = None
            worker["program"] = ""
            w.patrol(b, self.cfg, w.read(self.path), self.path, True)
            self.assertEqual(w.read(self.path)["quota_providers"], {"Beta": "codex"})
            self.assertEqual(w.read(self.path)["events"], before["events"])
            worker["provider"] = "codex"
            items.append(low)
            providers.append(dict(provider="codex", status="ok", buckets=[dict(id="weekly")]))
            w.patrol(b, self.cfg, w.read(self.path), self.path, True)
            self.assertEqual(self.client.send.call_count, 1)
            live.pop("Beta")
            b.load.return_value[2]["members"]["Beta"]["desired"] = "left"
            providers.clear()
            items.clear()
            w.patrol(b, self.cfg, w.read(self.path), self.path, True)
            self.assertFalse(w.read(self.path)["events"])

    def test_local_model_closes_quota_event_and_codex_return_starts_a_new_deadline(self):
        b = self.demo_board()
        _, rows, live, _, _ = b.scan_rounds.return_value
        b.read_rounds.return_value["quota"] = True
        b.quota_of = lambda row: "codex" if row.get("program") == "codex-cli" else None
        low = dict(agent="", code="quota_low", kind="look", action="review",
                   key="quota:codex:5h", provider="codex", buckets=["5h"])
        quota = dict(provider="codex", status="ok", buckets=[dict(id="5h", remaining_percent=2)])
        worker = live["Beta"]

        def tick(at, codex):
            b.scan_rounds.return_value = ([low] if codex else [], rows, live, True, [quota] if codex else [])
            with patch.object(w.time, "time", return_value=at):
                w.patrol(b, self.cfg, w.read(self.path), self.path, True)
            return w.read(self.path)

        with patch.object(w, "connect", return_value=self.client):
            worker["program"] = "codex-cli"
            original = next(iter(tick(100, True)["events"].values()))
            for local_row in (dict(program="", harness_kind="dsh"), dict(program="dsh")):
                with patch.dict(worker, local_row, provider="strata"):
                    local = tick(original["since"]+1, False)
                    self.assertNotIn("Beta", local["quota_providers"])
                    self.assertFalse(local["events"])
                    self.assertEqual(local["history"][-1]["state"], "resolved")
                back = original["since"] + self.d["timeout"] + 1
                fresh = next(iter(tick(back, True)["events"].values()))
                self.assertNotEqual(fresh["id"], original["id"])
                self.assertEqual((fresh["state"], fresh["target"], fresh["since"]), ("sent", "Alpha", back))
                self.assertEqual(next(iter(tick(back+1, True)["events"].values())), fresh)
                original = fresh
            self.assertEqual(self.client.send.call_count, 3)

    def test_provider_change_and_quota_off_clear_previous_provider(self):
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        b.read_rounds.return_value["quota"] = True
        b.scan_rounds.return_value = (items, rows, live, True, [])
        previous = [dict(agent="", code="quota_low", key="quota:codex:5h")]
        providers = {"Beta": "codex"}
        live["Beta"]["provider"] = "claude"
        self.assertFalse(w.scan(b, "demo", self.cfg, previous=previous, quota_providers=providers)[3])
        self.assertEqual(providers, {"Beta": "claude"})
        b.read_rounds.return_value["quota"] = False
        w.scan(b, "demo", self.cfg, quota_providers=providers)
        self.assertFalse(providers)

    def test_wrong_saved_key_and_malformed_events_stop_before_any_mail(self):
        self.installed()
        original = dict(id="1234567890abcdef", code="run_exited", agent="Beta", route="direct",
                        key="Beta:run_exited", stamp=["start", 71, None], state="sent", since=time.time(),
                        ref="bw-1234567890abcdef", target="Beta", mid=12, action="check")
        key = w.digest([original["key"], original["stamp"]])
        w.validate_patrol(dict(self.d, events={key: original}))
        changes = [dict(route=None), dict(route="unknown"), dict(code="log_quiet"), dict(stamp=None),
                   dict(agent="Alpha"), dict(agent=""), dict(agent=None), dict(key=None), dict(action=False)]
        corrupt = [{"wrong": original}] + [{key: dict(original, **change)} for change in changes]
        for field in ("agent", "key", "route", "stamp", "code", "action"):
            corrupt.append({key: {k: v for k, v in original.items() if k != field}})
        with patch.object(w, "Mail") as mail:
            for events in corrupt:
                w.save(self.path, dict(self.d, events=events))
                with self.assertRaises(w.Stop):
                    self.command("tick", apply=True)
                self.assertEqual(w.read(self.path)["failures"], 1)
                self.assertEqual(w.read(self.path)["events"], events)
            mail.assert_not_called()

    def test_only_board_wide_events_can_have_empty_agents(self):
        self.installed()
        for code, raw in (("outside", "outside:700"), ("quota_low", "quota:codex:5h"), ("overlap", "overlap:A:B")):
            key = w.digest([raw, None])
            event = dict(id="1234567890abcdef", code=code, agent="", route="coordinator",
                         key=raw, stamp=None, state="detected", since=time.time(), action="review")
            w.validate_patrol(dict(self.d, events={key: event}))
            with self.assertRaises(w.Stop):
                w.validate_patrol(dict(self.d, events={key: dict(event, agent="Beta")}))

    def test_failed_cleanup_authentication_does_not_use_a_project_key(self):
        self.installed()
        profile = dict(name="BlueBell", id=12, project_id=1, program=w.PROGRAM, task_description="label")
        self.client.lookup.return_value = profile
        self.client.call.side_effect = [dict(status="retired", agent_name="BlueBell", project_key=None),
                                        dict(profile, retired_at="today")]
        with self.assertRaisesRegex(w.Stop, "registration-mismatch-retired"):
            w.undo_registration(self.client, self.cfg, "label", self.owner)
        self.assertTrue(all("project_key" not in call.kwargs for call in self.client.call.call_args_list))
        self.assertEqual(w.read(self.owner)["phase"], "retired")

    def test_new_failure_of_same_named_run(self):
        item = dict(agent="Beta", code="run_failed", key="Beta:run_failed:fit", at=10)
        self.assertNotEqual(w.key_for(item, {}), w.key_for(dict(item, at=20), {}))

    def test_coordinator_gets_flags_that_need_a_manual_review(self):
        b = self.demo_board()
        for code in ("compacted", "post_missed"):
            b.scan_rounds.return_value[0].append(dict(agent="Beta", code=code, kind="wake",
                                                     action="review", key="Beta:"+code))
        found, ready, _, _ = w.scan(b, "demo", self.cfg)
        self.assertEqual(len(found), 2)
        summary = {k: dict(e, began=50, stamp=40) for k, e in found.items() if e["code"] == "compacted"}
        first = w.advance(self.d, dict(found, **summary), {"Alpha"}, self.cfg, 50+w.SUMMARY_WAIT, later={"Beta"})
        self.assertEqual([self.d["events"][k]["code"] for k in first.pop("Beta")], ["compacted"])  # the member's own to deal with
        self.assertFalse(first)
        later = w.advance(self.d, {k: e for k, e in found.items() if e["code"] == "post_missed"}, ready, self.cfg,
                          50+w.SUMMARY_WAIT+w.SETTLE)
        self.assertEqual({target: [self.d["events"][k]["code"] for k in keys] for target, keys in later.items()},
                         {"Alpha": ["post_missed"]})

    def along(self, t, look=None):
        """The small matters that go to the coordinator at ``t`` with one that is worth waking it for. Alone they never go."""
        look = look or self.go
        self.assertNotIn("Alpha", look(t))
        self.obs["news"] = dict(agent="Beta", code="blocked", route="coordinator", key="Beta:blocked", stamp=t, action="see")
        told = look(t).get("Alpha", [])
        self.obs.pop("news"), self.d["events"].pop("news")
        return [key for key in told if key != "news"]

    def matter(self, code, agent="Beta", **more):
        route = "direct" if code in w.DIRECT else "coordinator"
        self.obs = {code: dict(dict(agent=agent, code=code, route=route, key="%s:%s" % (agent, code), stamp=5.5, action="see to it"), **more)}
        return code

    def test_a_mismatch_is_told_only_once_the_roster_and_plan_have_been_still(self):
        """A task handed on: for some seconds its new owner's roster line is behind the plan (trial of 12-22, notice 4)."""
        self.matter("status_mismatch", began=1000)
        self.assertFalse(self.along(1009))
        self.obs["status_mismatch"]["began"] = 1200  # one of the two changed again, and they still do not agree
        self.assertFalse(self.along(1000 + w.SETTLE))
        self.assertEqual(self.along(1200 + w.SETTLE), ["status_mismatch"])
        self.d["events"].clear()  # one that began long before this look is told at the first look
        self.assertEqual(self.along(1201 + w.SETTLE), ["status_mismatch"])
        self.d["events"]["status_mismatch"]["state"] = "detected"  # it has waited for the coordinator since 1501
        self.obs["status_mismatch"]["began"] = 2000.5  # changed after this look began: just now, not a clock ahead
        self.assertFalse(self.along(2000))
        self.d["events"].clear()
        self.obs["status_mismatch"]["began"] = 10**10  # a clock ahead of this one must not hold it for ever
        self.assertFalse(self.along(2000))
        self.assertEqual(self.along(2000 + w.SETTLE), ["status_mismatch"])

    def test_what_is_often_half_of_a_change_waits_and_the_rest_is_told_at_once(self):
        for code in w.PASSING:
            with self.subTest(code=code):
                self.d["events"].clear()
                self.matter(code)
                told = self.along if code in w.RIDES else lambda t: self.go(t).get("Alpha", [])
                self.assertFalse(told(100))
                self.assertFalse(told(99 + w.SETTLE))
                self.assertEqual(told(100 + w.SETTLE), [code])
        for code in ("blocked", "unanswered", "quiet", "run_maybe_ended", "retired"):
            with self.subTest(code=code):
                self.d["events"].clear()
                self.matter(code)
                self.assertEqual(self.go(100), {"Alpha": [code]})

    def test_rules_changed_waits_for_another_notice_to_the_coordinator(self):
        b = self.demo_board()
        folder, _, members, _ = b.load.return_value
        items, rows, _, _, _ = b.scan_rounds.return_value
        rows[0]["flags"] = [{"code": "rules_changed", "since": "12:00"}]
        with patch.object(BOARD, "board_dir", return_value=folder):
            items[:] = BOARD.round_items("demo", "Alpha", members, rows, [], set(), "Alpha")
        self.obs, self.ready, _, _ = w.scan(b, "demo", self.cfg)
        [key] = self.obs
        self.assertEqual(self.obs[key]["route"], "coordinator")
        self.assertEqual(self.along(1000), [key])  # no wake on its own, then with a matter that does wake it

    def test_the_coordinator_is_not_woken_for_a_small_matter_alone(self):
        """On 12-23 nine of the eighteen notices that woke a coordinator held nothing else."""
        self.assertLessEqual(w.RIDES, w.MINOR)  # so none of them waits for the owner instead
        for code in sorted(w.RIDES - {"compacted"}):
            with self.subTest(code=code):
                self.d.update(events={}, pending={})
                self.matter(code, agent="Gamma", began=1)  # no direct recipient
                for later in ((), {"Alpha"}):
                    for t in (1000, 1000 + w.SETTLE, 10**6):
                        self.assertFalse(w.advance(self.d, self.obs, self.ready - set(later), self.cfg, t, later=later))
                self.assertEqual(self.d["events"][code]["state"], "detected")
                self.assertEqual(self.along(10**6 + 1), [code])
                with patch.object(w.time, "time", return_value=10**6 + 1):  # told once, it does not go along again
                    w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", [code])
                self.assertFalse(self.along(10**6 + 2))  # (its reader may be in a turn yet)
                self.d["events"][code]["state"] = "acknowledged"  # once it is taken up
                self.assertFalse(self.along(10**7))
                self.d["events"][code]["state"] = "sent"  # Nobody took it up: its time over, it goes along once more, and that is all.
                self.assertEqual(self.along(10**7), [code])
                with patch.object(w.time, "time", return_value=10**7):
                    w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", [code])
                self.assertFalse(self.along(10**8))
        for code in sorted(w.RIDES & w.DIRECT - {"compacted"}):  # a member's own to put right: it is told, as before
            for who in ("Beta", "Alpha"):  # and so is the coordinator, of its own
                with self.subTest(code=code, own=who):
                    self.d.update(events={}, pending={})
                    self.matter(code, agent=who)
                    self.assertEqual(self.go(1000), {who: [code]})
        self.d.update(events={}, pending={})
        self.matter("status_mismatch", agent="Alpha", began=1)
        self.assertEqual(self.along(1000), ["status_mismatch"])  # its line on the roster is bookkeeping like any other
        for code in ("overlap", "post_missed", "not_begun", "idle_work"):  # small, but somebody lacks something, or work lies still
            with self.subTest(code=code, own=False):
                self.d.update(events={}, pending={})
                self.matter(code, agent="Gamma", began=1)
                self.assertFalse(w.advance(self.d, self.obs, self.ready, self.cfg, 100) if code in w.PASSING else {})
                self.assertEqual(self.go(100 + w.SETTLE), {"Alpha": [code]})

    def test_the_boards_bookkeeping_never_reaches_the_owner(self):
        def told(code, t):
            """Who is told at ``t``: the coordinator, of a matter that rides, along with something else."""
            groups = self.go(t)
            if code in w.RIDES and not groups:
                return {"Alpha": small} if (small := self.along(t)) else {}
            return groups
        for code in sorted(w.MINOR - {"compacted"}):
            with self.subTest(code=code, told=True):
                self.d.update(events={}, pending={})
                self.ready = set(self.cfg["targets"])
                self.matter(code, began=1)
                target, = told(code, 1000)
                with patch.object(w.time, "time", return_value=1000):
                    w.dispatch(self.client, self.cfg, self.d, self.path, target, [code])
                if target == "Beta":  # its own first, then the coordinator's
                    self.assertEqual(told(code, 1061), {"Alpha": [code]})
                    with patch.object(w.time, "time", return_value=1061):
                        w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", [code])
                again = self.d["events"][code]["state"] == "sent" and code in w.RIDES
                if again:  # nobody took it up: its time over, it goes along with the next notice once more, to the coordinator
                    self.assertEqual(told(code, 1200), {"Alpha": [code]})
                    with patch.object(w.time, "time", return_value=1200):
                        w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", [code])
                for late in ((5000, 10**6) if again else (1200, 5000, 10**6)):
                    self.assertFalse(told(code, late))
                self.assertIn(self.d["events"][code]["state"], ("sent", "escalated"))
                self.assertEqual(self.d["events"][code]["target"], "Alpha")
            with self.subTest(code=code, told=False):  # nobody to tell: it waits until the coordinator can be reached
                self.d.update(events={}, pending={})
                self.ready.clear()
                for t in (1000, 2000, 10**6):
                    self.assertFalse(self.go(t))
                self.assertEqual(self.d["events"][code]["state"], "detected")
                self.ready.add("Alpha")
                self.assertEqual(told(code, 10**6 + 1), {"Alpha": [code]})

    def test_a_small_matter_left_with_the_owner_before_comes_back_to_the_coordinator(self):
        for told in (True, False):
            with self.subTest(told=told):
                self.d["events"] = {"m": dict(agent="Beta", code="status_mismatch", route="coordinator", key="Beta:status_mismatch",
                                              stamp=None, action="agree", id="ab"*8, state="owner", since=10,
                                              **(dict(ref="bw-" + "1"*16, target="Alpha", mid=4) if told else {}))}
                self.obs = {"m": {k: self.d["events"]["m"][k] for k in ("agent", "code", "route", "key", "stamp", "action")}}
                self.d["timeout"] = 3600  # (a notice's time is not up before the end)
                self.assertFalse(self.along(5000))
                self.assertEqual(self.d["events"]["m"]["state"], "sent" if told else "detected")
                w.check_events({w.digest(["Beta:status_mismatch", None]): self.d["events"]["m"]}, 10**6)
                self.assertEqual(self.along(5000 + w.SETTLE), [] if told else ["m"])
                self.assertEqual(self.along(5000 + 3600), ["m"])  # nobody took it up: its time over, it goes along once more

    def test_a_summary_is_told_to_the_member_itself_and_to_nobody_else(self):
        self.matter("compacted", began=6)
        self.ready.discard("Beta")  # a question on its screen, say: it waits, past every deadline
        for t in (100, 1000, 10**6):
            self.assertFalse(self.go(t))
        self.assertEqual(self.d["events"]["compacted"]["state"], "detected")
        self.assertEqual(w.advance(self.d, self.obs, self.ready, self.cfg, 10**6 + 1, later={"Beta"}), {"Beta": ["compacted"]})
        with patch.object(w.time, "time", return_value=10**6 + 1):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Beta", ["compacted"])
        for t in (10**6 + 100, 10**7):
            self.assertFalse(self.go(t))
            self.assertFalse(w.advance(self.d, self.obs, self.ready, self.cfg, t, later={"Beta"}))
        self.assertEqual(self.d["events"]["compacted"]["state"], "sent")

    def test_a_summary_of_a_member_not_enrolled_is_the_coordinators_to_pass_on(self):
        self.matter("compacted", agent="Gamma", began=6)
        self.assertFalse(self.along(5 + w.SUMMARY_WAIT))
        self.assertEqual(self.along(6 + w.SUMMARY_WAIT), ["compacted"])  # with other news: not woken for it alone
        busy = lambda t: w.advance(self.d, self.obs, {"Beta"}, self.cfg, t, later={"Alpha"})
        self.d["timeout"] = 10**4
        self.assertFalse(busy(6 + w.SUMMARY_WAIT))  # in a turn it waits, and past the deadline of the news it goes with that
        self.obs["news"] = dict(agent="Beta", code="blocked", route="coordinator", key="Beta:blocked", stamp=1, action="see")
        self.assertFalse(busy(6 + w.SUMMARY_WAIT))
        self.assertEqual(busy(6 + w.SUMMARY_WAIT + 10**4), {"Alpha": ["news", "compacted"]})
        self.obs.pop("news"), self.d["events"].pop("news")
        with patch.object(w.time, "time", return_value=6 + w.SUMMARY_WAIT):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", ["compacted"])
        self.assertFalse(self.go(10**6))
        self.assertEqual(self.d["events"]["compacted"]["state"], "sent")

    def test_a_summary_is_told_to_one_that_works_on_without_the_board_or_along_with_other_news(self):
        """In the third trial (12-22) 18 of 34 notices told of a summary, and each time the member had used the board again
        of itself (the Board then raises no mark: test_cli), 17 times within twenty minutes."""
        for began, t in ((6, 5 + w.SUMMARY_WAIT), (3000, 2999 + w.SUMMARY_WAIT)):  # summarized at 5.5; at work since then, or anew
            with self.subTest(began=began):
                self.d.update(events={}, pending={})
                self.matter("compacted", began=began)
                self.assertFalse(w.advance(self.d, self.obs, {"Alpha"}, self.cfg, t, later={"Beta"}))
                self.assertEqual(w.advance(self.d, self.obs, {"Alpha"}, self.cfg, t + 1, later={"Beta"}), {"Beta": ["compacted"]})
        for agent, target in (("Beta", "Beta"), ("Gamma", "Alpha")):  # one at rest is left at rest
            with self.subTest(agent=agent):
                self.d.update(events={}, pending={})
                self.matter("compacted", agent=agent, began=None)
                self.assertFalse(self.go(10**6))
                self.assertFalse(w.advance(self.d, self.obs, {"Alpha"}, self.cfg, 10**6, later={"Beta"}))
                summary = self.obs["compacted"]
                self.matter("log_missing", agent=target)
                self.obs["compacted"] = summary
                self.assertEqual(self.go(5 + w.SUMMARY_WAIT), {target: ["log_missing"]})  # so soon after, it may well remember
                self.assertEqual(self.go(6 + w.SUMMARY_WAIT), {target: ["log_missing", "compacted"]})
                self.assertEqual(self.d["events"]["compacted"]["route"], "direct" if agent == target else "coordinator")
                del self.obs["compacted"]  # it has used the board since: nothing is left to tell
                self.assertEqual(self.go(7 + w.SUMMARY_WAIT), {target: ["log_missing"]})
                self.assertNotIn("compacted", self.d["events"])

    def test_a_member_at_work_hears_of_its_summary_and_of_nothing_else(self):
        """In the second trial (12-22) two members worked for over an hour in one turn, and never heard of theirs."""
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        items.append(dict(agent="Beta", code="compacted", key="Beta:compacted:123", at=123.25, kind="look", action="read again", arrow="in a turn"))
        self.at_work(b)
        row = live["Beta"]
        with patch.object(w, "connect", return_value=self.client):
            for state in ("prompt", None, "stalled"):
                row["act_state"] = state
                w.patrol(b, self.cfg, self.d, self.path, True)
                self.client.send.assert_not_called()
            items.append(dict(items[0], code="log_missing", key="Beta:log_missing", action="where is it"))
            row["act_state"] = "work"
            w.patrol(b, self.cfg, self.d, self.path, True)
        self.assertEqual([(c.args[1]["target"], c.args[1]["counts"]) for c in self.client.send.call_args_list], [("Beta", {"compacted": 1})])
        self.assertEqual({e["code"]: e["state"] for e in self.d["events"].values()}, {"compacted": "sent", "log_missing": "detected"})
        self.d.update(events={}, pending={"bw-" + "1"*16: dict(target="Beta", keys=[])})  # what it was sent before is not settled
        self.matter("compacted", began=6)
        self.assertFalse(w.advance(self.d, self.obs, {"Alpha"}, self.cfg, 10**4, later={"Beta"}))
        self.d["pending"].clear()
        self.assertEqual(w.advance(self.d, self.obs, {"Alpha"}, self.cfg, 10**4, later={"Beta"}), {"Beta": ["compacted"]})

    def test_one_that_begins_to_work_at_the_last_moment_still_gets_its_own_summary(self):
        b = self.demo_board()
        items, _, live, _, _ = b.scan_rounds.return_value
        items.append(dict(agent="Beta", code="compacted", key="Beta:compacted:123", at=123.25, kind="wake", action="read again"))
        items.append(dict(agent="Beta", code="log_missing", key="Beta:log_missing", kind="wake", action="where is it"))
        for state, sent in (("ask", []), ("work", [("Beta", {"compacted": 1})])):  # at a question, everything waits
            changed = dict(live, Beta=dict(live["Beta"], act_state=state))
            b.live_states = Mock(side_effect=[live, live] + [changed] * 9)
            with patch.object(w, "connect", return_value=self.client):
                w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual([(c.args[1]["target"], c.args[1]["counts"]) for c in self.client.send.call_args_list], sent)
        self.assertEqual({e["code"]: e["state"] for e in self.d["events"].values()}, {"compacted": "sent", "log_missing": "detected"})

    def test_a_summary_is_not_told_once_the_whole_plan_is_done(self):
        """The second trial (12-22) ended with three members told to read the rules again, a minute after the last task."""
        b = self.demo_board()
        b.scan_rounds.return_value[0].extend([
            dict(agent="Beta", code="compacted", key="Beta:compacted:123", at=123.25, kind="wake", action="read again"),
            dict(agent="Beta", code="log_missing", key="Beta:log_missing", kind="wake", action="where is it")])
        told = lambda: [c.args[1]["counts"] for c in self.client.send.call_args_list]
        with patch.object(w, "connect", return_value=self.client):
            b.plan_finished.return_value = True
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(told(), [{"log_missing": 1}])
            b.summaries_told.assert_not_called()  # it is not on the record: with work again, it is told
            self.at_work(b)
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(told(), [{"log_missing": 1}])
            b.plan_finished.return_value = False
            b.summaries_told.side_effect = OSError  # told, and not yet on the board's record when the last task is done
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(told(), [{"log_missing": 1}, {"compacted": 1}])
            b.plan_finished.return_value, b.summaries_told.side_effect = True, None
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(b.summaries_told.call_args.args[2], {"Beta": 123.25})
            self.assertEqual([e["state"] for e in self.d["events"].values() if e["code"] == "compacted"], ["sent"])
            b.plan_finished.return_value = False
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(len(told()), 2)  # with work again it is not told a second time

    def test_a_summary_said_in_an_answer_as_the_plan_is_done_goes_on_the_record_and_is_not_told_again(self):
        """O14 of the overall review (12-24): a summary said in its member's own command's answer, in the look that found the
        whole plan done, was closed without going on the board's record (only a summary whose state had moved on was kept,
        and said leaves the state alone); with the next task it came back under another id, to be told again."""
        b = self.demo_board()
        folder, board = b.load.return_value[:2]
        b.scan_rounds.return_value[0].append(
            dict(agent="Beta", code="compacted", key="Beta:compacted:123", at=123.25, kind="wake", action="read again"))
        with patch.object(w, "connect", return_value=self.client):
            self.at_work(b)
            b.live_states.return_value["Beta"]["act_state"] = "prompt"  # at a question: it waits
            w.patrol(b, self.cfg, self.d, self.path, True)
            event, = self.d["events"].values()
            event["said"] = dict(by="Beta", at=150)  # what the note from its own command's answer puts on it (said_here)
            b.plan_finished.return_value = True  # and in the look that reads that note, the last task is done
            w.patrol(b, self.cfg, self.d, self.path, True)
            b.summaries_told.assert_called_once_with(folder, board, {"Beta": 123.25})
            self.assertEqual([e["id"] for e in self.d["events"].values()], [event["id"]])
            b.plan_finished.return_value = False  # work again: it is not told again
            self.at_work(b)
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(self.client.send.call_count, 0)
            self.assertEqual([e["id"] for e in self.d["events"].values()], [event["id"]])

    def test_a_summary_told_goes_on_the_boards_record_once_mail_took_the_notice(self):
        b = self.demo_board()
        folder, board = b.load.return_value[:2]
        item = dict(agent="Beta", code="compacted", key="Beta:compacted:123", at=123.25, kind="wake", action="read again")
        b.scan_rounds.return_value[0].append(item)
        with patch.object(w, "connect", return_value=self.client):
            self.at_work(b)
            b.live_states.return_value["Beta"]["act_state"] = "prompt"
            w.patrol(b, self.cfg, self.d, self.path, True)
            b.summaries_told.assert_not_called()  # not told yet
            self.at_work(b)
            b.summaries_told.side_effect = OSError
            w.patrol(b, self.cfg, self.d, self.path, True)
            b.summaries_told.assert_called_once_with(folder, board, {"Beta": 123.25})
            self.assertEqual(w.emit.call_args.kwargs["summaries_unrecorded"], 1)
            b.summaries_told.side_effect = None  # not on record: tried again, without another notice
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual((b.summaries_told.call_count, self.client.send.call_count), (2, 1))
            self.assertNotIn("summaries_unrecorded", w.emit.call_args.kwargs)
            b.scan_rounds.return_value[0].clear()
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertFalse(self.d["events"])
            self.assertEqual(b.summaries_told.call_count, 2)
            # An uncertain send may not have arrived, so nothing goes on the record.
            b.scan_rounds.return_value[0].append(dict(item, key="Beta:compacted:200", at=200.5))
            self.client.send.side_effect = TimeoutError
            with self.assertRaisesRegex(w.Stop, "^uncertain-delivery-"):
                w.patrol(b, self.cfg, self.d, self.path, True)
            self.d = w.read(self.path)
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(b.summaries_told.call_count, 2)

    def test_a_shadow_rehearses_a_summary_and_records_nothing_on_the_board(self):
        b = self.demo_board()
        b.watcher_summary.return_value["mode"] = self.d["mode"] = "shadow"
        self.at_work(b)
        b.scan_rounds.return_value[0].append(dict(agent="Beta", code="compacted", key="Beta:compacted:123", at=123.25,
                                                  kind="wake", action="read again"))
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
        self.assertEqual(w.emit.call_args.kwargs["would_send"], [dict(target="Beta", counts={"compacted": 1})])
        b.summaries_told.assert_not_called()

    def test_what_a_usage_limit_stopped_waits_for_its_reset_and_not_for_the_owner(self):
        """The night of 12-23: both coordinators and a member stood at their limit from 4:42; the owner was rung for each of
        them and for all that was the coordinators' to see to, and could have done nothing about it until 7:30."""
        self.obs = {"stalled": dict(agent="Beta", code="stalled", route="owner", key="Beta:stalled", stamp=None, action="act")}
        soon = lambda t, who, ready=("Alpha",): w.advance(self.d, self.obs, set(ready), self.cfg, t, limits=set(who))
        for t in (100, 5000, 10**5):
            self.assertFalse(soon(t, ["Beta"]))
        self.assertEqual(self.d["events"]["stalled"]["state"], "detected")
        self.assertFalse(soon(10**5 + 1, []))  # a week's limit, or one that is past and has not let it go: the owner's
        self.assertEqual(self.d["events"]["stalled"]["state"], "owner")
        # The coordinator stands still itself: what it would be told waits for it, told once already or not.
        for told in (False, True):
            self.d.update(events={}, pending={})
            self.obs = {"x": dict(agent="Beta", route="direct", code="run_exited", key="Beta:run_exited", action="check", stamp=None)}
            if told:
                w.advance(self.d, self.obs, {"Beta"}, self.cfg, 100)
                with patch.object(w.time, "time", return_value=100):
                    w.dispatch(self.client, self.cfg, self.d, self.path, "Beta", ["x"])
            for t in (100, 5000, 10**5):
                self.assertFalse(soon(t, ["Alpha", "Beta"], ()))
            self.assertEqual(self.d["events"]["x"]["state"], "sent" if told else "detected")
            self.assertEqual(soon(10**5 + 1, ["Alpha"]), {"Alpha": ["x"]})  # it goes on: told at once
            self.d["events"]["x"].update(state="detected", since=100)
            self.assertFalse(soon(10**5 + 2, [], ()))
            self.assertEqual(self.d["events"]["x"]["state"], "owner")  # and with no such limit it is the owner's, as ever

    def test_one_whose_limit_is_over_is_told_to_go_on(self):
        for agent, route, target in (("Beta", "direct", "Beta"), ("Alpha", "coordinator", "Alpha"), ("Gamma", "coordinator", "Alpha")):
            with self.subTest(agent=agent):
                self.d.update(events={}, pending={})
                self.matter("limit_over", agent=agent, route=route)
                self.assertEqual(self.go(100), {target: ["limit_over"]})
                with patch.object(w.time, "time", return_value=100):
                    w.dispatch(self.client, self.cfg, self.d, self.path, target, ["limit_over"])
                self.assertFalse(self.go(159))
                self.assertEqual(self.go(161), {"Alpha": ["limit_over"]} if target != "Alpha" else {})  # it did not go on: somebody has to look
                self.assertEqual(self.d["events"]["limit_over"]["state"], "sent" if target != "Alpha" else "owner")

        def body(target, *events):
            self.d["events"] = {str(i): dict(agent=a, code=c, state="detected") for i, (a, c) in enumerate(events)}
            mail = w.Mail(1)
            mail.call = Mock(return_value=dict(verified_sender=False))
            with self.assertRaises(w.Stop):
                mail.send(self.cfg, w.make_batch(self.d, list(self.d["events"]), target, 100))
            return mail.call.call_args.kwargs["body_md"]
        own = body("Beta", ("Beta", "limit_over"))
        self.assertIn("止まっていた利用枠は戻りました。止まった所から続けてください。", own)
        self.assertNotIn("watcher take", own)
        both = body("Alpha", ("Alpha", "limit_over"), ("Beta", "run_exited"))
        self.assertIn("run_exited=1。`orrery-board watcher take demo bw-", both)
        self.assertNotIn("limit_over", both)
        self.assertIn("limit_over=1。`orrery-board watcher take", body("Alpha", ("Gamma", "limit_over")))

    def test_one_that_stops_again_and_again_is_the_owners_after_three_words(self):
        for n in range(4):
            self.d["events"].clear()
            self.matter("limit_over", stamp=100. + n)
            told = self.go(1000 + 400 * n)
            self.assertEqual(told, {"Beta": ["limit_over"]} if n < 3 else {})
            if told:
                with patch.object(w.time, "time", return_value=1000 + 400 * n):
                    w.dispatch(self.client, self.cfg, self.d, self.path, "Beta", ["limit_over"])
        for t in (2300, 9000):  # nor does the coordinator get it to pass on
            self.assertFalse(self.go(t))
        self.assertEqual(self.d["events"]["limit_over"]["state"], "owner")
        w.check_events({w.digest([e["key"], e["stamp"]]): e for e in self.d["events"].values()}, 10**6)
        self.d["events"].clear()
        self.assertEqual(self.go(1800 + 6 * 3600), {"Beta": ["limit_over"]})  # another day

    def test_a_v3_upgrade_keeps_readers_and_limits_before_history_rolls_off(self):
        entries = [dict(id=str(n), state="sent", agent="Beta", target="Beta", code="limit_over", at=t)
                   for n, t in enumerate((1000, 1400, 1800))]
        entries += [dict(id="old", state="acknowledged", target="Beta", agent="Beta", code="blocked", at=1801),
                    dict(id="e", state="acknowledged", target="Alpha", agent="Beta", code="unanswered", at=1802),
                    dict(id="e", state="resolved", target="Alpha", agent="Beta", code="unanswered", at=1803)]
        for partial in ({}, dict(read_by=["Alpha"], limit_sent={"Beta": [1400, 1800]}, seen_to={"Beta": 1500})):
            self.d = dict(events={}, pending={}, timeout=60, targets=self.cfg["targets"], history=list(entries), **partial)
            self.assertEqual(w.limit_told(self.d, "Beta", 1900), 3)
            for n in range(200):
                w.record(self.d, dict(id=str(n), agent="Gamma", code="outside"), "detected", 1900)
            self.assertEqual(w.never_read(self.d), [])
            self.assertEqual(w.seen_to(self.d, "Beta", -1), 1803)
            self.assertEqual(w.limit_told(self.d, "Beta", 2300), 3)
            self.assertEqual(w.limit_told(self.d, "Beta", 1000 + 6 * 3600), 2)
            self.matter("limit_over", stamp=200.)
            self.assertEqual(self.go(2300), {})
            self.assertEqual(self.d["events"]["limit_over"]["state"], "owner")


    def test_what_the_history_lets_go_is_still_known_after_two_hundred_lines(self):
        """O12 of the overall review (12-24): once other matters had pushed 200 lines of history out, a member told three
        times within six hours that its usage limit was over was told a fourth time, and a reader that had taken a notice
        up was to be tested again."""
        def push_out(t):  # a mail outside the board found and over, a hundred times: 200 lines
            for n in range(100):
                other = dict(id="o%d" % n, agent="Gamma", code="outside", target=None)
                w.record(self.d, other, "detected", t)
                w.record(self.d, other, "resolved", t)
        for n in range(3):
            self.d["events"].clear()
            self.matter("limit_over", stamp=100. + n)
            self.assertEqual(self.go(1000 + 400 * n), {"Beta": ["limit_over"]})
            with patch.object(w.time, "time", return_value=1000 + 400 * n):
                ref = w.dispatch(self.client, self.cfg, self.d, self.path, "Beta", ["limit_over"])["ref"]
            if n == 0:
                self.take(ref, by="Beta")
            push_out(1000 + 400 * n + 1)
        self.assertFalse(any(h.get("code") == "limit_over" or h.get("state") == "acknowledged" for h in self.d["history"]))
        self.d["events"].clear()
        self.matter("limit_over", stamp=200.)
        self.assertEqual(self.go(2300), {})  # the fourth time: the owner's
        self.assertEqual(self.d["events"]["limit_over"]["state"], "owner")
        self.assertNotIn("Beta", w.never_read(dict(self.d, targets=self.cfg["targets"])))
        self.d["events"].clear()
        self.assertEqual(self.go(1800 + 6 * 3600), {"Beta": ["limit_over"]})  # another day
        self.d["events"].clear()  # (kept by names here, not by the digests a look keeps them by)
        self.installed()
        w.validate_patrol(self.d)  # what is kept beside the history is of the shape a record takes
        for bad in (dict(read_by="Beta"), dict(limit_sent=dict(Beta=["x"])), dict(seen_to=dict(Beta=-1))):
            with self.subTest(bad=bad), self.assertRaisesRegex(w.Stop, "invalid-readers"):
                w.validate_patrol(dict(self.d, **bad))

    def test_a_sticker_says_at_whose_screen_to_press_what(self):
        event = lambda action, n: dict(agent="Beta", code="on_prompt", state="owner", since=5, id="%016x" % n, action=action)
        summary = dict(invalid=False, switching=False, mode="active", clock=False, overdue=False, failures=0, resting=False)
        for action, words in ((BOARD.ROUND_ACTIONS["on_prompt"][1].format(agent="Beta", hint=""), "Beta が画面で答えを待っています"),
                              ("Beta waits at a prompt in its terminal (likely the question about its usage limit: …)", w.AT_LIMIT % "Beta")):
            self.assertEqual(list(w.troubles(summary, dict(events={"x": event(action, 1)}, pending={})).values()), [words])
        self.assertLessEqual(len(w.sticker_words("storm-tracker", [w.AT_LIMIT % "OliveRamanujan"] * 9)[0]), 120)

    def test_a_notice_about_a_summary_says_what_to_read_and_needs_no_command(self):
        def body(target, *events):
            self.d["events"] = {str(i): dict(agent=a, code=c, state="detected") for i, (a, c) in enumerate(events)}
            mail = w.Mail(1)
            mail.call = Mock(return_value=dict(verified_sender=False))
            with self.assertRaises(w.Stop):
                mail.send(self.cfg, w.make_batch(self.d, list(self.d["events"]), target, 100))
            return mail.call.call_args.kwargs["body_md"]
        own = body("Beta", ("Beta", "compacted"))
        self.assertIn("`orrery-board skill` と、`orrery-board status demo`", own)
        self.assertNotIn("watcher take", own)
        self.assertNotIn("compacted", own)
        self.assertIn("`orrery-board skill --coordinator`", body("Alpha", ("Alpha", "compacted")))
        both = body("Beta", ("Beta", "compacted"), ("Beta", "run_exited"))
        self.assertIn("要約されました", both)
        self.assertIn("run_exited=1。`orrery-board watcher take demo bw-", both)
        self.assertNotIn("compacted", both)
        another = body("Alpha", ("Gamma", "compacted"), ("Alpha", "compacted"))
        self.assertIn("compacted=1。`orrery-board watcher take", another)
        self.assertNotIn("要約されました", body("Alpha", ("Gamma", "compacted")))
        test = body("Beta", ("Beta", "test_notice"))
        self.assertIn("受け取れるかの試しです。次の `take` を 1 回", test)
        self.assertIn("test_notice=1。`orrery-board watcher take demo bw-", test)
        self.assertNotIn("試し", body("Alpha", ("Beta", "test_notice")))

    def take(self, ref, by="Beta"):
        with patch.object(w.time, "time", return_value=150):
            w.take(NS(ref=ref, by=by, board="demo"), self.d, self.path)
        return w.emit.call_args.kwargs

    def test_one_command_shows_a_notice_and_marks_all_of_it_begun(self):
        self.obs["y"] = dict(self.obs["x"], code="log_missing", key="Beta:log_missing", action="where is it")
        self.go()
        with patch.object(w.time, "time", return_value=100):
            ref = w.dispatch(self.client, self.cfg, self.d, self.path, "Beta", ["x", "y"])["ref"]
        for _ in range(2):  # a second time it shows the same, and moves no deadline
            shown = self.take(ref)
            self.assertEqual((shown["result"], [(m["code"], m["action"]) for m in shown["matters"]]),
                             ("taken", [("run_exited", "check"), ("log_missing", "where is it")]))
            self.assertNotIn("with_owner", shown)
            self.assertEqual({e["since"] for e in self.d["events"].values()}, {150})
        self.assertEqual(w.read(self.path)["events"]["x"]["state"], "acknowledged")
        self.assertEqual([h["state"] for h in self.d["history"]].count("acknowledged"), 2)
        self.assertFalse(self.go(269))
        self.assertEqual(self.go(270), {"Alpha": ["x", "y"]})

    def test_taking_a_notice_that_is_over_handed_on_or_not_yours(self):
        ref = self.send()["ref"]
        for wrong, reason in ((dict(ref="bw-" + "0"*16), "unknown-ref"), (dict(ref=ref, by="Alpha"), "notice-for-someone-else")):
            with self.assertRaisesRegex(w.Stop, "^" + reason):
                self.take(**wrong)
        with patch.dict(os.environ, AGENT_NAME=""), self.assertRaisesRegex(w.Stop, "say-who"):
            self.take(ref, by=None)
        self.assertEqual(self.d["events"]["x"]["state"], "sent")
        self.assertEqual(self.go(161), {"Alpha": ["x"]})  # nobody took it: the coordinator hears of it
        with patch.object(w.time, "time", return_value=161):
            second = w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", ["x"])["ref"]
        shown = self.take(ref)
        self.assertEqual((shown["result"], shown["to"], shown["matters"]), ("handed-on", ["Alpha"], []))
        self.assertEqual(self.d["events"]["x"]["state"], "escalated")
        w.advance(self.d, {}, self.ready, self.cfg, 170)
        for number, who in ((ref, "Beta"), (second, "Alpha")):
            shown = self.take(number, by=who)
            self.assertEqual((shown["result"], shown["matters"]), ("over", []))
            self.assertNotIn("to", shown)

    def test_taking_a_notice_of_an_uncertain_send_is_left_to_the_operator(self):
        ref = self.uncertain()
        with self.assertRaisesRegex(w.Stop, "review-uncertain-first"):
            self.take(ref)
        with patch.dict(os.environ, AGENT_NAME="Beta"):  # the name may come from the agent's own environment
            w.resolve(NS(ref=ref, verdict="delivered", mid=5), self.d, self.path)
            self.assertEqual(self.take(ref, by=None)["result"], "taken")

    def test_a_dismissed_matter_is_not_shown_again_by_taking_its_notice(self):
        ref = self.send()["ref"]
        with patch.object(w.time, "time", return_value=161):
            self.assertEqual(self.go(161), {"Alpha": ["x"]})
            second = w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", ["x"])["ref"]
        w.handle_event(NS(action="dismiss", id=self.d["events"]["x"]["id"], board="demo", confirm="demo"), self.d, self.path)
        for number, who in ((ref, "Beta"), (second, "Alpha")):  # both hear the same: there is nothing left to do
            shown = self.take(number, by=who)
            self.assertEqual((shown["result"], shown["matters"]), ("over", []))
        self.assertEqual(self.d["events"]["x"]["state"], "dismissed")

    def test_the_first_notice_cannot_be_taken_while_its_escalation_is_uncertain(self):
        ref = self.send()["ref"]
        self.assertEqual(self.go(161), {"Alpha": ["x"]})
        self.client.send.side_effect = TimeoutError
        with self.assertRaisesRegex(w.Stop, "^uncertain-delivery-"):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", ["x"])
        with self.assertRaisesRegex(w.Stop, "review-uncertain-first"):
            self.take(ref)
        self.assertEqual(self.d["events"]["x"]["state"], "sent")

    def test_a_matter_already_with_the_owner_is_shown_as_that_and_not_begun(self):
        self.obs = {"a": dict(agent="Beta", route="coordinator", code="blocked", key="Beta:blocked", action="see"),
                    "b": dict(agent="Beta", route="coordinator", code="quiet", key="Beta:quiet", action="look")}
        self.go(100)
        with patch.object(w.time, "time", return_value=100):
            ref = w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", ["a", "b"])["ref"]
        w.handle_event(NS(action="ack", id=self.d["events"]["b"]["id"], ref=ref, by="Alpha"), self.d, self.path)
        self.d["events"]["b"]["since"] = 150
        self.go(165)
        self.assertEqual([self.d["events"][k]["state"] for k in "ab"], ["owner", "acknowledged"])
        shown = self.take(ref, by="Alpha")
        self.assertEqual((shown["result"], [m["code"] for m in shown["matters"]], [m["code"] for m in shown["with_owner"]]),
                         ("taken", ["quiet"], ["blocked"]))
        self.go(10**4)
        shown = self.take(ref, by="Alpha")
        self.assertEqual((shown["result"], shown["matters"], len(shown["with_owner"])), ("with-owner", [], 2))
        self.assertEqual({e["state"] for e in self.d["events"].values()}, {"owner"})

    def test_taking_says_which_run_post_or_limit_each_matter_is_about(self):
        when = 1797910348
        clock = time.strftime("%m/%d %H:%M", time.localtime(when))
        for key, code, agent, stamp, about in (
                ("Beta:run_exited", "run_exited", "Beta", [None, 7, None], None),
                ("Beta:run_exited:fit:2", "run_exited", "Beta", [None, 7, None], "fit:2"),
                ("Beta:post_missed:512", "post_missed", "Beta", None, "512"), ("outside:110", "outside", "", None, "110"),
                ("overlap:Ann:Bob", "overlap", "", None, "Ann:Bob"), ("quota:codex:5h", "quota_low", "", None, "codex:5h"),
                ("Beta:run_failed:%d" % when, "run_failed", "Beta", [None, None, when + .4], clock),
                ("Beta:run_failed:123456789", "run_failed", "Beta", [None, None, when + .4], "123456789"),  # a run of that name
                ("Gamma:compacted:%d" % when, "compacted", "Gamma", when + .4, clock)):
            with self.subTest(key=key):
                self.assertEqual(w.about(dict(key=key, code=code, agent=agent, stamp=stamp)), about)

    def test_taking_posts_that_missed_someone_shows_how_to_leave_them_as_they_are(self):
        self.obs = {str(n): dict(agent=who, route="coordinator", code="post_missed", key="%s:post_missed:%d" % (who, n), action="send it again")
                    for who, n in (("Beta", 512), ("Beta", 514), ("Ann", 513))}
        self.obs["x"] = dict(agent="Beta", route="coordinator", code="post_missed", key="Beta:post_missed", action="no number")
        self.go(100)
        with patch.object(w.time, "time", return_value=500):
            ref = w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", sorted(self.obs))["ref"]
        self.d["mode"] = "off"  # the board may have moved to another Mail since, where the numbers are other posts'
        self.assertNotIn("if_nothing_is_needed", self.take(ref, by="Alpha"))
        self.d["mode"] = "active"
        shown = self.take(ref, by="Alpha")
        self.assertEqual((shown["result"], len(shown["matters"])), ("taken", 4))
        self.assertEqual(shown["if_nothing_is_needed"], ["orrery-board rounds demo --ack Ann 513 --from Alpha",
                                                         "orrery-board rounds demo --ack Beta 512 514 --from Alpha"])
        for n in (512, 513, 514):
            del self.obs[str(n)]
        self.go(600)  # their flags are off
        self.assertNotIn("if_nothing_is_needed", self.take(ref, by="Alpha"))

    # ── whether our notices can be read ──
    def test_a_notice_is_taken_up_from_a_sandbox_and_the_next_look_files_it(self):
        """A coordinator in Codex's workspace-write sandbox (12-23) reads this record and may write only in its project: it
        was told eighteen times, and could take none of them."""
        if not os.geteuid():
            self.skipTest("nothing is read-only for root")
        self.path = self.path.with_name("patrol.json")
        b, root = self.demo_board(), self.path.parent
        folder = b.load.return_value[0]
        folder.mkdir(parents=True)
        b.leave_taken, b.taken_left, b.taken_filed, b.watcher_dir = BOARD.leave_taken, BOARD.taken_left, BOARD.taken_filed, lambda name: root
        b.scan_rounds.return_value[0].append(dict(agent="Beta", code="run_exited", kind="wake", key="Beta:run_exited:fit", action="check it"))

        def sandboxed(*argv, board=0o700):
            """What a command says, and its exit code, where the board's folder is all that can be written."""
            w.emit.reset_mock()
            folder.chmod(board), (root/"lock").chmod(0o400), root.chmod(0o500)
            try:
                w.main(b, list(argv))
                code = 0
            except SystemExit as exc:
                code = exc.code
            finally:
                root.chmod(0o700), (root/"lock").chmod(0o600), folder.chmod(0o700)
            return w.emit.call_args.kwargs, code
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
            ref, (event,) = w.emit.call_args.kwargs["sent"][0]["ref"], self.d["events"].values()
            (root/"lock").touch()
            before, left = self.path.read_bytes(), folder/"taken.json"
            for argv, said, code in ((("take", "demo", ref, "--by", "Alpha"), "notice-for-someone-else", 2),
                                     (("take", "demo", "bw-" + "0"*16, "--by", "Beta"), "unknown-ref", 2),
                                     (("ack", "demo", event["id"], "--ref", ref, "--by", "Beta"), "PermissionError", 3)):
                shown, exit_code = sandboxed(*argv)
                self.assertEqual((shown["reason"], exit_code), (said, code))
            shown, code = sandboxed("take", "demo", ref, "--by", "Beta", board=0o500)  # not even there: it still reads what to do
            self.assertEqual((code, shown["result"], shown["receipt"], left.exists()), (0, "taken", "could-not-be-left", False))
            for _ in range(2):
                shown, code = sandboxed("take", "demo", ref, "--by", "Beta")
                self.assertEqual((code, shown["result"], shown["receipt"]), (0, "taken", "left-on-the-board"))
                self.assertEqual([(m["code"], m["action"], m["about"]) for m in shown["matters"]], [("run_exited", "check it", "fit")])
            self.assertEqual((self.path.read_bytes(), list(w.read(left))), (before, [ref]))
            self.assertEqual(sandboxed("events", "demo")[1], 0)
            with (root/"lock").open("a") as busy:  # a look is going on: it waits for its turn, as outside
                fcntl.flock(busy, fcntl.LOCK_EX)
                with patch.object(w, "PATIENCE", 0):
                    self.assertEqual(sandboxed("take", "demo", ref, "--by", "Beta"), (dict(result="stop", reason="watcher-busy-retry-later"), 2))
                with patch.object(w.time, "sleep", side_effect=lambda s: fcntl.flock(busy, fcntl.LOCK_UN)) as waited:
                    self.assertEqual(sandboxed("take", "demo", ref, "--by", "Beta")[0]["result"], "taken")
                self.assertEqual(waited.call_count, 1)
            note = dict(w.read(left)[ref], at=BOARD.iso_time(event["since"] + 2))
            left.write_text(w.json.dumps({ref: note}))
            with patch.object(w.time, "time", return_value=event["since"] + 40):
                w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual((event["state"], left.exists(), self.client.send.call_count), ("acknowledged", False, 1))
            self.assertAlmostEqual(event["since"], BOARD.epoch(note["at"]))  # its time runs from the taking, not from this look
            self.assertEqual(w.read(self.path)["events"], self.d["events"])

    def test_a_note_on_the_board_counts_only_for_a_notice_that_went_to_its_writer(self):
        ref, (event,) = self.send()["ref"], self.d["events"].values()
        b = NS(taken_left=Mock(), taken_filed=Mock(), epoch=BOARD.epoch)
        for notes in ({ref: {"by": "Alpha", "at": "2026-12-23T21:00:00"}}, {"bw-" + "0"*16: {"by": "Beta"}}, {ref: 5, "x": None, "": {}}):
            b.taken_left.return_value = notes
            w.file_taken(b, "folder", self.d, self.path)
            self.assertEqual(event["state"], "sent")
            b.taken_filed.assert_called_with("folder", notes)  # nothing of ours: it goes
        for at in (None, "soon", "1999-01-01T00:00:00+00:00", "2999-01-01T00:00:00+00:00"):  # a time that cannot be: now
            event.update(state="sent", since=100)
            b.taken_left.return_value = {ref: {"by": "Beta", "at": at}}
            with patch.object(w.time, "time", return_value=130):
                w.file_taken(b, "folder", self.d, self.path)
            self.assertEqual((event["state"], event["since"]), ("acknowledged", 130))
        b.taken_filed.reset_mock()
        b.taken_left.side_effect = PermissionError
        w.file_taken(b, "folder", self.d, self.path)  # the board's folder out of reach: the look goes on
        self.d["events"].clear()
        self.obs["x"]["key"] = "Beta:run_exited:2"
        doubt = self.uncertain()
        b.taken_left.side_effect, b.taken_left.return_value = None, {doubt: {"by": "Beta"}}
        w.file_taken(b, "folder", self.d, self.path)
        b.taken_filed.assert_not_called()  # kept until the operator has settled whether it was sent

    def test_a_new_recipient_takes_a_test_notice_before_anything_depends_on_it(self):
        b = self.demo_board()
        self.d.update(untested=["Alpha", "Beta", "Gone"], changed=900)
        self.cfg["targets"]["Gone"] = self.d["targets"]["Gone"] = 14  # has left the board meanwhile
        b.load.return_value[2]["members"]["Gone"] = dict(desired="left")
        numbers = iter(range(200, 300))
        self.client.send.side_effect = lambda s, batch: next(numbers)
        self.at_work(b, since=900)

        def look(at):
            now.return_value = at
            w.patrol(b, self.cfg, self.d, self.path, True)
            return [(one["target"], one["counts"]) for one in w.emit.call_args.kwargs["sent"]]

        def takes(who, number=-1):
            w.take(NS(ref=[call.args[1]["ref"] for call in self.client.send.call_args_list if call.args[1]["target"] == who][number],
                      by=who, board="demo"), self.d, self.path)
            return w.emit.call_args.kwargs
        with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time") as now:
            self.assertEqual(look(1000), [("Alpha", {"test_notice": 1})])  # Beta is in a turn, and one gone is asked nothing
            self.assertTrue(self.client.send.call_args.args[1]["testing"])
            now.return_value = 1010
            shown = takes("Alpha")
            self.assertEqual((shown["result"], [m["code"] for m in shown["matters"]]), ("taken", ["test_notice"]))
            self.assertIn("nothing to do but take this notice", shown["matters"][0]["action"])
            self.assertEqual(self.d["untested"], ["Beta", "Gone"])
            self.assertEqual(look(1200), [])  # still in its turn, past every deadline: nobody else hears of it
            b.live_states.return_value["Beta"]["act_state"] = "wait"
            b.scan_rounds.return_value[1][1].update(turn=False)
            self.assertEqual(look(1300), [("Beta", {"test_notice": 1})])
            self.assertEqual(look(1329), [])
            self.assertEqual(look(1331), [("Alpha", {"test_notice": 1})])  # half the usual time: the coordinator is to ask it
            self.assertFalse(self.client.send.call_args.args[1]["testing"])
            self.assertIn("If you are not Beta, it has not taken its own", takes("Alpha")["matters"][0]["action"])
            self.assertEqual((look(1440), look(1460)), ([], []))
            event, = self.d["events"].values()
            self.assertEqual((event["state"], self.d["untested"]), ("owner", ["Beta", "Gone"]))
            summary = dict(attention=True, switching=False, mode="active", clock=False, overdue=False, failures=0, unread=0)
            self.assertEqual(w.troubles(summary, self.d), {"event:" + event["id"]: "Beta が見張りの知らせを受け取れていません"})
            self.assertEqual(takes("Beta", 0)["result"], "handed-on")  # late, and it can read all the same
            self.assertEqual((self.d["untested"], look(1500), self.d["events"]), (["Gone"], [], {}))
            w.validate_patrol(w.read(self.path))

    def test_a_dsh_member_still_for_a_while_whose_state_cannot_be_read_is_told(self):
        """The dashboard may read no state off a dsh member's screen (act_state None, for hours on one board). The
        board's live rows (mid_turn) take one still for REST_SECONDS as at rest, so a notice reaches it, its test notice
        too: on one board (12-24) one member's never went. A screen-read harness (Claude, Codex) stays unknown."""
        row = dict(name="Beta", running=True, act_state=None, harness="dsh", last_active=1000, live="* dsh")
        self.assertEqual(BOARD.mid_turn(row, 1000 + BOARD.REST_SECONDS)["act_state"], "wait")
        self.assertIsNone(BOARD.mid_turn(row, 1000 + BOARD.REST_SECONDS - 1)["act_state"])
        self.assertIsNone(BOARD.mid_turn(dict(row, harness="codex-cli"), 5000)["act_state"])
        self.assertIsNone(BOARD.mid_turn(dict(row, running=None), 5000)["act_state"])
        self.assertIsNone(BOARD.mid_turn(dict(row, last_active=None), 5000)["act_state"])
        self.assertEqual(BOARD.mid_turn(dict(row, live="\u2802 dsh"), 5000)["act_state"], "work")  # a spinner: in a turn
        self.assertEqual(BOARD.mid_turn(dict(row, act_state="ask"), 5000)["act_state"], "ask")
        self.assertIsNone(BOARD.mid_turn(dict(row, harness="orrery-dot", harness_kind="orrery-dot"), 5000)["act_state"])  # no screen
        rested = BOARD.mid_turn(row, 5000)
        self.assertEqual(rested["rest_by"], "stillness")
        self.assertFalse(BOARD.at_rest(rested))  # never enough to stop it: it may be in a long step
        self.assertTrue(BOARD.at_rest(dict(row, act_state="wait")))
        b = self.demo_board()
        self.d.update(untested=["Beta"], changed=900)
        beta = dict(b.live_states.return_value["Beta"], act_state=None, harness="dsh", last_active=1000 - BOARD.REST_SECONDS + 60)
        numbers = iter(range(200, 300))
        self.client.send.side_effect = lambda s, batch: next(numbers)

        def look(at):
            now.return_value = at
            w.patrol(b, self.cfg, self.d, self.path, True)
            return [(one["target"], one["counts"]) for one in w.emit.call_args.kwargs["sent"]]
        with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time") as now:
            live = b.live_states.return_value
            b.live_states.side_effect = lambda *a, **k: dict(live, Beta=BOARD.mid_turn(beta, now.return_value))
            self.assertEqual(look(1000), [])  # still for 4 minutes only: its state may come back
            self.assertEqual(look(1100), [("Beta", {"test_notice": 1})])

    def test_a_test_notice_sent_before_a_shadow_spell_is_the_same_one_after_it(self):
        """O13 of the overall review (12-24): a test notice went out, and a shadow look 8 s later closed it, as one a shadow
        look does not make; back in active, the same reader got another under another number, and the first came to
        nothing. A shadow look still opens and sends none."""
        b = self.demo_board()
        self.d.update(untested=["Alpha"], changed=900)
        numbers = iter(range(200, 300))
        self.client.send.side_effect = lambda s, batch: next(numbers)
        self.at_work(b, since=900)

        def look(at, mode):
            self.d["mode"] = mode
            b.watcher_summary.return_value = dict(mode=mode, scope="instance", instance="test")  # the board's mark says so too
            now.return_value = at
            w.patrol(b, self.cfg, self.d, self.path, True)
            return [(one["target"], one["counts"]) for one in w.emit.call_args.kwargs.get("sent") or []]
        with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time") as now:
            self.assertEqual(look(1000, "active"), [("Alpha", {"test_notice": 1})])
            ref = self.client.send.call_args.args[1]["ref"]
            self.assertEqual(look(1008, "shadow"), [])
            event, = self.d["events"].values()
            self.assertEqual((event["state"], event["ref"]), ("sent", ref))  # it waits for its reader still
            self.assertEqual(look(1010, "active"), [])  # not sent again
            self.assertEqual(self.client.send.call_count, 1)
            now.return_value = 1020
            w.take(NS(ref=ref, by="Alpha", board="demo"), self.d, self.path)
            self.assertEqual(w.emit.call_args.kwargs["result"], "taken")  # the first number is the one it takes up
            self.assertEqual(self.d["untested"], [])
            self.assertEqual(look(1030, "shadow"), [])  # once taken and nobody is to be tested, it is over as before
            self.assertEqual([e["state"] for e in self.d["events"].values()], [])

    def test_a_test_notice_that_cannot_go_out_for_half_an_hour_is_the_owners_to_look_at(self):
        """Its reader was never seen at rest, so it never went out and nobody else heard of it (12-24): after TEST_UNSENT the
        guard's sticker names it, once (one key), and not while the board rests."""
        summary = dict(attention=False, switching=False, mode="active", clock=False, overdue=False, failures=0, unread=0)
        state = dict(pending={}, events={"k": dict(id="abc", code="test_notice", state="detected", agent="Beta", since=1000)},
                     last_ok=1000 + w.TEST_UNSENT - 1)
        self.assertEqual(w.troubles(summary, state), {})
        state["last_ok"] = 1000 + w.TEST_UNSENT  # a look 30 minutes on, which did not see it at rest, at work or at a limit
        self.assertEqual(list(w.troubles(summary, state)), ["unsent:abc"])
        self.assertIn("Beta に試しの知らせを 30 分以上送れていません", w.troubles(summary, state)["unsent:abc"])
        self.assertEqual(w.troubles(dict(summary, resting="all done"), state), {})
        state["events"]["k"]["held"] = 1000 + w.TEST_UNSENT - 5  # seen at work (or at a limit) at that look: why is known
        self.assertEqual(w.troubles(summary, state), {})
        state["events"]["k"].pop("held")
        state["events"]["k"]["state"] = "sent"
        self.assertEqual(w.troubles(summary, state), {})  # it went out: its own way on (to the coordinator, then the owner)

    def test_a_test_notice_held_by_a_turn_records_when_its_reader_was_last_seen_at_work(self):
        b = self.demo_board()
        self.d.update(untested=["Beta"], changed=900)
        self.at_work(b, since=900)
        with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time", return_value=5000):
            w.patrol(b, self.cfg, self.d, self.path, True)
        event = next(e for e in self.d["events"].values() if e["code"] == "test_notice" and e["agent"] == "Beta")
        self.assertEqual((event["state"], event.get("held")), ("detected", 5000))
        summary = dict(attention=False, switching=False, mode="active", clock=False, overdue=False, failures=0, unread=0)
        with patch.object(w.time, "time", return_value=5000 + w.TEST_UNSENT + 600):
            self.assertEqual(w.troubles(summary, self.d), {})  # no look since it was seen at work: the clock alone tells nothing
        self.d["last_ok"] = 5000 + w.TEST_UNSENT  # a look 30 min on that did not see it at work (nor at rest)
        event["unseen"] = 1  # what that look puts on it (advance)
        self.assertEqual(w.troubles(summary, self.d), {})  # one look may have misread a reader at work all along (review 12c)
        event.update(unseen=2, unseen_since=5000)  # and the next could not tell either
        self.assertEqual(list(w.troubles(summary, self.d)), ["unsent:" + event["id"]])

    def test_a_ready_look_breaks_the_unseen_streak_even_if_delivery_waits(self):
        b = self.demo_board()
        self.d.update(untested=["Beta"], changed=900)
        summary = dict(attention=False, switching=False, mode="active", clock=False, overdue=False, failures=0, unread=0)

        def look(at, state):
            b.live_states.return_value["Beta"]["act_state"] = state
            with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time", return_value=at), \
                    patch.object(w, "eligible", return_value=False) as check:
                w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(check.called, state == "wait")
            e = next(e for e in self.d["events"].values() if e["code"] == "test_notice")
            return e.get("unseen"), e.get("unseen_since"), bool(w.troubles(summary, self.d))

        self.assertEqual(look(1000, "prompt"), (1, 1000, False))
        self.assertEqual(look(1600, "wait"), (0, None, False))
        self.assertEqual(look(3500, "prompt"), (1, 3500, False))
        self.assertEqual(look(4100, "prompt"), (2, 3500, True))
        self.client.send.assert_not_called()

    def test_the_looks_that_could_not_tell_a_test_notices_reader_are_counted_in_a_row(self):
        """Review 12c (12-24): looks 30 minutes apart, and one of them could not read a reader at work all along: its test
        notice went on the owner's sticker. A look counts the looks in a row that could not tell its reader's state, and one
        that sees it at work (or at a limit) starts that count again."""
        b = self.demo_board()
        self.d.update(untested=["Beta"], changed=900)
        self.at_work(b, since=900)
        summary = dict(attention=False, switching=False, mode="active", clock=False, overdue=False, failures=0, unread=0)

        def look(at, state):
            b.live_states.return_value["Beta"]["act_state"] = state
            with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time", return_value=at):
                w.patrol(b, self.cfg, self.d, self.path, True)
            event = next(e for e in self.d["events"].values() if e["code"] == "test_notice" and e["agent"] == "Beta")
            return event.get("held"), event.get("unseen"), list(w.troubles(summary, self.d))
        self.assertEqual(look(5000, "work"), (5000, 0, []))
        self.assertEqual(look(5000 + w.TEST_UNSENT, "prompt"), (5000, 1, []))  # its screen could not be told once
        self.assertEqual(look(5000 + 2 * w.TEST_UNSENT, "work"), (5000 + 2 * w.TEST_UNSENT, 0, []))  # at work all along
        self.assertEqual(look(5000 + 3 * w.TEST_UNSENT, "prompt")[:2], (5000 + 2 * w.TEST_UNSENT, 1))
        held, unseen, shown = look(5000 + 4 * w.TEST_UNSENT, "prompt")  # twice in a row: the owner's to look at
        self.assertEqual((held, unseen, [key.split(":")[0] for key in shown]), (5000 + 2 * w.TEST_UNSENT, 2, ["unsent"]))
        self.assertEqual(look(20000, "work"), (20000, 0, []))
        for at, count in ((20000 + w.TEST_UNSENT, 1), (20060 + w.TEST_UNSENT, 2), (20120 + w.TEST_UNSENT, 3)):
            self.assertEqual(look(at, "prompt"), (20000, count, []))  # looks brought forward, a minute apart: one glance
        self.assertEqual(len(look(20000 + w.TEST_UNSENT + w.UNSEEN_APART, "prompt")[2]), 1)

    def test_a_coordinator_that_does_not_take_its_test_notice_is_the_owners_to_look_at(self):
        self.d["untested"] = ["Alpha"]
        self.obs = w.test_notices(self.d, self.cfg, {"members": {"Alpha": dict(desired="active")}})
        (key, event), = self.obs.items()
        self.assertEqual(w.digest([event["key"], event["stamp"]]), key)
        # Put back, the version before this one still reads the record: it knows no direct matter of this kind.
        self.assertEqual((event["route"], "test_notice" in w.DIRECT), ("coordinator", False))
        self.assertEqual(self.go(100), {"Alpha": [key]})
        with patch.object(w.time, "time", return_value=100):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", [key])
        self.assertFalse(self.go(129))
        self.assertEqual(self.d["events"][key]["state"], "sent")
        self.assertFalse(self.go(130))
        self.assertEqual(self.d["events"][key]["state"], "owner")

    def test_events_names_those_still_to_be_tested_but_not_one_that_has_left(self):
        b = self.demo_board()
        b.load.return_value[2]["members"]["Alpha"]["desired"] = "left"
        self.local = b
        for untested, shown in ((["Alpha", "Beta"], ["Beta"]), (["Alpha"], None), ([], None)):
            w.save(self.path, dict(self.d, untested=untested))
            self.command("events", history=False)
            self.assertEqual(w.emit.call_args.kwargs.get("untested"), shown)
        w.save(self.path, dict(self.d, untested=["Alpha"]))
        b.load.side_effect = SystemExit  # a board that cannot be read: what the record says
        self.command("events", history=False)
        self.assertEqual(w.emit.call_args.kwargs["untested"], ["Alpha"])

    def test_who_is_tested_when_a_watcher_begins_to_send(self):
        b = self.demo_board()
        b.watcher_summary.return_value["mode"] = "shadow"
        self.d.update(mode="shadow", shadow_ready=True, last_ok=time.time(), unread=dict(by="Alpha", n=2, first=1.0, second=2.0),
                      history=[dict(state="acknowledged", target="Beta"), dict(state="sent", target="Alpha")])
        with patch.object(w, "connect", return_value=self.client):
            w.mode(b, NS(to="active", confirm="BlueBell", legacy_off=True), self.cfg, self.d, self.path)
        saved = w.read(self.path)
        self.assertEqual((saved["mode"], saved["untested"]), ("active", ["Alpha"]))  # Beta has taken one before
        self.assertNotIn("unread", saved)

    def test_resolving_a_delivery_counts_the_resting_coordinator_once_at_send_time(self):
        def send(at, lost=False, rested=True):
            key = "Beta:blocked:%d" % at
            obs = dict(agent="Beta", route="coordinator", code="blocked", key=key, stamp=at, action="see")
            self.obs[key] = obs
            self.go(at)
            self.client.send.side_effect = TimeoutError() if lost else None
            with patch.object(w.time, "time", return_value=at):
                if not lost:
                    return w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", [key], rested)["ref"]
                with self.assertRaises(w.Stop):
                    w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", [key], rested)
            self.d = w.read(self.path)
            return next(iter(self.d["pending"]))

        self.obs = {}
        first = send(1000)
        second = send(1100, True)
        self.assertEqual(self.d["unread"]["n"], 1)
        w.resolve(NS(ref=second, verdict="delivered", mid=42), self.d, self.path)
        self.assertEqual(BOARD.notices_unread(self.d, 1700), 2)
        self.assertEqual(self.d["unread_refs"], [[first, 1000], [second, 1100]])
        w.read_up_to(self.d, "Alpha", first)
        self.assertEqual(self.d["unread_refs"], [[second, 1100]])
        busy = send(1800, True, rested=False)
        w.resolve(NS(ref=busy, verdict="delivered", mid=43), self.d, self.path)
        missing = send(1900, True)
        w.resolve(NS(ref=missing, verdict="not-delivered"), self.d, self.path)
        older = send(2000, True)
        self.d["pending"][older].pop("rested_coordinator")
        w.resolve(NS(ref=older, verdict="delivered", mid=44), self.d, self.path)
        self.assertIn("unread count unchanged", w.emit.call_args.kwargs["note"])
        self.assertEqual(self.d["unread_refs"], [[second, 1100]])


    def test_a_notice_left_unread_once_may_be_chance_and_twice_is_the_owners_matter(self):
        """What the other boards' records show: at most one in a row. The one that could read none: nineteen."""
        def tell(t, who="Alpha", rested=True, code="blocked", agent="Beta"):
            self.d["events"].clear()
            self.obs = {str(t): dict(agent=agent, code=code, route="coordinator", key="%s:%s:%d" % (agent, code, t), stamp=t, action="see")}
            self.go(t)
            with patch.object(w.time, "time", return_value=t):
                return w.dispatch(self.client, self.cfg, self.d, self.path, who, list(self.obs), rested)["ref"]
        unread = lambda last: BOARD.notices_unread(self.d, last)
        tell(1000)
        self.assertEqual(unread(10**6), 0)
        tell(2000, rested=False)  # one in a turn reads it when that ends
        tell(2100, who="Beta")  # a member's own go to the coordinator in time
        tell(2200, code="compacted", agent="Alpha")  # says all in words: there is nothing to take
        self.assertEqual((self.d["unread"], unread(10**6)), (dict(by="Alpha", n=1, first=1000), 0))
        tell(3000)
        self.assertEqual([unread(last) for last in (None, 3000, 3599, 3600)], [0, 0, 0, 2])  # by a look that gave it time
        tell(4000)
        self.assertEqual((unread(3600), unread(4001)), (3, 3))
        self.assertEqual(self.d["unread"], dict(by="Alpha", n=3, first=1000, second=3000))
        self.d["untested"] = ["Alpha"]  # its test notice is followed up by itself
        self.assertEqual(unread(4001), 0)
        self.d["untested"] = []
        summary = dict(attention=True, switching=False, mode="active", clock=False, overdue=False, failures=0, unread=3)
        self.assertEqual(w.troubles(summary, dict(self.d, events={})), {"unread:1000": "Alpha が見張りの知らせを 3 通続けて受け取っていません"})
        self.take(tell(5000), by="Alpha")
        self.assertNotIn("unread", self.d)
        ref = tell(6000)
        self.assertEqual(self.d["unread"]["n"], 1)
        event, = self.d["events"].values()
        w.handle_event(NS(action="ack", id=event["id"], ref=ref, by="Alpha"), self.d, self.path)  # the other way to take one
        self.assertNotIn("unread", self.d)

    def test_taking_one_of_more_than_two_hundred_notices_keeps_the_later_ones(self):
        for i in range(w.UNREAD_REFS - 2):
            w.one_more_unread(self.d, "Alpha", 1000 + 60*i, "early%d" % i)
        refs = []
        for t in (20000, 20100, 20200):
            self.d["events"].clear()
            self.obs = {str(t): dict(agent="Beta", code="blocked", route="coordinator", key="Beta:blocked:%d" % t, stamp=t, action="see")}
            self.go(t)
            with patch.object(w.time, "time", return_value=t):
                refs.append(w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", list(self.obs), True)["ref"])
        self.assertEqual(self.d["unread"]["n"], w.UNREAD_REFS + 1)
        self.assertEqual(len(self.d.get("unread_refs", [])), w.UNREAD_REFS)
        w.read_up_to(self.d, "Alpha", "early0", 1000)  # outside the retained window
        self.assertEqual(self.d["unread"]["n"], w.UNREAD_REFS + 1)
        self.take(refs[0], by="Alpha")
        self.assertEqual(self.d["unread"], dict(by="Alpha", n=2, first=20100, second=20200))
        self.take(refs[2], by="Alpha")
        self.assertNotIn("unread", self.d)


    def test_taking_up_an_old_notice_again_leaves_the_later_unread_ones_unread(self):
        """O11 of the overall review (12-24): the coordinator took up an old notice again, whose matter was over, and the two
        notices it had got at rest since and not taken up no longer counted as unread. Taking up one of a row reads it and
        those before it; those after it stay unread."""
        def tell(t):
            self.d["events"].clear()  # the matters before are over
            self.obs = {str(t): dict(agent="Beta", code="blocked", route="coordinator", key="Beta:blocked:%d" % t, stamp=t, action="see")}
            self.go(t)
            with patch.object(w.time, "time", return_value=t):
                return w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", list(self.obs), True)["ref"]
        unread = lambda: BOARD.notices_unread(self.d, 10**6)
        old = tell(1000)
        self.take(old, by="Alpha")
        self.assertNotIn("unread", self.d)
        first, second, third = tell(2100), tell(2200), tell(2300)
        self.assertEqual(unread(), 3)
        self.take(old, by="Alpha")  # again: its matter is over
        self.assertEqual(unread(), 3)
        self.take(first, by="Alpha")  # its matter is over too, but it is one of the row: read now
        self.assertEqual((self.d["unread"], unread()), (dict(by="Alpha", n=2, first=2200, second=2300), 2))
        self.take(third, by="Alpha")  # the last of the row: the one before it is read as well
        self.assertNotIn("unread", self.d)
        self.take(second, by="Alpha")
        self.assertNotIn("unread", self.d)
        # A row kept by a version before the numbers were: as before, the notice that went in it ends it.
        tell(3000), tell(3100)
        self.d.pop("unread_refs")
        self.take(old, by="Alpha")
        self.assertEqual(unread(), 2)
        ref = tell(3200)
        self.assertNotIn("unread_refs", self.d)
        self.take(ref, by="Alpha")
        self.assertNotIn("unread", self.d)

    def test_a_notice_taken_up_once_its_matters_are_over_reads_those_before_it_too(self):
        """The coordinator took up the last of three, which had reached it in its turn, when all was over: the two before it
        stayed unread, and the owner was told so. The same with a row that the version before had begun: it never ended."""
        clock = iter(range(1, 10**6))

        def tell(t, rested=True):
            self.d["events"].clear()
            self.obs = {str(t): dict(agent="Beta", code="blocked", route="coordinator", key="Beta:blocked:%d" % t, stamp=t, action="see")}
            self.go(t)
            with patch.object(w.time, "time", side_effect=lambda: t + next(clock)*1e-6):  # as a real clock, it moves on in between
                return w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", list(self.obs), rested)["ref"]
        first, second = tell(1000), tell(2800)
        last = tell(4600, rested=False)
        self.d["events"].clear()
        self.assertEqual(self.d["unread"]["n"], 2)
        self.take(last, by="Alpha")
        self.assertNotIn("unread", self.d)
        for over in (False, True):  # begun by the version before: its first notice is taken up in time, or late
            with self.subTest(over=over):
                ref = tell(6400 + 1800*over)
                del self.d["unread_refs"]
                if over:
                    self.d["events"].clear()
                self.take(ref, by="Alpha")
                self.assertNotIn("unread", self.d)
        old = tell(10000)
        tell(11800)
        self.d["unread"] = dict(by="Alpha", n=2, first=13600., second=15400.)  # that version ended the row and began another
        self.take(old, by="Alpha")
        self.assertEqual(self.d["unread"]["n"], 2)
        self.assertIn("Alpha", self.d["read_by"])

    def test_a_record_of_readers_that_is_damaged_stops_before_any_send(self):
        self.installed()
        for bad in (dict(untested="Alpha"), dict(untested=[""]), dict(unread=[]), dict(unread=dict(by="Alpha", n=0, first=1.0)),
                    dict(unread=dict(by="Alpha", n=2, first=1.0)), dict(unread=dict(by="", n=1, first=1.0)), dict(unread=dict(by="Alpha", n=1))):
            with self.subTest(bad=bad), self.assertRaisesRegex(w.Stop, "invalid-readers"):
                w.validate_patrol(dict(self.d, **bad))
        w.validate_patrol(dict(self.d, untested=["Alpha"], unread=dict(by="Alpha", n=2, first=1.0, second=2.0)))

    def test_the_coordinator_is_told_whom_to_ask_and_only_a_look_puts_that_on_record(self):
        b = self.demo_board()
        b.load.return_value[2]["members"]["Gamma"] = dict(desired="active")
        b.live_states.return_value["Gamma"] = dict(b.live_states.return_value["Beta"], name="Gamma", mail_agent_id=12)
        b.scan_rounds.return_value[1].append(dict(agent="Gamma", turn=False, flags=[], missed=None))
        self.at_work(b, "Gamma")
        b.scan_rounds.return_value[0].append(dict(agent="Gamma", code="compacted", key="Gamma:compacted:123", at=123.25,
                                                  kind="wake", action="your conversation was summarized"))
        folder, board = b.load.return_value[:2]
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.client.send.assert_not_called()  # the coordinator is not woken for it alone
            b.scan_rounds.return_value[0].insert(0, dict(agent="Beta", code="blocked", kind="look", key="Beta:blocked", action="see"))
            w.patrol(b, self.cfg, self.d, self.path, True)
            b.scan_rounds.return_value[0].pop(0)
            batch = self.client.send.call_args.args[1]
            self.assertEqual((batch["target"], batch["counts"], batch["summarized"]), ("Alpha", {"blocked": 1, "compacted": 1}, False))
            b.summaries_told.assert_not_called()  # sent to the coordinator, which has asked nobody yet
            shown = next(one for one in self.take(batch["ref"], by="Alpha")["matters"] if one["code"] == "compacted")
            self.assertEqual(shown["agent"], "Gamma")
            self.assertIn("Gamma's conversation was summarized", shown["action"])
            self.assertIn("ask it to read `orrery-board skill`", shown["action"])
            b.summaries_told.assert_not_called()  # taking writes nothing on a board it has not checked
            b.summaries_told.side_effect = OSError
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(w.emit.call_args.kwargs["summaries_unrecorded"], 1)
            b.summaries_told.side_effect = None
            w.patrol(b, self.cfg, self.d, self.path, True)
            b.summaries_told.assert_called_with(folder, board, {"Gamma": 123.25})
            self.assertEqual(self.client.send.call_count, 1)

    def test_each_post_that_missed_someone_is_followed_by_itself(self):
        """Hidden by a newer one, a post neither starts its wait anew nor comes back as another matter."""
        b = self.demo_board()
        items = b.scan_rounds.return_value[0]

        def missed(*numbers):
            items[:] = [dict(agent="Beta", code="post_missed", kind="wake", key="Beta:post_missed:%d" % n,
                             action="send #%d again to Gamma" % n) for n in numbers]
        told = lambda: [call.args[1]["counts"] for call in self.client.send.call_args_list]

        def taken():  # the coordinator takes each notice up, as it does in seconds (one nobody took would go along once more)
            w.begin(self.d, {k: e for k, e in self.d["events"].items() if e["state"] == "sent"}, "Alpha", now.return_value)
        with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time") as now:
            for t, numbers in ((1000, [500]), (1200, [501, 500]), (1299, [502, 501, 500])):
                now.return_value = t
                missed(*numbers)
                w.patrol(b, self.cfg, self.d, self.path, True)
                self.assertEqual(told(), [])
            first = {e["key"]: (e["id"], e["since"], e["action"]) for e in self.d["events"].values()}
            self.assertEqual({k: v[1:] for k, v in first.items()}, {
                "Beta:post_missed:%d" % n: (since, "send #%d again to Gamma" % n) for n, since in ((500, 1000), (501, 1200), (502, 1299))})
            now.return_value = 1300
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(told(), [{"post_missed": 1}])  # the oldest has lasted
            taken()
            now.return_value = 1600
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(told(), [{"post_missed": 1}, {"post_missed": 2}])
            taken()
            now.return_value = 1700
            missed(502, 500)  # 501 was sent again
            w.patrol(b, self.cfg, self.d, self.path, True)
            now.return_value = 5000
            missed(500)
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual({e["key"]: e["id"] for e in self.d["events"].values()}, {"Beta:post_missed:500": first["Beta:post_missed:500"][0]})
            self.assertEqual(len(told()), 2)
            b.load.return_value[2]["members"]["Beta"]["desired"] = "left"
            missed(502, 500)
            items.clear()
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertFalse(self.d["events"])

    def test_a_small_matter_left_with_the_owner_comes_back_even_when_it_cannot_be_seen_now(self):
        b = self.demo_board()
        for mode in ("active", "shadow"):
            with self.subTest(mode=mode), patch.object(w, "connect", return_value=self.client):
                b.watcher_summary.return_value["mode"] = self.d["mode"] = mode
                b.scan_rounds.return_value[1][1]["compactions_known"] = False  # its record cannot be read now
                self.d["events"] = {w.digest(["Beta:compacted:9", 9.5]): dict(
                    agent="Beta", code="compacted", route="coordinator", key="Beta:compacted:9", stamp=9.5, action="read",
                    id="ab"*8, state="owner", since=10, ref="bw-" + "1"*16, target="Alpha", mid=4)}
                w.patrol(b, self.cfg, self.d, self.path, True)
                self.assertEqual(w.emit.call_args.kwargs["owner"], 0)
                self.assertEqual([e["state"] for e in self.d["events"].values()], ["sent"])

    def test_taking_waits_for_the_look_that_sent_the_notice(self):
        self.installed()
        self.send()
        import fcntl
        with (self.path.parent/"lock").open("a") as lock, patch.object(w, "command") as command:
            fcntl.flock(lock, fcntl.LOCK_EX)
            waits = []
            def tick(seconds):
                waits.append(seconds)
                if len(waits) == 3:
                    fcntl.flock(lock, fcntl.LOCK_UN)
            b = NS(watcher_dir=lambda name: self.path.parent)
            with patch.object(w.time, "sleep", side_effect=tick):
                w.main(b, ["take", "demo", "bw-" + "1"*16, "--by", "Beta"])
            self.assertEqual((len(waits), command.call_count), (3, 1))
            fcntl.flock(lock, fcntl.LOCK_EX)
            with patch.object(w.time, "sleep") as sleep, self.assertRaises(SystemExit):
                w.main(b, ["dismiss", "demo", "ab"*8, "--confirm", "demo"])
            sleep.assert_not_called()  # an operator's command answers at once, as before
            with patch.object(w, "PATIENCE", 0), self.assertRaises(SystemExit):
                w.main(b, ["take", "demo", "bw-" + "1"*16, "--by", "Beta"])
            self.assertEqual(w.emit.call_args.kwargs["reason"], "watcher-busy-retry-later")

    def test_outside_and_quota_groups_keep_individual_ids_and_dismissals(self):
        b = self.demo_board()
        items = b.scan_rounds.return_value[0]
        def observe(numbers, buckets):
            items[:] = [dict(agent="", code="outside", kind="look", action="look", key="outside:group", ids=numbers),
                        dict(agent="", code="quota_low", kind="look", action="look", key="quota:group",
                             provider="codex", buckets=buckets)]
            found, ready, _, retained = w.scan(b, "demo", self.cfg, previous=self.d["events"].values())
            with patch.object(w, "SETTLE", 0):
                return w.advance(self.d, found, ready, self.cfg, 100, retained)
        self.assertEqual(len(observe([11], ["5h"])["Alpha"]), 2)
        initial = {e["key"]: e["id"] for e in self.d["events"].values()}
        for event in self.d["events"].values():
            w.handle_event(NS(action="dismiss", id=event["id"], confirm="demo", board="demo"), self.d, self.path)
        added = observe([12, 11], ["weekly", "5h"])["Alpha"]
        self.assertEqual({self.d["events"][k]["key"] for k in added}, {"outside:12", "quota:codex:weekly"})
        b.handled_outside.return_value = {"12": {"how": "seen"}}
        self.assertFalse(observe([11], ["5h"]))
        self.assertEqual({e["key"]: e["id"] for e in self.d["events"].values()}, initial)
        self.assertTrue(all(e["state"] == "dismissed" for e in self.d["events"].values()))

    def test_unread_compaction_and_quota_stay_open_in_shadow_and_active(self):
        b = self.demo_board()
        b.read_rounds.return_value = dict(quota=True)
        items, rows, live, _, _ = b.scan_rounds.return_value
        provider = dict(provider="codex", status="ok", buckets=[dict(id="5h")])
        b.scan_rounds.return_value = (items, rows, live, True, [provider])
        items.extend([dict(agent="Beta", code="compacted", key="Beta:compacted:123", at=123,
                           kind="wake", action="review"),
                      dict(agent="", code="quota_low", key="quota:codex:5h", provider="codex", buckets=["5h"],
                           kind="look", action="review")])
        self.at_work(b)
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
            ids = {e["id"] for e in self.d["events"].values()}
            self.assertEqual(len(ids), 2)
            original = list(items)
            items.clear()
            rows[1]["compactions_known"] = False
            provider["buckets"] = []
            for mode, status in (("shadow", "unavailable"), ("active", "partial"), ("active", "stale")):
                self.d["mode"], provider["status"] = mode, status
                b.watcher_summary.return_value["mode"] = mode
                w.patrol(b, self.cfg, self.d, self.path, True)
                self.assertEqual({e["id"] for e in self.d["events"].values()}, ids)
            items.extend(original)
            provider.update(status="ok", buckets=[dict(id="5h")])
            rows[1]["compactions_known"] = True
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual({call.args[1]["target"]: call.args[1]["counts"] for call in self.client.send.call_args_list},
                             {"Alpha": {"quota_low": 1}, "Beta": {"compacted": 1}})
            items.clear()
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertFalse(self.d["events"])

    def test_one_health_read_is_shared_with_the_board(self):
        b = self.demo_board()
        w.scan(b, "demo", self.cfg)
        b.dashboard.assert_called_once_with("/api/mail-watcher-health")
        self.assertIs(b.scan_rounds.call_args.kwargs["health"], b.dashboard.return_value)
        self.assertIs(b.scan_rounds.call_args.kwargs["complete"], True)

    def test_only_applied_ticks_record_work_start_times(self):
        b = self.demo_board()
        w.scan(b, "demo")
        self.assertIs(b.scan_rounds.call_args.kwargs["seen"], False)
        with patch.object(w, "connect", return_value=self.client) as connect:
            for mode in ("active", "shadow"):
                self.d["mode"] = b.watcher_summary.return_value["mode"] = mode
                for apply in (False, True):
                    connect.reset_mock()
                    w.patrol(b, self.cfg, self.d, self.path, apply)
                    self.assertEqual(connect.called, apply)
                    self.assertIs(b.scan_rounds.call_args.kwargs["seen"], apply)
                    self.assertIs(b.scan_rounds.call_args.kwargs["record"], False)

    def test_partial_quota_keeps_only_the_missing_buckets(self):
        previous = [dict(agent="", code="quota_low", key="quota:claude:"+bucket) for bucket in ("5h", "7d")]
        for status, degraded in (("partial", False), ("ok", True), ("degraded", False),
                                 ("stale", False), ("unavailable", False)):
            quotas = [dict(provider="claude", status=status, degraded=degraded,
                           buckets=[dict(id="5h", remaining_percent=80)])]
            self.assertEqual(w.unobserved(previous, [], {}, quotas), {"quota:claude:7d"})
        complete = [dict(provider="claude", status="ok", buckets=[dict(id="5h")])]
        self.assertFalse(w.unobserved(previous, [], {}, complete))
        balance = [dict(agent="", code="quota_low", key="quota:dsh:balance")]
        response = dict(provider="dsh", status="partial", buckets=[], balance=dict(is_available=True))
        self.assertFalse(w.unobserved(balance, [], {}, [response]))

    def test_quota_provider_absence_depends_on_usage_and_quota_switch(self):
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        live["Alpha"]["provider"] = "claude"
        live["Beta"]["provider"] = "codex"
        b.read_rounds.return_value["quota"] = True
        b.scan_rounds.return_value = (items, rows, live, True, [dict(provider="claude", status="partial",
                                                                 buckets=[dict(id="5h")])])
        previous = [dict(agent="", code="quota_low", key="quota:"+key)
                    for key in ("claude:7d", "codex:5h", "dsh:balance")]
        def retained():
            return w.scan(b, "demo", self.cfg, previous=previous)[3]
        self.assertEqual(retained(), {"quota:claude:7d", "quota:codex:5h"})
        b.load.return_value[2]["members"]["Beta"]["desired"] = "left"
        self.assertEqual(retained(), {"quota:claude:7d"})
        b.read_rounds.return_value["quota"] = False
        b.scan_rounds.return_value = (items, rows, live, True, None)
        self.assertFalse(retained())

    def test_active_requires_matching_board_mark(self):
        b = self.demo_board()
        for mark in (None, dict(mode="shadow", scope="instance", instance="test"), dict(mode="active", scope="instance", instance="other"),
                     dict(mode="active", scope="instance", instance="test", invalid=True)):
            b.watcher_summary.return_value = mark
            with self.assertRaisesRegex(w.Stop, "watcher-mark-mismatch"):
                w.scan(b, "demo", self.cfg, active=True)
        b.note_runs.assert_not_called()

    def test_mark_blocks_rounds_before_activation_and_rolls_back_on_save_error(self):
        b = self.demo_board()
        self.d.update(mode="shadow", last_ok=time.time(), shadow_ready=True)
        w.save(self.path, self.d)
        b.watcher_summary.return_value["mode"] = "shadow"
        args = NS(to="active", confirm="BlueBell", legacy_off=True)
        writes = []
        def mark(folder, mode, instance):
            writes.append((mode, w.read(self.path)["mode"]))
        b.set_watcher_mark.side_effect = mark
        save = w.save
        def fail_after_replace(path, d):
            save(path, d)
            if d["mode"] == "active":
                raise OSError("directory fsync")
        with patch.object(w, "connect"), patch.object(w, "save", side_effect=fail_after_replace):
            with self.assertRaises(OSError):
                w.mode(b, args, self.cfg, self.d, self.path)
        self.assertEqual(writes, [("active", "shadow"), ("shadow", "shadow")])
        self.assertEqual(w.read(self.path)["mode"], "shadow")
        b.set_watcher_mark.side_effect = PermissionError()
        with patch.object(w, "connect"), self.assertRaisesRegex(w.Stop, "watcher-mark-write-failed-active"):
            w.mode(b, args, self.cfg, self.d, self.path)
        self.assertEqual(w.read(self.path)["mode"], "shadow")

    def test_off_stops_dispatch_even_when_mark_needs_a_retry(self):
        self.installed()
        self.owner.unlink()
        self.local.set_watcher_mark.side_effect = PermissionError()
        with self.assertRaisesRegex(w.Stop, "watcher-mark-write-failed-off"):
            self.command("mode", to="off")
        self.assertEqual(w.read(self.path)["mode"], "off")
        self.assertEqual(w.read(self.path)["switching"]["to"], "off")
        self.local.set_watcher_mark.side_effect = None
        self.command("mode", to="off")
        self.local.set_watcher_mark.assert_called_with(self.local.load.return_value[0], "off", "test")
        self.assertNotIn("switching", w.read(self.path))

    def test_uncertain_rollback_blocks_dispatch_until_an_explicit_repair(self):
        b = self.demo_board()
        self.d.update(mode="shadow", last_ok=time.time(), shadow_ready=True)
        w.save(self.path, self.d)
        b.watcher_summary.return_value["mode"] = "shadow"
        args = NS(to="active", confirm="BlueBell", legacy_off=True)
        original = w.save
        def fail_after_active(path, state):
            if w.read(path)["mode"] == "active":
                raise OSError("rollback failed")
            original(path, state)
            if state["mode"] == "active":
                raise OSError("replace already committed")
        with patch.object(w, "connect"), patch.object(w, "save", side_effect=fail_after_active):
            with self.assertRaisesRegex(w.Stop, "rollback-uncertain"):
                w.mode(b, args, self.cfg, self.d, self.path)
        saved = w.read(self.path)
        self.assertEqual(saved["mode"], "active")
        self.assertEqual(saved["switching"]["from"], "shadow")
        with patch.object(w, "Mail") as mail, self.assertRaisesRegex(w.Stop, "finish-switch"):
            self.command("tick", apply=True)
        mail.assert_not_called()
        self.command("mode", to="off")
        self.assertNotIn("switching", w.read(self.path))

    def test_shadow_tick_does_not_clear_interrupted_switch(self):
        b = self.demo_board()
        b.set_watcher_mark.side_effect = PermissionError()
        with self.assertRaisesRegex(w.Stop, "mark-write-failed-shadow"):
            w.mode(b, NS(to="shadow"), self.cfg, self.d, self.path)
        state = w.read(self.path)
        with self.assertRaisesRegex(w.Stop, "watcher-mark-mismatch"):
            w.patrol(b, self.cfg, state, self.path, True)
        b.watcher_summary.return_value["mode"] = "shadow"
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, state, self.path, True)
        self.assertEqual(w.read(self.path)["switching"]["to"], "shadow")
        b.set_watcher_mark.side_effect = None
        w.command(b, NS(action="mode", board="demo", to="shadow"), self.path.parent, self.path)
        self.assertNotIn("switching", w.read(self.path))

    def test_off_repairs_old_or_wrong_patrol_binding_even_when_already_off(self):
        for mode in ("active", "off"):
            for damage in ({}, {"root": "/other", "instance": "other", "created": "different"},
                           {"root": None, "instance": [], "created": False}):
                self.installed(mode)
                keys = ("root", "created", "instance")
                old = {k: v for k, v in self.d.items() if k not in keys}
                w.save(self.path, dict(old, **damage))
                with patch.object(w, "Mail") as mail:
                    self.command("mode", to="off")
                    mail.assert_not_called()
                saved = w.read(self.path)
                self.assertEqual(saved["mode"], "off")
                self.assertTrue(all(saved[k] == self.cfg[k] for k in keys))
                self.assertNotIn("secret", saved)
                self.local.set_watcher_mark.assert_called_once_with(self.local.load.return_value[0], "off", "test")

    def test_untrusted_owner_cannot_supply_missing_pins_or_prevent_stop(self):
        self.installed()
        self.owner.chmod(0o644)
        del self.d["instance"]
        w.save(self.path, self.d)
        with self.assertRaisesRegex(w.Stop, "watcher-mark-mismatch"):
            self.command("mode", to="off")
        self.assertEqual(w.read(self.path)["mode"], "off")
        self.assertNotIn("instance", w.read(self.path))
        self.local.set_watcher_mark.assert_not_called()

    def persist_uncertain(self):
        ref = self.uncertain()
        event = self.d["events"].pop("x")
        event["stamp"] = w.event_stamp(event, {})
        key = w.key_for(event, {})
        self.d["events"][key] = event
        self.d["pending"][ref]["keys"] = [key]
        w.save(self.path, self.d)
        return ref, key

    def test_guard_reads_only_the_patrol_and_exposes_off_pending(self):
        self.installed("off")
        self.persist_uncertain()
        b = NS(watcher_patrol_summary=Mock(return_value=dict(mode="off", pending=1, owner=1, attention=True)))
        args = NS(board="demo", action="guard", notify=False, sticker=False, sample=False)
        with self.assertRaises(SystemExit) as exit:
            w.check_health(b, args, self.path.parent, self.path)
        self.assertEqual(exit.exception.code, 4)
        b.watcher_patrol_summary.assert_called_once_with("demo")
        self.assertEqual(w.emit.call_args.kwargs["pending"], 1)
        self.assertNotIn("invalid", w.emit.call_args.kwargs)

    def test_local_commands_cannot_settle_or_ack_an_unknown_recipient(self):
        self.installed()
        ref, key = self.persist_uncertain()
        self.owner.unlink()  # the patrol alone must suffice to catch both corruptions
        with patch.object(w, "Mail") as mail:
            for pending in (True, False):
                if pending:
                    self.d["pending"][ref]["target"] = "Stranger"
                else:
                    self.d["pending"][ref]["target"] = "Beta"
                    w.accepted(self.d, ref, 77, time.time())
                    self.d["events"][key]["target"] = "Stranger"
                w.save(self.path, self.d)
                saved = self.path.read_bytes()
                for action in ("resolve", "ack", "dismiss"):
                    with self.subTest(pending=pending, action=action), self.assertRaisesRegex(
                            w.Stop, "unknown-saved-recipient"):
                        self.command(action, id=self.d["events"][key]["id"], by="Stranger", ref=ref,
                                     verdict="delivered", mid=77, confirm="demo")
                    self.assertEqual(self.path.read_bytes(), saved)
            mail.assert_not_called()

    def test_non_target_numbers_must_be_positive_and_unique_in_both_rosters(self):
        b = self.demo_board()
        members = b.load.return_value[2]["members"]
        members["Gamma"] = dict(desired="active")
        live = b.live_states.return_value
        for bad in (True, 0, "11", 11):
            with patch.dict(live, Gamma=dict(live["Beta"], name="Gamma", mail_agent_id=bad)):
                with self.assertRaisesRegex(w.Stop, "dashboard-recipient-id-mismatch"):
                    w.scan(b, "demo", self.cfg, active=True)
        b.note_runs.assert_not_called()
        duplicate = dict(live, Gamma=dict(live["Beta"], name="Gamma"))
        b.live_states.side_effect = [live, duplicate]
        with self.assertRaisesRegex(w.Stop, "dashboard-recipient-id-mismatch"):
            w.scan(b, "demo", self.cfg)
        b.live_states.side_effect = None
        b.live_states.return_value = duplicate
        members["Gamma"]["desired"] = "left"
        w.scan(b, "demo", self.cfg)
        members["Gamma"]["desired"] = "active"
        duplicate["Gamma"]["mail_agent_id"] = None  # a non-target whose number is not listed
        w.scan(b, "demo", self.cfg)

    def test_guard_validates_private_state_without_board_or_mail(self):
        self.installed()
        args = NS(board="demo", action="guard", notify=False, sticker=False, sample=False)
        for change in (dict(timeout=0), dict(history={}), dict(last_attempt=-1), dict(events={"bad": {}}),
                       dict(pending={"broken": {}}), dict(switching={}), dict(targets={"Alpha": False})):
            w.save(self.path, dict(self.d, **change))
            b = NS(watcher_patrol_summary=lambda _: dict(mode="active", attention=False))
            with self.assertRaises(SystemExit) as exit:
                w.check_health(b, args, self.path.parent, self.path)
            self.assertEqual(exit.exception.code, 4)
            self.assertTrue(w.emit.call_args.kwargs.get("invalid"))

    def test_guard_retries_when_patrol_is_replaced_between_summary_and_details(self):
        self.installed()
        ref, _ = self.persist_uncertain()
        pending = w.read(self.path)
        w.save(self.path, dict(pending, pending={}))
        def summarize(name):
            count = len(w.read(self.path)["pending"])
            if not count:
                w.save(self.path, pending)
            return dict(mode="active", attention=bool(count), pending=count)
        b = NS(watcher_patrol_summary=Mock(side_effect=summarize))
        summary, state = w.guard_snapshot(b, "demo", self.path.parent, self.path)
        self.assertEqual(b.watcher_patrol_summary.call_count, 2)
        self.assertTrue(summary["attention"])
        self.assertEqual(summary["pending"], 1)
        self.assertIn(ref, state["pending"])

        def changing(name):
            w.save(self.path, dict(w.read(self.path), attempt=b.watcher_patrol_summary.call_count))
            return dict(mode="active", attention=False)
        b.watcher_patrol_summary = Mock(side_effect=changing)
        summary, state = w.guard_snapshot(b, "demo", self.path.parent, self.path)
        self.assertEqual(b.watcher_patrol_summary.call_count, 3)
        self.assertTrue(summary["invalid"] and summary["attention"])
        self.assertIsNone(state)

    def test_pending_holds_its_own_events_and_diverts_later_ones(self):
        self.installed()
        ref = self.uncertain()
        self.obs["later"] = dict(self.obs["x"], code="log_missing", key="Beta:log_missing:T")
        self.assertFalse(self.go(100))
        self.assertEqual(self.go(160), {"Alpha": ["later"]})
        self.assertEqual(self.d["events"]["x"]["state"], "detected")
        w.save(self.path, self.d)
        self.command("events", history=False)
        batch = w.emit.call_args.kwargs["pending"][0]
        self.assertEqual(batch["ref"], ref)
        self.assertEqual(batch["event_ids"], [self.d["events"]["x"]["id"]])
        self.assertNotIn("keys", batch)
        self.d["pending"][ref]["target"] = "Alpha"
        self.obs["later"]["route"] = "coordinator"
        self.assertFalse(self.go(170))
        self.assertEqual(self.d["events"]["later"]["state"], "owner")

    def test_active_authentication_and_health_precede_run_history(self):
        b = self.demo_board()
        with patch.object(w, "connect", side_effect=w.Stop("different-mail-instance")), self.assertRaises(w.Stop):
            w.patrol(b, self.cfg, self.d, self.path, True)
        b.note_runs.assert_not_called()
        b.dashboard.return_value["status"] = "red"
        with patch.object(w, "connect", return_value=self.client), self.assertRaises(w.Stop):
            w.patrol(b, self.cfg, self.d, self.path, True)
        b.note_runs.assert_not_called()

    def test_edit_after_one_delivery_defers_remaining_recipients(self):
        b = self.demo_board()
        items = b.scan_rounds.return_value[0]
        items.extend([dict(self.obs["x"], action="check", kind="wake"),
                      dict(agent="Beta", code="blocked", action="look", key="Beta:blocked", kind="look")])
        def deliver(cfg, batch):
            b.read_json.side_effect = lambda p, default: {"ack": 1} if p.name == "acks.json" else default
            return 50
        self.client.send.side_effect = deliver
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
            result = w.emit.call_args.kwargs
            self.assertEqual([x["target"] for x in result["sent"]], ["Alpha"])
            self.assertEqual(w.read(self.path)["failures"], 0)
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual([x["target"] for x in w.emit.call_args.kwargs["sent"]], ["Beta"])

    def test_mid_scan_rest_reports_already_sent_mail_and_existing_pending(self):
        b = self.demo_board()
        self.d["targets"]["Gamma"] = self.cfg["targets"]["Gamma"] = 15
        event = dict(self.obs["x"], agent="Gamma", key="Gamma:run_exited", stamp=[None, None, None])
        key = w.key_for(event, {})
        group = w.advance(self.d, {key: event}, {"Gamma"}, self.cfg, time.time())
        batch = w.make_batch(self.d, group["Gamma"], "Gamma", time.time())
        self.d["pending"][batch["ref"]] = batch
        w.save(self.path, self.d)
        items = b.scan_rounds.return_value[0]
        items.extend([dict(agent="Beta", code="run_exited", action="check", kind="wake", key="Beta:run_exited"),
                      dict(agent="Beta", code="blocked", action="look", key="Beta:blocked", kind="look")])
        def close(cfg, batch):
            b.load.return_value[1]["closed"] = dict(why="finished")
            return 51
        self.client.send.side_effect = close
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
        result = w.emit.call_args.kwargs
        self.assertEqual((result["result"], result["uncertain"]), ("resting", 1))
        self.assertEqual([(m["target"], m["message_id"]) for m in result["sent"]], [("Alpha", 51)])
        self.assertEqual(self.client.send.call_count, 1)
        saved = w.read(self.path)
        self.assertIn(batch["ref"], saved["pending"])
        w.validate_patrol(saved)

    def test_paused_member_keeps_dismissal_until_leaving(self):
        b = self.demo_board()
        b.scan_rounds.return_value[0].append(dict(self.obs["x"], action="check", kind="wake"))
        member = b.load.return_value[2]["members"]["Beta"]
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
            event = next(iter(self.d["events"].values()))
            w.handle_event(NS(action="dismiss", id=event["id"], board="demo", confirm="demo"), self.d, self.path)
            for desired in ("paused", "active"):
                member["desired"] = desired
                w.patrol(b, self.cfg, self.d, self.path, True)
                self.assertEqual(list(self.d["events"].values()), [event])
            self.assertEqual(event["state"], "dismissed")
            self.assertEqual(self.client.send.call_count, 1)
            member["desired"] = "left"
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertFalse(self.d["events"])

    def test_shadow_only_resolves_old_events_after_a_complete_scan(self):
        b = self.demo_board()
        self.obs["x"]["route"] = "owner"
        self.go()
        self.d["mode"] = "shadow"
        b.watcher_summary.return_value["mode"] = "shadow"
        b.scan_rounds.return_value[0].append(dict(agent="Alpha", code="blocked", action="look",
                                                 key="Alpha:blocked", kind="look"))
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
        self.client.send.assert_not_called()
        self.assertFalse(self.d["events"])
        self.assertEqual(self.d["history"][-1]["state"], "resolved")

    def test_failed_receipt_save_retains_pending_and_does_not_resend(self):
        b = self.demo_board()
        b.scan_rounds.return_value[0].append(dict(self.obs["x"], action="check", kind="wake"))
        save = w.save

        def fail_on_receipt(path, d):
            if any(e["state"] == "sent" for e in d["events"].values()):
                raise OSError("write failed")
            save(path, d)

        with patch.object(w, "connect", return_value=self.client):
            with patch.object(w, "save", side_effect=fail_on_receipt), self.assertRaises(OSError):
                w.patrol(b, self.cfg, self.d, self.path, True)
            saved = w.read(self.path)
            self.assertEqual(saved["failures"], 1)
            self.assertEqual(len(saved["pending"]), 1)
            w.validate_patrol(saved)
            w.patrol(b, self.cfg, saved, self.path, True)
            self.assertEqual(self.client.send.call_count, 1)
        w.save(self.path, [])
        w.record_failure(self.path, OSError())
        self.assertEqual(w.read(self.path), [])


    # ── a coordinator in a turn ──
    def late(self, t, *who):
        return w.advance(self.d, self.obs, self.ready, self.cfg, t, later=set(who))

    def test_a_coordinator_in_a_turn_is_told_at_the_deadline_not_the_owner(self):
        self.ready.clear()
        self.assertFalse(self.late(100, "Alpha"))
        self.assertEqual(self.late(161, "Alpha"), {"Alpha": ["x"]})
        self.assertEqual(self.d["events"]["x"]["state"], "detected")

    def test_escalation_reaches_a_coordinator_in_a_turn(self):
        self.send()
        self.ready.discard("Alpha")
        self.assertEqual(self.late(161, "Alpha"), {"Alpha": ["x"]})

    def test_unreachable_then_reachable_coordinator_is_told_once(self):
        self.ready.clear()
        self.late(100)
        self.assertFalse(self.late(161))
        self.assertEqual(self.d["events"]["x"]["state"], "owner")
        self.assertEqual(self.late(170, "Alpha"), {"Alpha": ["x"]})  # it answered its prompt: not left with the owner
        with patch.object(w.time, "time", return_value=170):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", ["x"])
        self.assertEqual(self.d["events"]["x"]["state"], "escalated")
        self.assertFalse(self.late(200, "Alpha"))
        self.assertFalse(self.late(231, "Alpha"))
        self.assertEqual(self.d["events"]["x"]["state"], "owner")
        self.ready.add("Alpha")
        self.assertFalse(self.late(400, "Alpha"))  # it has had this one: the owner's now
        self.assertEqual(self.client.send.call_count, 1)

    def test_a_late_notice_of_unknown_outcome_can_be_read_and_settled(self):
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        items.append(dict(agent="Beta", code="blocked", kind="look", action="look", key="Beta:blocked"))
        live["Alpha"]["act_state"] = "ask"

        def tick():
            with patch.object(w, "connect", return_value=self.client):
                w.patrol(b, self.cfg, self.d, self.path, True)
        for verdict, state in (("delivered", "escalated"), ("not-delivered", "owner")):
            self.d.update(events={}, pending={}, history=[])
            tick()
            next(iter(self.d["events"].values()))["since"] -= self.d["timeout"] + 1
            tick()
            self.assertEqual(next(iter(self.d["events"].values()))["state"], "owner")
            live["Alpha"]["act_state"] = "wait"
            self.client.send.side_effect = TimeoutError
            with self.assertRaisesRegex(w.Stop, "uncertain-delivery"):
                tick()
            self.client.send.side_effect = None
            saved = w.read(self.path)  # as after a crash there: nothing but the record
            w.validate_patrol(saved)
            ref = next(iter(saved["pending"]))
            self.d.clear()
            self.d.update(saved)
            sent = self.client.send.call_count
            tick()  # held, not sent again, while the outcome is unknown
            self.assertEqual(self.client.send.call_count, sent)
            w.resolve(NS(ref=ref, verdict=verdict, mid=77), self.d, self.path)
            event = next(iter(self.d["events"].values()))
            self.assertEqual((event["state"], self.d["pending"]), (state, {}))
            tick()
            self.assertEqual(self.client.send.call_count, sent + (verdict == "not-delivered"))
            self.assertEqual(event["target"], "Alpha")
            live["Alpha"]["act_state"] = "ask"
        event.update(state="owner", route="owner")
        batch = w.make_batch(self.d, list(self.d["events"]), "Alpha", time.time())
        self.d["pending"] = {batch["ref"]: batch}
        with self.assertRaisesRegex(w.Stop, "invalid-pending"):  # what only a person can do is never on its way
            w.validate_patrol(self.d)

    def test_what_only_a_person_can_do_stays_with_the_owner(self):
        self.obs["x"].update(route="owner", code="on_prompt", key="Beta:on_prompt")
        self.assertFalse(self.late(100, "Alpha"))
        self.assertFalse(self.late(500, "Alpha"))
        self.assertEqual(self.d["events"]["x"]["state"], "owner")

    def test_uncertain_delivery_to_the_coordinator_still_blocks_it_in_a_turn(self):
        self.cfg["targets"].pop("Beta")
        self.go()
        self.client.send.side_effect = TimeoutError
        with patch.object(w.time, "time", return_value=100), self.assertRaises(w.Stop):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", ["x"])
        self.obs["y"] = dict(self.obs["x"], code="log_missing", key="Beta:log_missing")
        self.late(110, "Alpha")
        self.assertFalse(self.late(171, "Alpha"))
        self.assertEqual(self.d["events"]["y"]["state"], "owner")

    def test_only_one_whose_turn_is_all_that_is_in_the_way_counts_as_later(self):
        b = self.demo_board()
        rows, live = b.scan_rounds.return_value[1], b.live_states.return_value

        def later():
            found = set()
            ready = w.scan(b, "demo", self.cfg, later=found)[1]
            return found, ready
        self.assertEqual(later()[0], set())
        for row, who in zip(rows, ("Alpha", "Beta")):
            live[who]["act_state"], row["turn"] = "work", True
        self.assertEqual(later(), ({"Alpha", "Beta"}, set()))
        for row, who, other in zip(rows, ("Alpha", "Beta"), ("Beta", "Alpha")):
            for change in (dict(act_state="ask"), dict(running=False), dict(mail_linked=False), dict(retired=True),
                           dict(provider_stall={"kind": "limit"}), dict(observation={"state": "unknown"})):
                with patch.dict(live[who], change):
                    self.assertEqual(later()[0], {other})
            with patch.dict(b.load.return_value[2]["members"][who], wake="bcc-only"):
                self.assertEqual(later()[0], {other})
            with patch.dict(b.dashboard.return_value, stuck_recipients=[who]):
                self.assertEqual(later()[0], {other})
            with patch.dict(row, flags=[dict(code="mail_blocked")]):
                self.assertEqual(later()[0], {other})

    def test_patrol_sends_to_the_coordinator_in_a_turn_past_the_deadline(self):
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        items.append(dict(agent="Beta", code="blocked", kind="look", action="look", key="Beta:blocked"))
        live["Alpha"]["act_state"], rows[0]["turn"] = "work", True
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.client.send.assert_not_called()
            event = next(iter(self.d["events"].values()))
            event["since"] -= self.d["timeout"] + 1
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(self.client.send.call_args.args[1]["target"], "Alpha")
            self.assertEqual((event["state"], event["target"]), ("sent", "Alpha"))
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(self.client.send.call_count, 1)

    # ── a shadow that can be judged ──
    def shadow(self):
        b = self.demo_board()
        self.d["mode"] = "shadow"
        b.watcher_summary.return_value["mode"] = "shadow"
        return b, b.scan_rounds.return_value[0]

    def test_shadow_rehearses_what_active_would_send_and_sends_nothing(self):
        b, items = self.shadow()
        items.extend([dict(agent="Beta", code="run_exited", kind="wake", action="result", key="Beta:run_exited"),
                      dict(agent="Beta", code="on_prompt", kind="owner", action="look", key="Beta:on_prompt")])
        with patch.object(w, "connect", return_value=self.client):
            def tick():
                w.patrol(b, self.cfg, self.d, self.path, True)
                return w.emit.call_args.kwargs
            first = tick()
            self.assertEqual(first["marks"], [dict(agent="Beta", code="on_prompt", route="owner"),
                                              dict(agent="Beta", code="run_exited", route="direct")])
            self.assertEqual(first["would_send"], [dict(target="Beta", counts={"run_exited": 1})])
            self.assertEqual((first["would_owner"], first["sent"], first["owner"]), (1, [], 0))
            self.assertIsNotNone(w.datetime.fromisoformat(first["at"]).tzinfo)
            self.assertEqual(tick()["would_send"], [])  # told once, as in active
            self.assertFalse(self.d["events"])
            self.assertFalse(self.d["history"])
            saved = w.read(self.path)
            w.validate_patrol(saved)
            for event in self.d["trial"]["events"].values():
                event["since"] -= self.d["timeout"] + 1
            self.assertEqual(tick()["would_send"], [dict(target="Alpha", counts={"run_exited": 1})])
            items.clear()
            self.assertEqual(tick()["would_owner"], 0)
        history = self.d["trial"]["history"]
        self.assertEqual([(h["code"], h["state"], h["target"]) for h in history if h["code"] == "run_exited"],
                         [("run_exited", "detected", None), ("run_exited", "sent", "Beta"),
                          ("run_exited", "escalated", "Alpha"), ("run_exited", "resolved", "Alpha")])
        self.client.send.assert_not_called()

    def test_a_damaged_rehearsal_starts_again_and_a_switch_ends_it(self):
        b, items = self.shadow()
        items.append(dict(agent="Beta", code="blocked", kind="look", action="look", key="Beta:blocked"))
        with patch.object(w, "connect", return_value=self.client):
            for broken in ("text", dict(events={"x": {}}, history=[]), dict(events={}), dict(events=[], history=[])):
                self.d["trial"] = broken
                w.patrol(b, self.cfg, self.d, self.path, True)
                self.assertEqual(w.emit.call_args.kwargs["would_send"], [dict(target="Alpha", counts={"blocked": 1})])
                self.assertEqual(self.d["failures"], 0)
            w.mode(b, NS(to="off"), self.cfg, self.d, self.path)
            self.assertIn("trial", w.read(self.path))  # still there to be read
            w.mode(b, NS(to="shadow"), self.cfg, w.read(self.path), self.path)
            self.assertNotIn("trial", w.read(self.path))
            w.patrol(b, self.cfg, w.read(self.path), self.path, True)
            w.mode(b, NS(to="active", confirm="BlueBell", legacy_off=True), self.cfg, w.read(self.path), self.path)
            self.assertNotIn("trial", w.read(self.path))

    def test_shadow_starts_from_real_notices_acknowledgements_and_dismissals(self):
        for state, elapsed, target in (("sent", 61, "Alpha"), ("acknowledged", 61, None),
                                       ("acknowledged", 121, "Alpha"), ("dismissed", 121, None)):
            with self.subTest(state=state, elapsed=elapsed):
                b, items = self.shadow()
                self.d.pop("trial", None)
                self.d.update(events={}, history=[])
                items.append(dict(self.obs["x"], kind="wake"))
                found, ready, _, _ = w.scan(b, "demo", self.cfg)
                keys = w.advance(self.d, found, ready, self.cfg, 100)["Beta"]
                batch = w.make_batch(self.d, keys, "Beta", 100)
                self.d["pending"][batch["ref"]] = batch
                w.accepted(self.d, batch["ref"], 73, 100)
                event = self.d["events"][keys[0]]
                if state != "sent":
                    w.record(self.d, event, state, 100)
                w.save(self.path, self.d)
                original = w.read(self.path)
                with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time", return_value=100+elapsed):
                    w.patrol(b, self.cfg, self.d, self.path, True)
                saved = w.read(self.path)
                for field in ("events", "pending", "history"):
                    self.assertEqual(saved[field], original[field])
                self.assertEqual([s["target"] for s in w.emit.call_args.kwargs["would_send"]], [target] if target else [])
                trial = saved["trial"]["events"][keys[0]]
                self.assertEqual(trial["state"], "escalated" if target else state)
                self.assertNotEqual(trial["id"], event["id"])
                self.assertFalse({"ref", "mid"} & trial.keys())
                with self.assertRaisesRegex(w.Stop, "event-not-found"):
                    w.handle_event(NS(action="dismiss", id=trial["id"], confirm="demo", board="demo"), self.d, self.path)
                self.client.send.assert_not_called()

    def test_shadow_honors_real_pending_and_its_subsequent_resolution(self):
        b, items = self.shadow()
        ref, key = self.persist_uncertain()
        items.extend([dict(self.obs["x"], kind="wake"), dict(self.obs["x"], code="log_missing",
                                                             key="Beta:log_missing", kind="wake")])
        with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time", return_value=110):
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(w.emit.call_args.kwargs["would_send"], [])
            self.assertIn(ref, self.d["pending"])
            self.assertEqual(self.d["events"][key]["state"], "detected")
            w.resolve(NS(ref=ref, verdict="delivered", mid=77), self.d, self.path)
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(w.emit.call_args.kwargs["would_send"], [dict(target="Beta", counts={"log_missing": 1})])
            self.assertEqual(self.d["events"][key]["state"], "sent")
            self.assertEqual(len(self.d["events"]), 1)
            self.assertEqual(self.client.send.call_count, 1)  # only the original timed-out attempt

    def test_manual_ack_and_dismiss_in_shadow_affect_only_the_matching_rehearsal(self):
        b, items = self.shadow()
        items.append(dict(self.obs["x"], kind="wake"))
        found, ready, _, _ = w.scan(b, "demo", self.cfg)
        keys = w.advance(self.d, found, ready, self.cfg, 100)["Beta"]
        batch = w.make_batch(self.d, keys, "Beta", 100)
        self.d["pending"][batch["ref"]] = batch
        w.accepted(self.d, batch["ref"], 77, 100)
        e = self.d["events"][keys[0]]
        with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time", return_value=161):
            w.patrol(b, self.cfg, self.d, self.path, True)
            trial = self.d["trial"]["events"]
            trial_id = trial[keys[0]]["id"]
            self.assertEqual((trial[keys[0]]["target"], e["target"]), ("Alpha", "Beta"))
            self.assertNotIn("mid", trial[keys[0]])
            told = lambda: [(x["state"], x["target"], x.get("manual")) for x in self.d["trial"]["history"] if x["id"] == trial_id]
            self.assertEqual(told()[-1], ("escalated", "Alpha", None))
            w.handle_event(NS(action="ack", ref=e["ref"], by="Beta", id=e["id"]), self.d, self.path)
            self.assertEqual(trial[keys[0]]["state"], "acknowledged")
            self.assertEqual(told()[-1], ("acknowledged", "Beta", "ack"))  # the history ends where the state is
            w.handle_event(NS(action="dismiss", confirm="demo", board="demo", id=e["id"]), self.d, self.path)
            self.assertEqual(trial[keys[0]]["state"], "dismissed")
            self.assertEqual((told()[-1], self.d["trial"]["history"][-1]["at"]), (("dismissed", "Beta", "dismiss"), 161))
            self.assertFalse(any(x.get("ref") or x.get("mid") for x in self.d["trial"]["history"]))
            self.assertIsNot(trial[keys[0]], e)
            self.assertEqual(trial[keys[0]]["id"], trial_id)
            self.assertNotEqual(trial_id, e["id"])
        self.client.send.assert_not_called()

    def test_events_shows_the_rehearsal_of_a_shadow(self):
        self.installed("shadow")
        event = dict(self.obs["x"], id="1"*16, state="sent", target="Beta", since=time.time()-5, stamp=[None, None, None])
        self.d.update(mode="shadow", trial=dict(events={w.key_for(event, {}): event}, history=[dict(id="1"*16, state="sent")]))
        w.save(self.path, self.d)
        for history in (False, True):
            self.command("events", history=history)
            shown = w.emit.call_args.kwargs
            self.assertEqual(shown["events"], [])
            self.assertEqual([e["target"] for e in shown["rehearsal"]["events"]], ["Beta"])
            self.assertEqual(len(shown["rehearsal"]["history"]), int(history))

    # ── a board at rest ──
    def test_a_closed_or_stopped_board_rests_without_a_failure(self):
        for closed in (True, False):
            for mode in ("shadow", "active"):
                b = self.demo_board()
                b.watcher_summary.return_value["mode"] = mode
                self.d.update(mode=mode, failures=3, error="old", last_ok=None, shadow_ready=True)
                if closed:
                    b.load.return_value[1]["closed"] = {"at": "now"}
                else:
                    b.read_rounds.return_value = dict(stopped=True)
                w.save(self.path, self.d)
                before = self.path.read_bytes()
                with patch.object(w, "connect", return_value=self.client) as connect:
                    w.patrol(b, self.cfg, self.d, self.path, False)
                    self.assertEqual(w.emit.call_args.kwargs["result"], "resting")
                    self.assertEqual(self.path.read_bytes(), before)
                    w.patrol(b, self.cfg, self.d, self.path, True)
                    saved = w.read(self.path)
                    self.assertEqual((saved["failures"], saved["error"], saved["shadow_ready"]), (0, None, False))
                    self.assertEqual(saved["resting"], "board-closed-or-rounds-stopped")
                    connect.assert_not_called()
                    b.note_runs.assert_not_called()
                    self.assertEqual((w.emit.call_args.kwargs["sent"], w.emit.call_args.kwargs["uncertain"]), ([], 0))
                    self.assertAlmostEqual(saved["last_ok"], time.time(), delta=5)
                    w.validate_patrol(saved)
                    b.load.return_value[1].pop("closed", None)
                    b.read_rounds.return_value = {}
                    w.patrol(b, self.cfg, self.d, self.path, True)
                    connect.assert_called_once()
                    self.assertNotIn("resting", w.read(self.path))
                    self.assertEqual(w.emit.call_args.kwargs["result"], mode)
        b.load.return_value[1]["closed"] = {"at": "now"}
        with self.assertRaisesRegex(w.Stop, "board-closed-or-rounds-stopped"):  # nothing is switched on there
            w.mode(b, NS(to="shadow"), self.cfg, dict(self.d, mode="off"), self.path)

    def test_failed_first_scan_after_rest_exposes_alerts_and_keeps_pending(self):
        for mode in ("active", "shadow"):
            b = self.demo_board()
            self.d.update(mode=mode, resting="board-closed-or-rounds-stopped", events={}, pending={})
            b.watcher_summary.return_value["mode"] = mode
            ref, _ = self.persist_uncertain()
            before = self.path.read_bytes()
            b.dashboard_instance.return_value = (None, None)
            with patch.object(w, "connect", return_value=self.client):
                with self.assertRaisesRegex(w.Stop, "dashboard-scope-unavailable"):
                    w.patrol(b, self.cfg, w.read(self.path), self.path, False)
                self.assertEqual(self.path.read_bytes(), before)
                with self.assertRaisesRegex(w.Stop, "dashboard-scope-unavailable"):
                    w.patrol(b, self.cfg, w.read(self.path), self.path, True)
            saved = w.read(self.path)
            self.assertNotIn("resting", saved)
            self.assertEqual(saved["failures"], 1)
            self.assertIn(ref, saved["pending"])
            w.validate_patrol(saved)

    # ── the owner's sticker ──
    def guard(self, *events, now=1_000_000.0, hour=12, quiet="0-7", notify=True, sample=False, **summary):
        self.d.update(mode="active", changed=now-100, last_ok=now-50, pending={}, events={})
        for number, (code, agent) in enumerate(events):
            event = dict(agent=agent, code=code, route="owner", key="%s:%s" % (agent, code) if agent else "outside:%d" % number,
                         stamp=None, action="look", id=("%s%s" % (code, agent)).encode().hex()[:16].ljust(16, "0"), state="owner",
                         since=now-10+number)
            self.d["events"][w.digest([event["key"], None])] = event
        w.save(self.path, self.d)
        found = dict(dict(mode="active", switching=False, clock=False, overdue=False, pending=0, failures=0, error=None,
                          resting=False, attention=bool(events)), **summary)
        found["attention"] = found["attention"] or bool(found["failures"] or found["overdue"] or found["pending"])
        b = NS(watcher_patrol_summary=lambda _: found)
        args = NS(board="demo", action="guard", notify=notify, sticker=True, sample=sample, quiet=quiet)
        clock = time.struct_time((2026, 12, 22, hour, 0, 0, 1, 356, 0))
        with patch.object(w, "Mail", return_value=self.mail), patch.object(w, "notify") as local, \
                patch.object(w.sys, "platform", "darwin"), patch.object(w.time, "time", return_value=now), \
                patch.object(w.time, "localtime", return_value=clock):
            try:
                w.check_health(b, args, self.path.parent, self.path)
                code = 0
            except SystemExit as exit:
                code = exit.code
        self.assertEqual(code, 4 if found["attention"] and not sample else 0)
        return local.called, w.emit.call_args.kwargs

    def stickers(self):
        """The real Mail class with a pretended server: it keeps each request once, as the ledger does."""
        self.installed("active")
        self.mail, self.ledger, self.asked, self.answers, self.read = w.Mail(1), {}, [], [], []

        def call(tool, **args):
            if tool == "health_check":
                return dict(status="ok", scope_mode="instance", server_instance_id="test")
            if tool == "fetch_inbox":  # what was typed on a sticker comes back as mail to its sender
                self.assertEqual(args["agent_name"], "BlueBell")
                return dict(result=[dict(id=n, **{"from": who}, subject=subject) for n, who, subject in self.answers])
            if tool == "mark_message_read":
                self.read.append(args["message_id"])
                return dict(read=True)
            self.assertEqual(tool, "send_sticker")
            self.assertEqual((args["sender_name"], args["sender_token"]), ("BlueBell", self.cfg["secret"]))
            key, words = args["request_id"], (args["question"], args["detail"])
            self.asked.append((key, args["close"]))
            self.assertTrue(w.matches("[A-Za-z0-9_-]{1,48}", key) and len(words[0]) <= 120 and len(words[1]) <= 240)
            self.assertFalse(any(c < " " for c in "".join(words)))
            if args["close"]:
                if key not in self.ledger:
                    return dict(status="not_found")
                if self.ledger[key]["state"] == "pending":
                    self.ledger[key]["state"] = "dismissed"
                return dict(status="closed", state=self.ledger[key]["state"])
            if key in self.ledger:
                self.assertEqual(self.ledger[key]["words"], words)
                return dict(status=self.ledger[key]["state"])
            self.ledger[key] = dict(words=words, state="pending")
            return dict(status="shown", stored=True)  # the normal path confirms display, not only storage
        self.mail.call = Mock(side_effect=call)
        return self.path.with_name("guard-sticker.json")

    def shown(self):
        return [item["words"][0] for item in self.ledger.values() if item["state"] == "pending"]

    def test_one_sticker_tells_each_matter_once_and_goes_when_it_is_over(self):
        file = self.stickers()
        prompt, stopped = ("on_prompt", "Beta"), ("not_running", "Alpha")
        self.assertEqual(self.guard()[0], False)
        self.mail.call.assert_not_called()  # nothing to say: Mail is left alone
        local, shown = self.guard(prompt)
        self.assertFalse(local)
        self.assertNotIn("sticker_failed", shown)
        self.assertEqual(self.shown(), ["掲示板 demo：Beta が画面で答えを待っています"])
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        for _ in range(3):
            self.assertFalse(self.guard(prompt)[0])
        self.assertEqual(len(self.ledger), 1)
        self.guard(prompt, stopped)
        self.assertEqual(self.shown(), ["掲示板 demo：Beta が画面で答えを待っています（ほか 1 件）"])
        self.assertEqual(len(self.ledger), 2)
        self.guard(stopped)  # one of the two is over: what is up still says the other
        self.assertEqual(len(self.ledger), 2)
        self.assertEqual(len(w.read(file)["note"]["keys"]), 1)
        self.guard()
        self.assertEqual(self.shown(), [])
        self.assertFalse(file.exists())
        self.guard(prompt)  # the same matter anew is a new sticker
        self.assertEqual((len(self.ledger), len(self.shown())), (3, 1))

    def test_a_sticker_the_owner_put_away_is_not_put_up_again(self):
        self.stickers()
        for answer in ("dismissed", "replied"):
            self.ledger.clear()
            self.guard(("on_prompt", "Beta"))
            key, item = next(iter(self.ledger.items()))
            item["state"] = answer
            self.answers = [(31, "BlueBell", "Sticker reply · " + key), (32, "BlueBell", "something else"), (33, "Alpha", "about " + key)]
            for _ in range(2):
                self.assertFalse(self.guard(("on_prompt", "Beta"))[0])  # nor said again on this Mac
            self.assertEqual(len(self.ledger), 1)
            asked = len(self.asked)
            self.guard(("on_prompt", "Beta"))
            self.assertEqual(len(self.asked), asked)
            self.assertEqual(self.read, [31] if answer == "replied" else [])  # an answer nobody reads is no notice left standing
            self.guard(("on_prompt", "Beta"), ("stalled", "Alpha"))
            self.assertEqual(len(self.shown()), 1)
            self.guard()

    def test_a_sticker_lends_the_phone_its_senders_credential(self):
        self.stickers()
        root, key = self.path.parent, self.runtime.resolve()/"agent_token_BlueBell"
        record, here = root/"phone-key.json", lambda: sorted(path.name for path in self.runtime.iterdir())
        self.assertEqual(w.phone_state(self.cfg), "not-yet")
        self.guard()  # nothing to say: nothing is lent
        self.assertFalse(key.exists() or record.exists())
        self.guard(("on_prompt", "Beta"))
        self.assertEqual((key.read_text(), key.stat().st_mode & 0o777, key.stat().st_nlink), (self.cfg["secret"], 0o600, 1))
        self.assertEqual((here(), w.read(record)["path"]), ([key.name], str(key)))
        self.assertNotIn(self.cfg["secret"], record.read_text())
        self.assertEqual((w.phone_state(self.cfg), w.lend(root, self.cfg)), ("ready", "ready"))
        key.unlink()  # cleared away by somebody: the sticker that is up brings it back
        self.guard(("on_prompt", "Beta"))
        self.assertEqual(w.phone_state(self.cfg), "ready")
        key.chmod(0o644)
        self.assertEqual((w.lend(root, self.cfg), key.stat().st_mode & 0o777), ("ready", 0o600))

        # Cut short in the middle: what it left goes with the next one.
        for made in (False, True):
            key.unlink()
            half = w.half_made(key)
            half.write_text(self.cfg["secret"])
            if made:
                os.link(half, key)
            self.assertEqual((w.lend(root, self.cfg), here(), key.stat().st_nlink), ("ready", [key.name], 1))
        # ORRERY's folder is another one now: none is left in the one before.
        other = root/"another-runtime"
        other.mkdir(mode=0o700)
        with patch.dict(os.environ, AGENTSTACK_RUNTIME_DIR=str(other)):
            self.assertEqual((w.lend(root, self.cfg), here()), ("ready", []))
            self.assertEqual([path.name for path in other.iterdir()], [key.name])
        self.assertIsNone(w.take_home(root, self.cfg))  # wherever it was put
        self.assertEqual((list(other.iterdir()), record.exists()), ([], False))

        key.write_text("somebody else's")  # never written over, and never taken away
        self.assertEqual((w.lend(root, self.cfg), w.take_home(root, self.cfg), key.read_text()),
                         ("another-credential-there", None, "somebody else's"))
        key.unlink()
        key.symlink_to(self.owner)
        self.assertNotIn(w.lend(root, self.cfg), ("ready", "not-yet"))
        self.assertTrue(key.is_symlink())
        key.unlink()
        self.runtime.chmod(0o777)
        self.assertEqual(w.lend(root, self.cfg), "unsafe-runtime-folder")
        self.runtime.chmod(0o700)
        with patch.dict(os.environ, AGENTSTACK_RUNTIME_DIR=str(self.runtime/"nowhere")):
            self.assertEqual(w.lend(root, self.cfg), "no-runtime-folder")
            self.assertFalse(self.guard(("on_prompt", "Beta"))[0])  # a sticker does not depend on it
        with patch.object(w.os, "link", side_effect=PermissionError(1, "no")):
            self.assertEqual(w.lend(root, self.cfg), "PermissionError")
        self.assertIsNone(w.take_home(root, self.cfg))
        self.assertEqual(here(), [])  # nothing half-made is left

    def test_the_senders_credential_is_looked_for_where_orrery_keeps_it(self):
        for folder in ("", "~/.agentstack/runtime"):
            with patch.dict(os.environ, AGENTSTACK_RUNTIME_DIR=folder, HOME="/nobody"):
                self.assertEqual(w.phone_key("DemoWatcher"), Path("/nobody/.agentstack/runtime/agent_token_DemoWatcher"))
        b = NS(AGENT=w.AGENT)
        self.assertEqual(w.watcher_name(b, self.client, "demo", {}, set()), "DemoWatcher")
        (self.runtime/"agent_token_DemoWatcher").write_text("left by another")
        self.assertEqual(w.watcher_name(b, self.client, "demo", {}, set()), "DemoWatcher2")

    def test_unconfirmed_display_falls_back_until_shown_and_pending_cannot_undo_it(self):
        file = self.stickers()
        serve = self.mail.call.side_effect
        results = iter(("helper_unavailable", "pending", "shown", "pending"))
        def display(tool, **args):
            r = serve(tool, **args)
            if tool == "send_sticker":
                r["status"] = next(results)
            return r
        self.mail.call.side_effect = display
        for shown in (False, False, True, True):
            local, summary = self.guard(("stalled", "Alpha"))
            self.assertEqual(local, not shown)
            self.assertNotIn("sticker_failed", summary)
            note = w.read(file)["note"]
            self.assertTrue(note["stored"])
            self.assertIs(note["shown"], shown)
        self.assertEqual(len(self.ledger), 1)

    def test_seen_sticker_needs_no_mail_and_a_new_outage_is_a_new_matter(self):
        file = self.stickers()
        prompt = ("on_prompt", "Beta")
        self.guard(prompt, failures=2, error="first")
        key = w.read(file)["note"]["request"]
        self.ledger[key]["state"] = "dismissed"
        self.guard(prompt, failures=2)
        with patch.object(self.mail, "check_instance", side_effect=TimeoutError()) as check:
            for failures in (2, 0, 1):
                local, summary = self.guard(prompt, failures=failures)
                self.assertFalse(local)
                self.assertNotIn("sticker_failed", summary)
            check.assert_not_called()
        self.assertNotIn("failures", w.read(file)["seen"])
        self.guard(prompt, failures=2, error="again")
        self.assertNotEqual(w.read(file)["note"]["request"], key)
        self.assertIn("failures", w.read(file)["note"]["keys"])
        self.assertEqual(len(self.shown()), 1)

    def test_lost_first_response_with_resolved_matter_closes_before_a_fresh_request(self):
        for arrived in (False, True):
            file = self.stickers()
            serve = self.mail.call.side_effect
            def timeout(tool, **args):
                if tool != "send_sticker":
                    return serve(tool, **args)
                if arrived:
                    serve(tool, **args)
                raise TimeoutError()
            self.mail.call.side_effect = timeout
            prompt, stopped = ("on_prompt", "Beta"), ("not_running", "Alpha")
            self.assertTrue(self.guard(prompt, stopped)[0])
            old = w.read(file)["note"]
            self.assertFalse(old["stored"])
            self.mail.call.side_effect = serve
            self.asked.clear()
            self.guard(stopped)
            new = w.read(file)["note"]
            self.assertNotEqual(old["request"], new["request"])
            self.assertEqual(self.asked, [(old["request"], True), (new["request"], False)])
            self.assertNotIn("Beta", new["question"] + new["detail"])
            self.assertEqual(self.shown(), [new["question"]])
            self.guard()

    def test_a_sticker_on_the_screen_needs_no_second_word_while_mail_is_away(self):
        file = self.stickers()
        prompt, stopped = ("on_prompt", "Beta"), ("not_running", "Alpha")
        self.assertFalse(self.guard(prompt)[0])
        kept = file.read_bytes()
        serve = self.mail.call.side_effect
        self.mail.call.side_effect = TimeoutError()
        local, summary = self.guard(prompt)  # asked only whether it was put away
        self.assertFalse(local)
        self.assertNotIn("sticker_failed", summary)
        self.assertEqual(file.read_bytes(), kept)
        local, summary = self.guard(prompt, stopped)  # something new has to reach the owner some way
        self.assertTrue(local)
        self.assertEqual(summary["sticker_failed"], "TimeoutError")
        self.mail.call.side_effect = serve
        self.assertFalse(self.guard(prompt, stopped)[0])
        self.assertEqual(len(self.shown()), 1)

    def test_a_matter_come_again_before_its_sticker_could_go_is_told_as_new(self):
        file = self.stickers()
        serve = self.mail.call.side_effect
        self.assertFalse(self.guard(failures=2, error="the dashboard")[0])
        old = w.read(file)["note"]["request"]
        self.mail.call.side_effect = TimeoutError()
        for failures in (0, 1):  # over, and Mail does not answer: it stays up, but it is not what the owner knows of now
            local, summary = self.guard(failures=failures)  # nor does a single failed look ring because of it
            self.assertFalse(local)
            self.assertEqual(summary["sticker_failed"], "TimeoutError")
            self.assertEqual([one["request"] for one in w.read(file)["back"]], [old])
            self.assertIsNone(w.read(file)["note"])
        self.assertTrue(self.guard(failures=2, error="Mail itself")[0])  # this Mac says it meanwhile
        self.ledger[old]["state"] = "dismissed"
        self.mail.call.side_effect = serve
        self.assertFalse(self.guard(failures=2, error="Mail itself")[0])
        memo = w.read(file)
        self.assertEqual((memo["back"], memo["note"]["shown"]), ([], True))
        self.assertIn("Mail itself", self.shown()[0])
        self.assertEqual(len(self.shown()), 1)

        # One that cannot be taken back holds back no new one, and is tried again.
        stuck = memo["note"]["request"]

        def refuse(tool, **args):
            if tool == "send_sticker" and args["close"] and args["request_id"] == stuck:
                return dict(status="conflict")
            return serve(tool, **args)
        self.mail.call.side_effect = refuse
        local, summary = self.guard(("on_prompt", "Beta"))
        self.assertFalse(local)
        self.assertNotIn("sticker_failed", summary)
        self.assertEqual([one["request"] for one in w.read(file)["back"]], [stuck])
        self.assertEqual(len(self.shown()), 2)
        self.assertFalse(self.guard(("on_prompt", "Beta"))[0])  # the owner has all there is: an old one is no news
        self.mail.call.side_effect = serve
        self.guard(("on_prompt", "Beta"))
        self.assertEqual((w.read(file)["back"], len(self.shown())), ([], 1))
        self.guard()
        self.assertFalse(self.shown() or file.exists())

    def test_a_new_matter_that_passes_while_mail_is_away_leaves_the_rest_as_told(self):
        file = self.stickers()
        prompt = ("on_prompt", "Beta")
        self.guard(prompt)
        up = w.read(file)["note"]
        serve = self.mail.call.side_effect
        self.mail.call.side_effect = TimeoutError()
        self.assertTrue(self.guard(prompt, failures=2)[0])  # it has to reach the owner some way
        self.assertEqual((w.read(file)["note"], w.read(file)["back"]), (up, []))  # what is up stands until another can replace it
        self.ledger[up["request"]]["state"] = "dismissed"
        self.mail.call.side_effect = serve
        self.assertFalse(self.guard(prompt)[0])  # over by itself: the owner has put away all there is
        self.assertEqual((len(self.ledger), w.read(file)["note"], w.read(file)["seen"]), (1, None, up["keys"]))

    def test_a_new_sticker_mail_refused_does_not_undo_what_was_put_away(self):
        file = self.stickers()
        prompt, stopped = ("on_prompt", "Beta"), ("not_running", "Alpha")
        self.guard(prompt)
        self.ledger[w.read(file)["note"]["request"]]["state"] = "dismissed"
        self.guard(prompt)
        seen = w.read(file)["seen"]
        serve = self.mail.call.side_effect

        def refuse(tool, **args):
            asks = tool == "send_sticker" and not args["close"] and args["request_id"] not in self.ledger
            return dict(status="rate_limited", stored=False) if asks else serve(tool, **args)
        self.mail.call.side_effect = refuse
        local, summary = self.guard(prompt, stopped)
        self.assertTrue(local)
        self.assertEqual((summary["sticker_failed"], w.read(file)["seen"]), ("sticker-rate_limited", seen))
        self.mail.call.side_effect = serve
        self.assertFalse(self.guard(prompt)[0])  # the new matter is over: the other was put away long ago
        self.assertEqual((len(self.ledger), w.read(file)["note"], w.read(file)["seen"]), (1, None, seen))
        self.guard(prompt, stopped)
        self.assertEqual((len(self.shown()), len(w.read(file)["note"]["keys"])), (1, 2))
        self.assertFalse(self.guard(prompt)[0])  # over: what is left of the new one was put away long ago
        self.assertEqual((self.shown(), w.read(file)["note"], w.read(file)["seen"]), ([], None, seen))

        def hidden(tool, **args):
            r = serve(tool, **args)
            return dict(r, status="helper_unavailable") if r.get("status") == "shown" else r
        self.mail.call.side_effect = hidden
        self.assertTrue(self.guard(prompt, stopped)[0])  # kept, and never confirmed shown
        self.assertFalse(self.guard(prompt)[0])
        self.assertEqual((self.shown(), w.read(file)["note"], w.read(file)["seen"]), ([], None, seen))

    def test_a_sticker_only_test_notice_falls_back_to_a_daytime_notification(self):
        root = self.path.parent
        event = dict(code="test_notice", state="detected", agent="Beta", id="test", since=1000, unseen=2, unseen_since=1500)
        patrol = dict(last_ok=3000, events={"test": event}, pending={})
        for quiet, outcome, alert in (("none", w.Stop("sticker-not-shown"), True), ("none", False, True),
                                      ("none", True, False), ("0-24", w.Stop("sticker-not-shown"), False)):
            args = NS(action="guard", board="demo", sample=False, sticker=True, notify=True, quiet=quiet)
            summary = dict(attention=False, switching=False, mode="active", clock=False, overdue=False, failures=0, unread=0)
            with patch.object(w, "guard_snapshot", return_value=(summary, patrol)), patch.object(w.sys, "platform", "darwin"), \
                    patch.object(w, "keep_sticker", side_effect=[outcome]) as sticker, patch.object(w, "notify") as notify:
                if alert:
                    with self.assertRaises(SystemExit) as stop:
                        w.check_health(NS(), args, root, self.path)
                    self.assertEqual(stop.exception.code, 4)
                else:
                    w.check_health(NS(), args, root, self.path)
                self.assertIn("unsent:test", sticker.call_args.args[3])
                self.assertEqual(notify.call_count, int(alert))
                if isinstance(outcome, w.Stop):
                    self.assertEqual(summary["sticker_failed"], "sticker-not-shown")


    def test_nothing_rings_at_night_whatever_became_of_the_sticker(self):
        file = self.stickers()
        serve = self.mail.call.side_effect
        prompt, stopped = ("on_prompt", "Beta"), ("not_running", "Alpha")
        self.guard(prompt)
        first = w.read(file)["note"]["request"]

        def odd(tool, **args):  # the first cannot be taken back, and the one in its place is kept but not shown
            r = serve(tool, **args)
            return r if tool != "send_sticker" else dict(status="conflict") if args["close"] else dict(r, status="app_offline", stored=True)
        self.mail.call.side_effect = odd
        self.assertTrue(self.guard(prompt, stopped)[0])
        self.assertEqual([one["request"] for one in w.read(file)["back"]], [first])
        self.mail.call.side_effect = serve
        self.assertFalse(self.guard(prompt, stopped, quiet="0-24")[0])  # taken back at last, and it is no hour to ring
        self.assertEqual(w.read(file)["back"], [])
        file.write_bytes(b"{")
        self.assertFalse(self.guard(prompt, stopped, hour=3)[0])
        self.assertTrue(self.guard(prompt, stopped)[0])  # in the morning
        self.assertTrue(self.guard(prompt, stopped, hour=3, quiet="none")[0])

    def test_damaged_sticker_record_is_preserved_and_refuses_a_second_request(self):
        file = self.stickers()
        prompt = ("on_prompt", "Beta")
        self.guard(prompt)
        memo = w.read(file)
        bad = [b"{", b"null", b"{}", b'{"note":null,"overdue":false}']
        wrong = [dict(memo, back=None), dict(memo, seen=None), dict(memo, seen=[1]), dict(memo, seen=["x", "x"]),
                 {key: value for key, value in memo.items() if key != "overdue"}]
        for change in (dict(request="bad"), dict(keys=[{}]), dict(keys=[]), dict(keys=["x", "x"]),
                       dict(stored=1), dict(shown="false"), dict(at=True), dict(stored=False, shown=True)):
            wrong += [dict(memo, note=dict(memo["note"], **change)), dict(memo, back=[dict(memo["note"], **change)])]
        for broken in wrong:
            w.save(file, broken)
            bad.append(file.read_bytes())
        self.mail.call.reset_mock()
        for raw in bad:
            file.write_bytes(raw)
            local, summary = self.guard(prompt)
            self.assertTrue(local)
            self.assertEqual(summary["sticker_failed"], "sticker-record-damaged")
            self.assertEqual(file.read_bytes(), raw)
        self.mail.call.assert_not_called()
        self.assertEqual(len(self.ledger), 1)
        first = {key: value for key, value in memo.items() if key in ("note", "overdue")}
        first["note"] = {key: value for key, value in memo["note"].items() if key != "shown"}
        w.save(file, dict(first, note=dict(first["note"], state="open")))  # as it was kept at first
        self.assertTrue(self.guard(prompt)[0])  # it is only known to be stored
        self.assertEqual((w.read(file)["back"], w.read(file)["seen"], w.read(file)["note"]["shown"]), ([], [], False))

    def test_only_flock_contention_suppresses_a_guard_io_error(self):
        self.stickers()
        prompt = ("on_prompt", "Beta")
        with patch.object(w.fcntl, "flock", side_effect=BlockingIOError()):
            local, summary = self.guard(prompt)
        self.assertFalse(local)
        self.assertNotIn("sticker_failed", summary)
        self.mail.call.assert_not_called()
        self.mail.call.side_effect = BlockingIOError()
        local, summary = self.guard(prompt)
        self.assertTrue(local)
        self.assertEqual(summary["sticker_failed"], "BlockingIOError")

    def test_unknown_sticker_status_is_never_copied_to_guard_output(self):
        self.stickers()
        for unexpected in ("unknown private diagnostic", None, ["untrusted"]):
            self.mail.call.side_effect = [dict(status="ok", scope_mode="instance", server_instance_id="test"),
                                          dict(status=unexpected, stored=True)]
            local, summary = self.guard(("on_prompt", "Beta"))
            self.assertTrue(local)
            self.assertEqual(summary["sticker_failed"], "sticker-unknown-status")
            self.assertNotIn("private diagnostic", str(summary))

    def test_a_lost_answer_asks_again_under_the_same_number(self):
        file = self.stickers()
        serve = self.mail.call.side_effect

        def lost(tool, **args):
            serve(tool, **args)
            if tool == "send_sticker":
                raise TimeoutError("private words")
            return dict(status="ok", scope_mode="instance", server_instance_id="test")
        self.mail.call.side_effect = lost
        local, shown = self.guard(("on_prompt", "Beta"))
        self.assertTrue(local)  # this Mac says it meanwhile
        self.assertEqual(shown["sticker_failed"], "TimeoutError")
        self.assertFalse(w.read(file)["note"]["stored"])
        self.mail.call.side_effect = serve
        self.assertTrue(self.guard(("on_prompt", "Beta"))[0])  # pending cannot prove the lost reply said shown
        self.assertEqual((len(self.ledger), len({key for key, _ in self.asked})), (1, 1))
        # Lost, and over before it could be asked again: it is still taken back, and one Mail never had is no trouble.
        self.guard()
        self.mail.call.side_effect = lost
        self.guard(("on_prompt", "Beta"))
        self.assertEqual(len(self.shown()), 1)
        self.mail.call.side_effect = serve
        self.guard(hour=3)
        self.assertFalse(self.shown() or file.exists())
        self.mail.call.side_effect = lambda tool, **args: serve(tool, **args) if tool == "health_check" else self.fail_send()
        self.guard(("on_prompt", "Beta"))
        self.assertTrue(file.exists())
        self.mail.call.side_effect = serve
        self.assertNotIn("sticker_failed", self.guard()[1])
        self.assertFalse(file.exists())

    def fail_send(self):
        raise OSError("down")

    def test_overdue_looks_are_a_sticker_once_they_have_had_their_chance(self):
        file = self.stickers()
        late = dict(overdue=True)
        self.assertFalse(self.guard(now=1_000_000.0, **late)[0])  # the grace period covers both channels
        self.assertFalse(self.ledger)
        self.guard(now=1_000_290.0, **late)  # 300 s is the interval here
        self.assertFalse(self.ledger)
        self.assertFalse(self.guard(now=1_000_300.0, **late)[0])
        self.assertEqual(self.shown(), ["掲示板 demo：見回りが止まっています"])
        self.guard(now=1_000_600.0)
        self.assertFalse(self.shown() or file.exists())
        self.guard(now=1_000_900.0, **late)  # a login again, and the first look comes before the interval is over
        self.guard(now=1_001_100.0)
        self.guard(now=1_001_400.0, **late)
        self.assertEqual(len(self.ledger), 1)
        self.guard(("on_prompt", "Beta"), now=1_001_410.0, **late)  # what is certain is told meanwhile
        self.assertEqual(self.shown(), ["掲示板 demo：Beta が画面で答えを待っています"])
        self.guard(("on_prompt", "Beta"), now=1_001_710.0, **late)
        self.assertEqual(self.shown(), ["掲示板 demo：見回りが止まっています（ほか 1 件）"])

    def test_mail_down_or_changed_leaves_the_alert_to_this_mac(self):
        self.stickers()
        for reply in (OSError("down"), dict(status="ok", scope_mode="instance", server_instance_id="other")):
            self.mail.call.side_effect = [reply] if isinstance(reply, dict) else reply
            local, shown = self.guard(("on_prompt", "Beta"))
            self.assertTrue(local)
            self.assertIn(shown["sticker_failed"], ("OSError", "different-mail-instance"))
        self.assertFalse(self.ledger)

    def test_new_stickers_wait_for_the_morning(self):
        self.stickers()
        for hour in (0, 6):
            self.assertFalse(self.guard(("on_prompt", "Beta"), hour=hour)[0])  # no local alert while held
        self.assertFalse(self.ledger)
        self.guard(("on_prompt", "Beta"), hour=7)
        self.assertEqual(len(self.shown()), 1)
        self.guard(("on_prompt", "Beta"), ("stalled", "Alpha"), hour=3)
        self.assertEqual(len(self.ledger), 1)
        self.guard(hour=3)  # taking one back makes no sound
        self.assertFalse(self.shown())
        self.guard(("on_prompt", "Beta"), hour=3, quiet="none")
        self.assertEqual(len(self.shown()), 1)
        for span, quiet, loud in (("23-7", (23, 0, 6), (7, 12, 22)), ("0-7", (0, 6), (7, 23)), ("0-0", (), (0, 12)),
                                  ("0-24", (0, 23), ())):
            for hour in quiet + loud:
                with patch.object(w.time, "localtime", return_value=NS(tm_hour=hour)):
                    self.assertEqual(w.quiet_now(span, 1), hour in quiet, (span, hour))
        for bad in ("7", "a-b", "0-25", "", "-1-5"):
            with self.assertRaises(w.argparse.ArgumentTypeError):
                w.quiet_span(bad)

    def test_one_failed_look_is_no_sticker_and_two_say_why(self):
        self.stickers()
        self.assertFalse(self.guard(failures=1, error="mail-http-503")[0])  # only consecutive failures alert
        self.assertFalse(self.ledger)
        self.assertFalse(self.guard(failures=2, error="mail-http-503")[0])
        self.assertEqual(self.shown(), ["掲示板 demo：見回りが続けて失敗しています（mail-http-503）"])
        self.guard(failures=5, error="different")  # the same matter, whatever its number now
        self.assertEqual(len(self.ledger), 1)

    def test_a_resting_board_and_marks_of_the_coordinator_in_words(self):
        self.stickers()
        self.assertFalse(self.guard(("on_prompt", "Beta"), resting=True, attention=False)[0])
        self.assertFalse(self.ledger)
        self.guard(("blocked", "Beta"), ("outside", ""))
        question, detail = next(iter(self.ledger.values()))["words"]
        self.assertEqual(question, "掲示板 demo：窓口役で片付いていません：Beta 作業が止まっている（ほか 1 件）")
        self.assertTrue(detail.startswith("ほか：窓口役で片付いていません：掲示板の外のメール。片付くと、"))

    def test_sticker_words_fit_whatever_there_is_to_say(self):
        for count in (1, 2, 30):
            for board in ("a", "b"*41):
                question, detail = w.sticker_words(board, ["名" * 90 + str(n) for n in range(count)])
                self.assertLessEqual(len(question), 120)
                self.assertLessEqual(len(detail), 240)
                self.assertIn("watcher events " + board, detail)
        words = set(w.TROUBLE) | set(w.LEFT)
        self.assertFalse(w.UNAVAILABLE - words)
        self.assertFalse(w.DIRECT - words)

    def test_a_sample_sticker_shows_the_way_works_and_changes_nothing(self):
        file = self.stickers()
        local, shown = self.guard(("on_prompt", "Beta"), sample=True, hour=3)
        self.assertEqual(shown, dict(result="sample", status="shown", stored=True, phone="ready"))
        self.assertEqual(self.shown(), ["試し：掲示板 demo の見張りからの付箋です"])
        self.assertFalse(local)
        # It goes by itself, also at night, and so does what the owner typed on it.
        up = w.read(file)["back"]
        self.ledger[up[0]["request"]]["state"] = "replied"
        self.answers = [(41, "BlueBell", "Sticker reply · " + up[0]["request"])]
        self.assertEqual((len(up), up[0]["after"]), (1, 1_000_000.0 + w.SAMPLE_UP))
        self.guard(hour=3, now=1_000_000.0 + w.SAMPLE_UP - 1)
        self.assertEqual((self.read, w.read(file)["back"]), ([], up))
        self.guard(("on_prompt", "Beta"), now=1_000_000.0 + w.SAMPLE_UP - 1)  # nor does it stand in the way of a real one
        self.assertEqual((len(self.shown()), w.read(file)["back"]), (1, up))
        self.guard(hour=3, now=1_000_000.0 + w.SAMPLE_UP)
        self.assertFalse(self.shown() or file.exists())
        self.assertEqual(self.read, [41])
        with patch.object(self.mail, "sticker", return_value=dict(status="rate_limited", stored=False)), \
                patch.object(w, "Mail", return_value=self.mail), self.assertRaises(SystemExit) as refused:
            w.check_health(NS(), NS(board="demo", action="guard", notify=False, sticker=True, sample=True), self.path.parent, self.path)
        self.assertEqual((refused.exception.code, w.emit.call_args.kwargs["status"]), (4, "rate_limited"))
        self.assertFalse(file.exists())
        with patch.object(self.mail, "sticker", side_effect=TimeoutError()), patch.object(w, "Mail", return_value=self.mail), \
                self.assertRaises(TimeoutError):  # it may have arrived: it is taken back all the same
            w.check_health(NS(), NS(board="demo", action="guard", notify=False, sticker=True, sample=True), self.path.parent, self.path)
        self.assertEqual(len(w.read(file)["back"]), 1)
        file.unlink()
        b = NS(watcher_patrol_summary=lambda _: dict(mode="off", attention=False))
        with self.assertRaisesRegex(w.Stop, "sample-needs-sticker"):
            w.check_health(b, NS(board="demo", action="guard", notify=False, sticker=False, sample=True), self.path.parent, self.path)

    def test_retirement_takes_the_sticker_back_first(self):
        file = self.stickers()
        self.guard(("on_prompt", "Beta"))
        serve, order = self.mail.call.side_effect, []
        profile = dict(name="BlueBell", id=12, project_id=1, program=w.PROGRAM)

        def call(tool, **args):
            order.append(tool)
            if tool == "register_agent":
                return dict(profile, retired_at="today") if "retire_agent" in order else profile
            return dict(status="retired", agent_name="BlueBell", project_key=None) if tool == "retire_agent" else serve(tool, **args)
        self.mail.call.side_effect = call
        self.mail.preflight = Mock()
        self.assertEqual(w.phone_state(self.cfg), "ready")
        with patch.object(w, "Mail", return_value=self.mail):
            w.retire(self.local, NS(confirm="BlueBell"), dict(self.cfg), self.owner)
        self.assertEqual(order, ["register_agent", "send_sticker", "retire_agent", "register_agent"])
        self.assertFalse(self.shown() or file.exists())
        self.assertEqual(list(self.runtime.iterdir()), [])  # the credential goes with the watcher
        self.assertNotIn("runtime_credential_left", w.emit.call_args.kwargs)

    def test_a_credential_that_stays_behind_at_retirement_is_said_until_it_is_gone(self):
        self.stickers()
        self.guard(("on_prompt", "Beta"))
        gone, serve = [], self.mail.call.side_effect
        profile = dict(name="BlueBell", id=12, project_id=1, program=w.PROGRAM)

        def call(tool, **args):
            if tool == "register_agent":
                return dict(profile, retired_at="today") if gone else profile
            if tool == "retire_agent":
                gone.append(True)
                return dict(status="retired", agent_name="BlueBell", project_key=None)
            return serve(tool, **args)
        self.mail.call.side_effect, self.mail.preflight = call, Mock()
        key = self.runtime.resolve()/"agent_token_BlueBell"
        with patch.object(w, "Mail", return_value=self.mail):
            self.runtime.chmod(0o500)  # nothing can be removed there now
            try:
                for _ in range(2):  # the second time it is retired already, and its credential no longer in its own file
                    w.retire(self.local, NS(confirm="BlueBell"), w.read(self.owner), self.owner)
                    self.assertEqual(w.emit.call_args.kwargs["runtime_credential_left"], str(key))
                    self.assertNotIn("secret", w.read(self.owner))
            finally:
                self.runtime.chmod(0o700)
            w.retire(self.local, NS(confirm="BlueBell"), w.read(self.owner), self.owner)
        self.assertNotIn("runtime_credential_left", w.emit.call_args.kwargs)
        self.assertEqual(list(self.runtime.iterdir()), [])
        # A sample that was waiting for the retirement puts nothing out after it.
        with patch.object(w, "Mail", return_value=self.mail), self.assertRaises(w.Stop):
            w.check_health(NS(), NS(board="demo", action="guard", notify=False, sticker=True, sample=True), self.path.parent, self.path)
        self.assertEqual(list(self.runtime.iterdir()), [])

    def test_retirement_tries_to_take_back_each_sticker_by_itself(self):
        file = self.stickers()
        serve = self.mail.call.side_effect
        profile = dict(name="BlueBell", id=12, project_id=1, program=w.PROGRAM)
        self.guard(("on_prompt", "Beta"))
        first = w.read(file)["note"]["request"]
        gone = []

        def call(tool, **args):
            if tool == "register_agent":
                return dict(profile, retired_at="today") if gone else profile
            if tool == "retire_agent":
                gone.append(True)
                return dict(status="retired", agent_name="BlueBell", project_key=None)
            return dict(status="conflict") if args.get("close") and args["request_id"] == first else serve(tool, **args)
        self.mail.call.side_effect = call
        self.guard(("on_prompt", "Beta"), ("not_running", "Alpha"))
        self.assertEqual(len(self.shown()), 2)
        self.mail.preflight = Mock()
        with patch.object(w, "Mail", return_value=self.mail):
            w.retire(self.local, NS(confirm="BlueBell"), dict(self.cfg), self.owner)
        self.assertTrue(gone)
        self.assertEqual(len(self.shown()), 1)  # the one that Mail does not let go
        self.assertEqual([one["request"] for one in w.read(file)["back"]], [first])

    def test_a_standstill_is_the_coordinators_and_the_same_one_until_something_comes_of_it(self):
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        lies = dict(moved=1000.5, held=True, still=True)
        b.standstill.return_value = lies
        items.append(dict(agent="", code="standstill", kind="look", key="standstill", at=1000.5, action="give out what comes next"))
        states = lambda: [(e["code"], e["state"], e.get("target")) for e in self.d["events"].values()]
        told = lambda: [(c.args[1]["target"], c.args[1]["counts"]) for c in self.client.send.call_args_list]
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual((told(), states()), ([("Alpha", {"standstill": 1})], [("standstill", "sent", "Alpha")]))
            w.validate_patrol(self.d)
            first = dict(next(iter(self.d["events"].values())))
            standing = items.pop()
            live["Alpha"]["act_state"], rows[0]["turn"], lies["still"] = "work", True, False  # it reads the notice
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(next(iter(self.d["events"].values()))["id"], first["id"])
            live["Alpha"]["act_state"], rows[0]["turn"], lies["still"] = "wait", False, True  # and leaves it at that
            items.append(standing)
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual((len(told()), next(iter(self.d["events"].values()))["id"]), (1, first["id"]))
            next(iter(self.d["events"].values()))["since"] -= self.d["timeout"] + 1
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(states(), [("standstill", "owner", "Alpha")])  # nothing came of it: a person should know
            summary = dict(mode="active", clock=False, overdue=False, failures=0, switching=False, attention=True)
            self.assertEqual(list(w.troubles(summary, self.d).values()), ["窓口役で片付いていません：だれも動いていない（作業は残っている）"])
            lies.update(moved=900.)  # a run that was over left the roster: nothing has come of anyone's work by that
            items[0]["at"] = 900.
            self.d["events"][w.digest(["standstill", 1000.5])]["state"] = "acknowledged"
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual((len(told()), [e["id"] for e in self.d["events"].values()]), (1, [first["id"]]))
            for change in (dict(held=False), dict(held=True, moved=2000.25)):  # a member works; or one has worked, and rests again
                lies.update(change, still=False)
                self.d["events"] = {w.digest(["standstill", 1000.5]): dict(first)}
                items.clear()
                w.patrol(b, self.cfg, self.d, self.path, True)
                self.assertEqual(states(), [])
            lies.update(still=True)
            items.append(dict(standing, at=2000.25))
            w.patrol(b, self.cfg, self.d, self.path, True)
            self.assertEqual(len(told()), 2)  # another standstill

    def staying(self, script, interval=300, end=230, mode="active", targets=None):
        """stay() on a clock of its own: ``script`` maps a time to what happens then, and the watcher is switched off at ``end``.
        Returns why it looked, and when (the regular looks: None). A look tells what is news then, while ``tells``."""
        self.installed(mode)
        record, folder = self.path.parent/"patrol.json", self.path.parent/"folder"
        self.d["targets"] = targets or self.d["targets"]
        w.save(record, dict(self.d, interval=interval))
        folder.mkdir(exist_ok=True)
        (folder/"members.json").write_text("{}")
        program = self.path.parent/"program"
        program.write_text("1")
        script = {end: lambda at: at.record(mode="off"), **script}
        wall, awake, looked = [0.], [0.], []
        at = NS(wall=wall, awake=awake, runs={}, working=set(), still=dict(still=False, moved=1), board=dict(coordinator="Alpha"), rounds={}, tells=True,
                record=lambda **changed: w.save(record, dict(w.read(record), **changed)), program=program, folder=folder, looks=lambda: None)
        members = {"members": {"Alpha": dict(desired="active", runs={}), "Beta": dict(desired="active", runs=at.runs),
                               "Gamma": dict(desired="paused", runs=dict(x=dict(pid=5, over=-1)))}}

        def flags(record, now, rested):  # as the Board's: (nearly) at once for a member that has rested, else ten minutes later
            return [dict(code="run_ended", run=name, since=run.get("running_since"), pid=run.get("pid")) for name, run in record["runs"].items()
                    if run.get("over") is not None and now - run["over"] >=
                    (600 if rested is None or rested > run["over"] else 0 if run.get("pid") else 30)]
        at.b = b = NS(
            __file__=str(program), watcher_dir=lambda _: self.path.parent, board_dir=lambda _: folder, load=Mock(return_value=(folder, at.board, members, {})),
            read_rounds=lambda _: at.rounds, RUN_END_SECONDS=30, member_runs=lambda record: sorted(record["runs"].items()), run_flags=flags,
            run_end=lambda run: run.get("over") is not None and run["over"] <= wall[0] and (run["over"], run["over"]) or None,
            resting_since=lambda row: None if row is None or row["at"] is None else row["at"], rows_of_mail=lambda board, live: live,
            live_states=Mock(side_effect=lambda: {who: dict(at=None if who in at.working else at.since.get(who, -100)) for who in ("Alpha", "Beta")}),
            standstill=Mock(side_effect=lambda *a: at.still), limit_reset=BOARD.limit_reset, limit_over=BOARD.limit_over, limit_soon=BOARD.limit_soon, limits_back=lambda live, members: live)
        at.since = {}

        def sleep(seconds):
            wall[0], awake[0] = wall[0] + seconds, awake[0] + seconds
            for when in sorted(t for t in script if t <= wall[0]):
                script.pop(when)(at)

        def look(b, args):
            looked.append((args.why, wall[0]))
            at.looks()
            if self.failing:
                self.failing.pop()
                raise SystemExit(2)
            d = w.read(record)
            for key, stamp in (w.news(b, "demo", d["targets"]) or ()) if at.tells else ():
                event = dict(key=key, stamp=[*stamp, None] if isinstance(stamp, tuple) else stamp, state="sent")
                if mode == "active":
                    d["events"][w.digest([key, event["stamp"]])] = event
            w.save(record, d)

        def kill(pid, signal):
            run = next((r for m in members["members"].values() for r in m["runs"].values() if r.get("pid") == pid), {})
            if run.get("over") is not None and run["over"] <= wall[0]:
                raise ProcessLookupError
        with patch.object(w, "time", NS(time=lambda: wall[0], sleep=sleep, monotonic=lambda: awake[0])), patch.object(w, "run", look), \
                patch.object(w.os, "kill", kill):
            self.code = w.stay(b, NS(board="demo"))
        self.at = at
        return looked
    failing = ()

    def test_a_tick_that_stays_looks_every_interval_and_at_once_when_a_run_is_over(self):
        self.assertEqual(self.staying({}), [(None, 0)])
        self.assertEqual((self.code, self.at.wall[0]), (0, 240))  # it ends at the first minute after it was switched off
        self.assertEqual(self.staying({}, end=700), [(None, 0), (None, 300), (None, 600)])
        ran = lambda **run: lambda at: at.runs.update(fit=dict(running_since="a", **run))
        self.assertEqual(self.staying({20: ran(pid=7, over=99)}), [(None, 0), ("run-over", 105)])
        # Without a process, its log's last line has to stand for half a minute. The regular looks keep their time.
        self.assertEqual(self.staying({20: ran(over=99)}, end=350), [(None, 0), ("run-over", 135), (None, 300)])
        # Another run of that name is another end; one that is cleared, or was over before the last look, is no news.
        again = {30: ran(pid=7, over=29), 60: lambda at: at.runs.clear(), 90: lambda at: at.runs.update(fit=dict(running_since="b", pid=8, over=89))}
        self.assertEqual(self.staying(again), [(None, 0), ("run-over", 35), ("run-over", 95)])
        self.assertEqual(self.staying({1: ran(pid=7, over=299)}, end=700), [(None, 0), (None, 300), (None, 600)])
        self.assertEqual(self.staying({1: ran(pid=7, over=3)}), [(None, 0), ("run-over", 10)])  # as soon after a look as at any time

    def test_what_a_look_could_not_tell_is_news_again_but_not_without_end(self):
        def ends(at):
            at.runs.update(fit=dict(running_since="a", pid=7, over=99))
            at.tells = False  # it had just begun to work when the look read the dashboard, and rests again by the next minute
        told = lambda at: setattr(at, "tells", True)
        self.assertEqual(self.staying({20: ends, 120: told}, interval=1800, end=1700), [(None, 0), ("run-over", 105), ("run-over", 165)])
        self.assertEqual(self.staying({20: ends}, interval=900, end=1300),  # its notices are stuck, say: three times between two regular looks
                         [(None, 0), ("run-over", 105), ("run-over", 165), ("run-over", 225), (None, 900), ("run-over", 960), ("run-over", 1020), ("run-over", 1080)])
        quiet = dict(events={}, history=[])
        event = dict(agent="Beta", code="run_ended", route="direct", key="Beta:run_ended:fit", stamp=["a", 7, None], action="x", id="ab"*8, since=1., ref="bw-" + "1"*16, target="Beta")
        for state, told in (("detected", False), ("sent", True), ("acknowledged", True), ("escalated", True)):
            d = dict(events={}, mode="shadow", trial=dict(quiet, events={w.digest(["Beta:run_ended:fit", ["a", 7, None]]): dict(event, state=state)}))
            for matter, same in ((("Beta:run_ended:fit", ("a", 7)), told), (("Beta:run_ended:fit", ("b", 7)), False), (("Beta:run_ended", ("a", 7)), False)):
                self.assertEqual(w.heard(d, matter), same)  # shadow: as it would have been

    def test_an_end_is_news_only_once_whoever_hears_of_it_rests(self):
        def ends_at_work(who):
            def happens(at):
                at.runs.update(fit=dict(running_since="a", pid=7, over=99))
                at.working.add(who)
            return happens

        def rests(at):
            at.since.update({who: at.wall[0] for who in at.working})
            at.working.clear()
        # Beta was at work then, and may have seen it: ten minutes after the end it is news, at the next minute.
        self.assertEqual(self.staying({20: ends_at_work("Beta"), 400: rests}, interval=1800, end=1700), [(None, 0), ("run-over", 705)])
        self.assertEqual(self.staying({20: ends_at_work("Beta"), 900: rests}, interval=1800, end=1700), [(None, 0), ("run-over", 945)])
        # It is no direct recipient: the coordinator hears of it.
        self.assertEqual(self.staying({20: ends_at_work("Alpha"), 400: rests}, interval=1800, end=1700, targets={"Alpha": 10}),
                         [(None, 0), ("run-over", 405)])
        self.assertLessEqual(self.at.b.live_states.call_count, 1700 // 60 + 3)  # the dashboard is asked once a minute

    def test_a_look_that_fails_is_tried_again_and_counted_once(self):
        ended = lambda at: at.runs.update(fit=dict(running_since="a", pid=7, over=99))
        self.failing = [1]
        self.assertEqual(self.staying({}), [(None, 0), ("again", 10)])
        self.failing = [1] * 9
        self.assertEqual((self.staying({}), self.code), ([(None, 0), ("again", 10), ("again", 40)], 2))  # launchd starts it again
        self.failing = []
        script = {50: lambda at: self.failing.extend([1] * 3), 90: ended}
        self.assertEqual(self.staying(script, end=350), [(None, 0), ("run-over", 105), ("run-over", 115), ("run-over", 145), (None, 300)])
        b = self.demo_board()
        b.load.return_value[1]["coordinator"] = "Gamma"
        for why, counted in (("run-over", 0), ("again", 0), (None, 1), ("late", 2)):  # what comes on top of the regular looks is not
            with self.assertRaises(w.Stop):
                w.patrol(b, self.cfg, self.d, self.path, True, why)
            self.assertEqual(w.read(self.path).get("failures", 0), counted)
        self.installed()
        w.save(self.path, dict(self.d, changed=time.time() + 9999))  # nor when the record itself is at fault
        for why, counted in (("run-over", 0), (None, 1)):
            with self.assertRaises(w.Stop):
                self.command("tick", apply=True, why=why)
            self.assertEqual(w.read(self.path).get("failures", 0), counted)

    def test_a_limit_that_is_over_is_news_and_nobody_stands_still_meanwhile(self):
        """The look comes within minutes of the reset, not at the next regular one; and a team that a limit stopped does not
        count as one that forgot to go on."""
        def stops(at):
            row = dict(at=None, act_state="stalled", stall_reason_code="usage_limit", stall_at=50, stall_reset="1970-01-01 00:04 UTC")
            at.b.live_states.side_effect = lambda: {"Alpha": dict(row), "Beta": dict(row)}
            at.still.update(still=True, moved=9)
        self.assertEqual(self.staying({100: stops}, interval=1800, end=1700), [(None, 0), ("limit-over", 360), ("standstill", 1140)])  # 240, and its minute and a
        # half; told, and still at rest a quarter of an hour after the reset, they are a team that lies still like any other
        self.assertEqual({e["key"] for e in w.read(self.path.parent/"patrol.json")["events"].values()}, {"Alpha:limit_over:240", "Beta:limit_over:240", "standstill"})

        def week(at):  # one member at a limit that lasts for days says nothing about the others
            at.b.live_states.side_effect = lambda: {"Alpha": dict(at=-100), "Beta": dict(at=None, act_state="stalled", stall_reason_code="usage_limit", stall_at=50, stall_reset="1970-01-05 00:04 UTC")}
            at.still.update(still=True, moved=9)
        self.assertEqual(self.staying({100: week}, interval=1800, end=1700), [(None, 0), ("standstill", 120)])
        self.assertEqual(self.staying({100: stops}, interval=1800, end=1700, targets={"Alpha": 10})[:2], [(None, 0), ("limit-over", 360)])
        told = {e["key"] for e in w.read(self.path.parent/"patrol.json")["events"].values()}
        self.assertIn("Alpha:limit_over:240", told)  # the other one is the coordinator's to wake, once it works again

    def test_a_standstill_is_news_once(self):
        lies = lambda moved: lambda at: at.still.update(still=True, moved=moved)
        self.assertEqual(self.staying({130: lies(5)}, end=530, interval=600), [(None, 0), ("standstill", 180)])
        self.failing = []
        script = {130: lies(5), 150: lambda at: self.failing.extend([1] * 3)}
        self.assertEqual(self.staying(script, end=890, interval=600),  # what cannot be told then, the next regular look tells
                         [(None, 0), ("standstill", 180), ("standstill", 190), ("standstill", 220), (None, 600)])
        self.assertEqual(self.staying({130: lies(5), 300: lies(6)}, end=530, interval=600), [(None, 0), ("standstill", 180), ("standstill", 300)])
        self.assertEqual(self.staying({295: lies(5)}, end=500), [(None, 0), (None, 300)])  # the regular look came first

    def test_a_tick_that_stays_ends_when_there_is_nothing_to_stay_for(self):
        put = lambda name, value: lambda at: getattr(at, name).update(value)
        updated = lambda at: os.utime(at.program, (5, 5))
        for change in (lambda at: at.record(resting="board-closed-or-rounds-stopped"), updated,
                       lambda at: at.program.unlink(), lambda at: (self.path.parent/"patrol.json").unlink(),
                       put("board", dict(closed=dict(at="x"))), put("rounds", dict(stopped=True))):
            self.assertEqual(self.staying({100: change}, end=9000, interval=1800), [(None, 0)])
            self.assertEqual((self.code, self.at.wall[0]), (0, 120))
        for interval, changed in ((60, 45), (300, 260)):  # nor does the old program make the next regular look
            self.assertEqual(self.staying({changed: updated}, end=9000, interval=interval), [(None, 0)])
            self.assertEqual((self.code, self.at.wall[0]), (0, interval))
        # Nor does it stay after a look that said so.
        self.assertEqual(self.staying({0: lambda at: at.record(mode="off")}), [(None, 0)])
        self.assertEqual(self.at.wall[0], 0)

    def test_a_tick_that_stays_outlives_faults(self):
        def away(at):
            at.b.live_states.side_effect = [OSError, SystemExit, {}, OSError]
            at.b.load.side_effect = [ValueError, SystemExit] + [at.b.load.return_value] * 99
            (at.folder/"members.json").unlink()

        def back(at):
            at.b.live_states.side_effect = lambda: {who: dict(at=-100) for who in ("Alpha", "Beta")}
            (at.folder/"members.json").write_text("{}")
            at.runs.update(fit=dict(running_since="a", pid=7, over=1))
        self.assertEqual(self.staying({5: away, 200: back}, interval=1800, end=1700), [(None, 0), ("run-over", 205)])

    def test_a_clock_that_jumps_brings_one_look_not_three(self):
        def slept(at):  # two hours, in which a run ended and the team went to rest
            at.wall[0] += 7200
            at.runs.update(fit=dict(running_since="a", pid=7, over=3000))
            at.still.update(still=True, moved=9)
        self.assertEqual(self.staying({50: slept}, end=7400)[:3], [(None, 0), ("late", 7250)])

        def back(at):
            at.wall[0] -= 200
        self.assertEqual(self.staying({250: back}, end=400), [(None, 0), (None, 100), (None, 400)])  # still a look every 300 s

    def test_sigterm_ends_the_listening_at_once_and_a_look_only_when_it_is_done(self):
        handler = signal.getsignal(signal.SIGTERM)
        strike = lambda: signal.raise_signal(signal.SIGTERM)
        with self.assertRaises(KeyboardInterrupt):
            self.staying({50: lambda at: strike()})
        done = []

        def during(at):
            at.looks = lambda: strike() or done.append(at.wall[0])
            at.runs.update(fit=dict(running_since="a", pid=7, over=49))
        with self.assertRaises(KeyboardInterrupt):
            self.staying({50: during})
        self.assertEqual(done, [55])
        self.assertEqual(signal.getsignal(signal.SIGTERM), handler)

    def test_only_an_applied_tick_told_to_listen_stays(self):
        b, order = self.demo_board(), []
        with patch.object(w, "run", side_effect=lambda *a: order.append("look")), patch.object(w, "stay") as stay:
            for argv in (["tick", "demo", "--apply"], ["tick", "demo", "--listen"], ["check", "demo"]):
                w.main(b, argv)
            self.assertEqual((order, stay.call_count), (["look"] * 3, 0))
            for ended, code in ((KeyboardInterrupt, None), ([0], None), ([2], 2)):
                stay.side_effect = ended
                if code:
                    with self.assertRaises(SystemExit) as stopped:
                        w.main(b, ["tick", "demo", "--apply", "--listen"])
                    self.assertEqual(stopped.exception.code, code)
                else:
                    self.assertIsNone(w.main(b, ["tick", "demo", "--apply", "--listen"]))
            self.assertEqual(order, ["look"] * 3)

    def test_a_process_that_is_there_or_was_over_already_is_not_asked_about(self):
        run_end = Mock(return_value=(5., 5.))
        b = NS(member_runs=lambda record: record["runs"], run_end=run_end, RUN_END_SECONDS=30)
        members = {"members": {"Beta": dict(runs=[("a", dict(pid=os.getpid())), ("b", dict(pid=1)), ("c", dict(pid="x")), ("d", {}), ("e", {})])}}
        over = w.runs_over(b, members)
        self.assertEqual(({key[1] for key in over}, run_end.call_count), ({"c", "d", "e"}, 2))  # no ps for any of them
        self.assertEqual((w.runs_over(b, members, over), run_end.call_count), (over, 2))
        run_end.return_value = None
        self.assertEqual({key[1] for key in w.runs_over(b, members)}, {"c"})

    def test_what_stops_a_tick_is_logged_with_its_time_and_why_it_looked(self):
        b = self.demo_board()
        b.watcher_dir = lambda _: self.path.parent/"none"
        for args, more in ((NS(board="demo", action="tick", apply=True, why="run-over"), {"at", "why"}),
                           (NS(board="demo", action="tick", apply=True), {"at"}), (NS(board="demo", action="mode", to="off"), set())):
            w.emit.reset_mock()
            with self.assertRaises(SystemExit):
                w.run(b, args)
            said = w.emit.call_args.kwargs
            self.assertEqual((set(said) - {"result", "reason", "hint"}, said.get("why")), (more, getattr(args, "why", None)))
        self.installed()
        b.load.return_value[1]["closed"] = dict(at="x")
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True, "run-over")
        self.assertEqual((w.emit.call_args.kwargs["result"], w.emit.call_args.kwargs["why"]), ("resting", "run-over"))

    def test_a_run_that_is_over_stays_one_matter_while_its_member_sees_to_it(self):
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        beta = b.load.return_value[2]["members"]["Beta"]
        beta["runs"] = dict(fit=dict(running="x", running_since="a", pid=7))
        b.scan_rounds.return_value[1][1]["flags"] = []
        b.run_end = Mock(return_value=(50., 50.))
        over = dict(agent="Beta", code="run_ended", kind="wake", key="Beta:run_ended:fit", action="check it")
        items.append(over)
        ids = lambda: [e["id"] for e in self.d["events"].values()]
        with patch.object(w, "connect", return_value=self.client):
            look = lambda: w.patrol(b, self.cfg, self.d, self.path, True)
            look()
            first, = ids()
            items.clear()  # it works now: only a note is left of the mark for the next ten minutes
            live["Beta"]["act_state"], rows[1]["turn"] = "work", True
            look()
            self.assertEqual(ids(), [first])
            live["Beta"]["act_state"], rows[1]["turn"] = "wait", False
            items.append(over)
            look()
            self.assertEqual((ids(), self.client.send.call_count), ([first], 1))
            items.clear()
            for change in (lambda: b.run_end.configure_mock(return_value=None), lambda: beta["runs"]["fit"].update(running_since="b"),
                           lambda: beta["runs"].clear(), lambda: beta.update(desired="left")):
                # It goes on after all; another one of that name; off the roster; its member is gone.
                before, runs = dict(self.d["events"]), dict(fit=dict(beta["runs"]["fit"]))
                change()
                look()
                self.assertEqual(ids(), [])
                self.d["events"], beta["runs"] = before, runs
                b.run_end.configure_mock(return_value=(50., 50.))

    def test_what_cannot_be_told_now_neither_ends_nor_begins_a_matter(self):
        b = self.demo_board()
        items, _rows, live, _, _ = b.scan_rounds.return_value
        items += [dict(agent="Beta", code="idle_work", kind="wake", key="Beta:idle_work:fit", at=100., action="go on"),
                  dict(agent="", code="standstill", kind="look", key="standstill", at=90., action="give out what comes next")]
        b.standstill.return_value = dict(still=True, held=True, moved=90.)
        b.work_in_hand.return_value = "idle_work", [dict(id="fit")]
        ids = lambda: {e["code"]: e["id"] for e in self.d["events"].values()}
        with patch.object(w, "connect", return_value=self.client):
            look = lambda: w.patrol(b, self.cfg, self.d, self.path, True)
            look()
            first = ids()
            self.assertEqual(set(first), {"idle_work", "standstill"})
            kept = list(items)
            items.clear()
            live["Beta"]["last_active"] = live["Beta"]["act_state"] = None
            b.standstill.return_value = dict(still=None, held=True, moved=95.)
            look()
            self.assertEqual(ids(), first)
            live["Beta"].update(act_state="wait", last_active=5.)
            items += kept
            b.standstill.return_value = dict(still=True, held=True, moved=90.)
            look()
            self.assertEqual((ids(), self.client.send.call_count), (first, 2))
            items[0]["at"] = 4000.  # it has worked meanwhile, while nobody looked, and rests again
            look()
            self.assertEqual((ids()["standstill"], ids()["idle_work"] == first["idle_work"]), (first["standstill"], False))
            # What the board does tell ends it all the same: the task is another's now, is done, or can only begin.
            live["Beta"]["act_state"], b.standstill.return_value = None, None
            items.clear()
            for work in (("idle_work", [dict(id="other")]), ("not_begun", []), ("not_begun", [dict(id="fit")])):
                before, b.work_in_hand.return_value = dict(self.d["events"]), work
                look()
                self.assertNotIn("idle_work", ids())
                self.d["events"] = before

    def test_no_standstill_when_somebody_has_begun_to_work_by_the_second_look_at_them(self):
        b = self.demo_board()
        items, _rows, live, _, _ = b.scan_rounds.return_value
        latest = {who: dict(row) for who, row in live.items()}
        b.live_states.side_effect = [live, latest] * 9
        b.standstill.side_effect = lambda folder, board, members, plan, rows: dict(still=rows is live, held=rows is live, moved=90.)
        items.append(dict(agent="", code="standstill", kind="look", key="standstill", at=90., action="give out what comes next"))
        with patch.object(w, "connect", return_value=self.client):
            w.patrol(b, self.cfg, self.d, self.path, True)
        self.assertEqual((self.d["events"], self.client.send.call_count), ({}, 0))

    def test_the_owner_adds_a_recipient_in_two_steps_and_the_watcher_never_does(self):
        b = self.demo_board()
        _, _, members, _ = b.load.return_value
        live = b.live_states.return_value
        members["members"]["Gamma"] = dict(desired="active")
        live["Gamma"] = dict(live["Beta"], name="Gamma", mail_agent_id=13)
        ids = {"Alpha": 10, "Beta": 11, "Gamma": 13}
        mail = Mock()
        mail.lookup.side_effect = lambda name: dict(name=name, id=ids[name], project_id=1)
        self.local, before = b, (dict(self.cfg), dict(self.d))
        add = lambda *who, **more: self.command("direct", add=list(who), **dict(dict(apply=False, confirm=None), **more))
        kept = lambda: (w.read(self.owner), w.read(self.path)) == before
        with patch.object(w, "Mail", return_value=mail):
            add("Gamma")
            said = w.emit.call_args.kwargs
            self.assertEqual((said["result"], said["adds"], said["targets"], kept()), ("probe-only", ["Gamma"], ids, True))
            for why, who, more in (("already-direct", "Beta", {}), ("recipient-not-active", "Delta", {}),
                                   ("check-probe-and-confirm", "Gamma", dict(apply=True, confirm="ab"*8))):
                with self.assertRaisesRegex(w.Stop, why):
                    add(who, **more)
            for change, why in ((lambda: members["members"]["Gamma"].update(desired="paused"), "recipient-not-active"),
                                (lambda: members["members"]["Gamma"].update(wake="bcc-only"), "recipient-bcc-only"),
                                (lambda: live.pop("Gamma"), "recipient-not-listed"), (lambda: ids.update(Gamma=14), "dashboard-recipient-id-mismatch"),
                                (lambda: (ids.update(Gamma=12), live["Gamma"].update(mail_agent_id=12)), "recipient-identity-mismatch")):
                row, number = dict(live["Gamma"]), ids["Gamma"]
                change()
                with self.assertRaisesRegex(w.Stop, why):
                    add("Gamma")
                members["members"]["Gamma"]["desired"], live["Gamma"], ids["Gamma"] = "active", row, number
                members["members"]["Gamma"].pop("wake", None)
            self.assertTrue(kept())
            # Cut off between the two records: nothing goes out until the same command has finished it.
            save = w.save
            with patch.object(w, "save", side_effect=[save(self.owner, dict(self.cfg, targets=ids)), OSError]), self.assertRaises(OSError):
                add("Gamma", apply=True, confirm=said["confirm"])
            with self.assertRaisesRegex(w.Stop, "invalid-owner"):
                self.command("check")
            add("Gamma", apply=True, confirm=said["confirm"])
            self.assertEqual((w.emit.call_args.kwargs["result"], w.emit.call_args.kwargs["added"]), ("direct", ["Gamma"]))
            owner, patrol = w.read(self.owner), w.read(self.path)
            self.assertEqual((owner, patrol), (dict(before[0], targets=ids), dict(before[1], targets=ids, untested=["Gamma"])))
            self.assertEqual(w.read_owner(self.owner, "demo", patrol)["targets"], ids)
            with self.assertRaisesRegex(w.Stop, "already-direct"):
                add("Gamma")

    def test_plist_has_the_tick_listen(self):
        root = self.path.parent
        (root/"Library"/"Logs").mkdir(parents=True)
        b = NS(__file__="/app/board", launchd_unreadable=lambda *paths: None, registry_path=lambda: "/r", board_dir=lambda _: "/b")
        with patch.object(Path, "home", return_value=root), patch.object(w.sys, "stdout") as output:
            w.plist(b, NS(job="tick", board="demo", notify=False, sticker=False), dict(interval=1800), root)
        job = w.plistlib.loads(output.buffer.write.call_args.args[0])
        self.assertEqual((job["ProgramArguments"][2:], job["StartInterval"]), (["watcher", "tick", "demo", "--apply", "--listen"], 1800))

    def test_plist_passes_the_guard_its_sticker_and_quiet_hours(self):
        root = self.path.parent
        (root/"Library"/"Logs").mkdir(parents=True)
        b = NS(__file__="/app/board", launchd_unreadable=lambda *paths: None)
        with patch.object(Path, "home", return_value=root), patch.object(w.sys, "stdout") as output:
            w.plist(b, NS(job="guard", board="demo", notify=True, sticker=True, quiet="23-7"), dict(interval=60), root)
            job = w.plistlib.loads(output.buffer.write.call_args.args[0])
            command = job["ProgramArguments"]
            self.assertEqual(command[2:], ["watcher", "guard", "demo", "--notify", "--sticker", "--quiet", "23-7"])
            self.assertEqual(job["EnvironmentVariables"]["AGENTSTACK_RUNTIME_DIR"], str(self.runtime))
            with self.assertRaisesRegex(w.Stop, "sticker-only-for-guard"):
                w.plist(b, NS(job="tick", board="demo", notify=False, sticker=True), dict(interval=60), root)

    def news_for(self, name, t):
        """A matter worth waking the coordinator for (a member's work is blocked), new at ``t``."""
        self.obs[name] = dict(agent="Beta", code="blocked", route="coordinator", key="Beta:blocked:" + name, stamp=t, action="see")

    def test_the_small_matters_of_a_notice_nobody_took_go_along_once_more(self):
        """A notice that nobody took up told nothing: on 12-23 the coordinator in Codex's sandbox could take none, and four
        small matters of such notices stayed open from then on. Its time up, such a matter goes along with the next notice,
        once (if that one is not taken either, the owner hears of the notices left unread)."""
        self.matter("status_mismatch", began=50)  # settled long since
        self.news_for("n0", 400)
        first = self.go(400)["Alpha"]
        self.assertEqual(sorted(first), ["n0", "status_mismatch"])
        with patch.object(w.time, "time", return_value=400):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", first)
        mismatch = self.d["events"]["status_mismatch"]
        self.assertEqual((mismatch["state"], mismatch["target"], mismatch["since"]), ("sent", "Alpha", 400))
        self.obs.pop("n0")
        self.assertEqual(self.go(430), {})  # its time is not up: the reader may be in a turn yet
        self.assertNotIn("waiting", self.d)
        self.assertEqual((self.go(470), self.d["waiting"]), ({}, {"Alpha": ["status_mismatch"]}))  # alone it wakes nobody
        self.news_for("n1", 470)
        second = self.go(470)["Alpha"]
        self.assertEqual((sorted(second), "waiting" in self.d), (["n1", "status_mismatch"], False))
        with patch.object(w.time, "time", return_value=470):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", second)
        states = [h["state"] for h in self.d["history"] if h["id"] == mismatch["id"]]
        self.assertEqual((mismatch["state"], mismatch["again"], mismatch["since"], states), ("sent", True, 470, ["detected", "sent", "sent"]))
        self.obs.pop("n1")
        self.news_for("n2", 600)
        self.assertEqual(self.go(600), {"Alpha": ["n2"]})  # once only
        mismatch.pop("again")
        mismatch["state"] = "acknowledged"  # one that was taken up is its reader's to settle
        self.assertEqual(self.go(700), {"Alpha": ["n2"]})

    def test_a_small_matter_said_in_its_readers_answer_is_told_no_more(self):
        """While a small matter waits for a notice to go along with, the board says it in the answer to its reader's own
        command (tell_matters), and leaves a note where our next look finds it: from then on no notice brings it again.
        The board's folder is any member's to write: a note counts only for what our last look kept for its writer."""
        self.matter("status_mismatch", began=50)  # settled long since
        self.d["mode"] = "active"
        self.assertEqual(self.go(100 + w.SETTLE), {})
        event = self.d["events"]["status_mismatch"]
        b = NS(taken_left=Mock(), taken_filed=Mock(), epoch=BOARD.epoch)
        for notes in ({w.SAID + event["id"]: {"by": "Beta"}}, {w.SAID + "0" * 16: {"by": "Alpha"}}, {w.SAID: {"by": "Alpha"}},
                      {w.SAID + event["id"]: 5}):
            b.taken_left.return_value = notes
            w.file_taken(b, "folder", self.d, self.path)
            b.taken_filed.assert_called_with("folder", notes)  # nothing of ours: it goes
            self.assertNotIn("said", event)
        self.d["mode"] = "shadow"  # a watcher that is not active keeps nothing for anyone
        b.taken_left.return_value = {w.SAID + event["id"]: {"by": "Alpha"}}
        w.file_taken(b, "folder", self.d, self.path)
        self.assertNotIn("said", event)
        self.d["mode"] = "active"
        b.taken_left.return_value = {w.SAID + event["id"]: {"by": "Alpha", "at": BOARD.iso_time(700)}}
        with patch.object(w.time, "time", return_value=730):
            w.file_taken(b, "folder", self.d, self.path)
        self.assertEqual((event["said"], event["state"]), ({"by": "Alpha", "at": 700}, "detected"))
        self.assertEqual({k: self.d["history"][-1][k] for k in ("id", "state", "target")}, dict(id=event["id"], state="said", target="Alpha"))
        self.assertEqual(w.read(self.path)["events"], self.d["events"])  # on our record before the note goes
        self.news_for("n1", 800)
        self.assertEqual((self.go(800), "waiting" in self.d), ({"Alpha": ["n1"]}, False))  # no notice brings it again

    def test_a_summary_said_in_an_answer_goes_on_the_boards_record(self):
        b = NS(summaries_told=Mock())
        self.d["events"] = {"k": dict(agent="Gamma", code="compacted", state="detected", stamp=40.0, said=dict(by="Alpha", at=50)),
                            "j": dict(agent="Delta", code="compacted", state="detected", stamp=41.0)}
        self.assertEqual(w.note_summaries(b, "folder", "board", self.d, ["k", "j"]), {})
        b.summaries_told.assert_called_once_with("folder", "board", {"Gamma": 40.0})

    def test_a_rehearsal_lets_such_a_matter_go_along_once_more_and_once_only(self):
        def found(*items):
            return {w.digest([key, stamp]): dict(agent="Beta", code=key.split(":")[1], route="coordinator", key=key, stamp=stamp,
                                                 action="see") for key, stamp in items}
        mismatch = ("Beta:status_mismatch", 5.5)
        stuck = w.digest(list(mismatch))
        self.d.update(mode="shadow", events={stuck: dict(found(mismatch)[stuck], id="0123456789abcdef", state="sent", since=1.0,
                                                         target="Alpha", ref="bw-" + "1" * 16, mid=7)})
        would, _ = w.rehearse(self.d, found(mismatch, ("Beta:blocked:a", 1)), self.ready, self.cfg, 100, (), set())
        self.assertEqual(would, [dict(target="Alpha", counts={"blocked": 1, "status_mismatch": 1})])
        would, _ = w.rehearse(self.d, found(mismatch, ("Beta:blocked:b", 2)), self.ready, self.cfg, 200, (), set())
        self.assertEqual(would, [dict(target="Alpha", counts={"blocked": 1})])

    def test_the_board_and_the_watcher_mark_a_said_matter_alike(self):
        self.assertEqual(w.SAID, BOARD.SAID)

    def test_a_member_still_takes_its_own_notice_up_after_the_coordinator_heard_of_it_in_an_answer(self):
        """Review 9, point 1: the line of a matter said in the coordinator's answer bears no notice's number, so the member that
        notice went to can still take it up (with the number on it, its take stopped: notice-for-someone-else)."""
        self.d["mode"] = "active"
        self.matter("eta_passed")  # Beta's own, told to Beta first
        self.assertEqual(self.go(100), {"Beta": ["eta_passed"]})
        with patch.object(w.time, "time", return_value=100):
            ref = w.dispatch(self.client, self.cfg, self.d, self.path, "Beta", ["eta_passed"])["ref"]
        self.assertEqual((self.go(200), self.d["waiting"]), ({}, {"Alpha": ["eta_passed"]}))  # its time over: the coordinator's
        event = self.d["events"]["eta_passed"]
        w.said_here(self.d, event["id"], "Alpha", 210)
        self.assertEqual((event["said"], "ref" in self.d["history"][-1]), ({"by": "Alpha", "at": 210}, False))
        mine, told = w.notice_of(self.d, ref, "Beta")
        self.assertEqual((list(mine), [h["target"] for h in told]), (["eta_passed"], ["Beta"]))
        w.begin(self.d, mine, "Beta", 220)
        self.assertEqual(event["state"], "acknowledged")

    def test_matters_said_at_once_never_push_out_a_notice_taken_up(self):
        """Review 9, point 2: many matters said at once never push out a notice taken up. Since O15 of the overall review
        (12-24) no note is pushed out at all: past the folder's room, what is said waits and a notice taken up is refused."""
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)/"work"/".orrery-board"/"demo"
            folder.mkdir(parents=True)
            for n in range(3):
                BOARD.leave_taken(folder, "bw-%016x" % n, "Beta")
            self.assertEqual(BOARD.leave_said(folder, ["%016x" % n for n in range(70)], "Alpha"), ["%016x" % n for n in range(70)])
            notes = BOARD.taken_left(folder)
            self.assertEqual([k for k in notes if not k.startswith(w.SAID)], ["bw-%016x" % n for n in range(3)])
            self.assertEqual([k for k in notes if k.startswith(w.SAID)], [w.SAID + "%016x" % n for n in range(70)])
            for n in range(3, 60):
                BOARD.leave_taken(folder, "bw-%016x" % n, "Beta")
            notes = BOARD.taken_left(folder)
            self.assertEqual([k for k in notes if not k.startswith(w.SAID)], ["bw-%016x" % n for n in range(60)])
            self.assertEqual([k for k in notes if k.startswith(w.SAID)], [w.SAID + "%016x" % n for n in range(70)])
            with patch.object(BOARD, "TAKEN_ROOM", 131):  # room for one note more
                self.assertEqual(BOARD.leave_said(folder, ["%016x" % n for n in range(68, 75)], "Alpha"), ["%016x" % 70])
                with self.assertRaises(OSError):
                    BOARD.leave_taken(folder, "bw-%016x" % 99, "Beta")
            self.assertEqual(len(BOARD.taken_left(folder)), 131)

    def test_a_small_matter_that_came_up_from_its_member_is_said_and_sent_no_more(self):
        """Review 9, point 3: one that came up from its member to the coordinator, and was not taken up there either, waits,
        its time over, for the coordinator's own command. It does not go along with a notice again: a notice that waits to go
        out holds nothing escalated (validate_patrol, here and in the version before)."""
        self.matter("eta_passed")
        self.go(100)
        with patch.object(w.time, "time", return_value=100):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Beta", ["eta_passed"])
        self.news_for("n1", 200)
        told = self.go(200)["Alpha"]
        self.assertEqual(sorted(told), ["eta_passed", "n1"])  # up from Beta, with the next notice to the coordinator
        with patch.object(w.time, "time", return_value=200):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", told)
        event = self.d["events"]["eta_passed"]
        self.assertEqual((event["state"], event["target"], "again" in event), ("escalated", "Alpha", False))
        self.obs.pop("n1")
        self.news_for("n2", 300)
        self.assertEqual((self.go(250), self.d.get("waiting")), ({"Alpha": ["n2"]}, None))  # its time is not over yet
        self.assertEqual((self.go(300), self.d["waiting"]), ({"Alpha": ["n2"]}, {"Alpha": ["eta_passed"]}))
        self.d["mode"] = "active"
        w.said_here(self.d, event["id"], "Alpha", 310)
        self.assertEqual((event["said"]["by"], self.go(400), "waiting" in self.d), ("Alpha", {"Alpha": ["n2"]}, False))

    def test_a_test_notice_waits_for_a_member_a_usage_limit_stopped_however_far_off_its_reset(self):
        """vvc, 12-25: a week's limit stopped PurpleEuler, and the sticker said it was never seen at rest."""
        b = self.demo_board()
        items, rows, live, _, _ = b.scan_rounds.return_value
        live["Beta"].update(act_state="stalled", stall_reason_code="usage_limit", stall_at=4000,
                            stall_reason="the last turn stopped at the usage limit")
        rows[1]["flags"] = [dict(code="stalled", limit=True)]
        week = 5000 + 3 * 86400
        items.append(dict(agent="Beta", key="Beta:stalled", code="stalled", kind="owner", limit=True, until=week,
                          action="Beta is stalled (the last turn stopped at the usage limit): it needs someone to act"))
        self.d.update(untested=["Beta"], changed=900)
        summary = dict(attention=True, switching=False, mode="active", clock=False, overdue=False, failures=0, unread=0)
        for at in (5000, 5000 + w.TEST_UNSENT):
            with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time", return_value=at):
                w.patrol(b, self.cfg, self.d, self.path, True)
        test = next(e for e in self.d["events"].values() if e["code"] == "test_notice")
        self.assertEqual((test["state"], test.get("held")), ("detected", 5000 + w.TEST_UNSENT))
        stalled = next(e for e in self.d["events"].values() if e["code"] == "stalled")
        self.assertEqual((stalled["state"], stalled["limit"], stalled["until"]), ("owner", True, week))
        found = w.troubles(summary, self.d)
        self.assertEqual(list(found), ["event:" + stalled["id"]])  # why it waits is known: no "never seen at rest"
        self.assertTrue(found["event:" + stalled["id"]].startswith("Beta が利用枠の上限で止まっています（"))

    def stopped_team(self, **row):
        """A board whose member Beta a week's usage limit stopped at 4000, its matters read off the rows as the Board does."""
        b = self.demo_board()
        rows = b.scan_rounds.return_value[1]

        def scanned(*args, live=None, **more):
            items, live = [], b.limits_back(live, None)
            for who, one in live.items():
                over = BOARD.limit_over(one)
                if over is not None:
                    items.append(dict(agent=who, key="%s:limit_over:%d" % (who, over), code="limit_over", kind="wake", at=over, action="go on where you stopped"))
                elif one["act_state"] == "stalled":
                    items.append(dict(agent=who, key=who + ":stalled", code="stalled", kind="owner", limit=True, until=b.limit_until(one), action="see"))
            return items, rows, live, True, None
        b.scan_rounds.side_effect = scanned
        b.live_states.return_value["Beta"].update(dict(act_state="stalled", stall_reason_code="usage_limit", stall_at=4000, last_active=4000,
                                                       stall_reason="the last turn stopped at the usage limit", stall_reset="2026-12-28 09:00 JST"), **row)
        numbers = iter(range(200, 300))
        self.client.send.side_effect = lambda s, batch: next(numbers)
        self.d.update(changed=900)

        def look(at):
            with patch.object(w, "connect", return_value=self.client), patch.object(w.time, "time", return_value=at):
                w.patrol(b, self.cfg, self.d, self.path, True)
            return [(one["target"], one["counts"]) for one in w.emit.call_args.kwargs.get("sent") or []]

        def forget(**more):
            for key in ("stall_reason_code", "stall_at", "stall_reset", "stall_reason"):
                b.live_states.return_value["Beta"].pop(key, None)
            b.live_states.return_value["Beta"].update(dict(act_state="wait"), **more)
        return b, look, forget, lambda: {e["code"]: (e["id"], e["state"]) for e in self.d["events"].values() if e["agent"] == "Beta"}

    def weekly_stop(self, direct=True):
        """The clock and dashboard are fixtures. Use the actual bucket selection and resume decision."""
        b, look, forget, matters = self.stopped_team(program="claude-code", model="Opus 5.5", stall_reset="2026-12-27 14:00 JST")
        row = b.live_states.return_value["Beta"]
        reset = BOARD.limit_reset(row)
        row.update(stall_at=reset-43620, last_active=reset-43620)  # 01:53
        if not direct:
            self.cfg["targets"].pop("Beta")
            self.d["targets"].pop("Beta")
        b.quota_of = BOARD.quota_of
        b.limits_back = lambda live, members: BOARD.limits_back(live, b.load.return_value[2])
        b.rows_of_mail = lambda board, rows: rows
        b.run_flags, b.resting_since, b.member_runs = BOARD.run_flags, BOARD.resting_since, BOARD.member_runs
        b.live_states.return_value["Alpha"]["last_active"] = 3000
        week = dict(id="seven_day", remaining_percent=4, used_percent=96, resets_at=reset,
                    value_status="current", observed_at=reset-40900, unrelated="omit me")
        five = dict(week, id="five_hour", remaining_percent=80, used_percent=20, resets_at=reset-30000)
        data = dict(providers=[dict(provider="claude", status="ok", buckets=[five, week, dict(week, id="model-fable")])])
        cache = patch.dict(BOARD.QUOTAS_KEPT, at=time.monotonic(), data=data)
        cache.start()
        self.addCleanup(cache.stop)
        return b, look, forget, matters, row, reset, five, week

    def test_a_weekly_stop_ignores_three_or_four_percent_on_both_routes(self):
        for direct in (True, False):
            with self.subTest(direct=direct):
                self.setUp()
                b, look, _, matters, row, reset, five, week = self.weekly_stop(direct)
                for n in range(12):
                    now = reset - 40800 + n * 3600  # 02:40 to 13:40
                    five.update(observed_at=now - 5, resets_at=now + 7200)
                    week.update(observed_at=now - 5, remaining_percent=3 + n % 2, used_percent=97 - n % 2)
                    self.assertEqual(look(now), [])
                    self.assertNotIn("limit_over", matters())
                self.assertFalse(self.d.get("limit_sent"))
                self.assertEqual(look(reset + 89), [])
                self.assertEqual(look(reset + 90), [("Beta" if direct else "Alpha", {"limit_over": 1})])

    def test_a_dated_reset_gets_one_delivery_even_after_three_early_notices(self):
        for direct in (True, False):
            with self.subTest(direct=direct):
                self.setUp()
                b, look, forget, matters, row, reset, five, week = self.weekly_stop(direct)
                self.d["limit_sent"] = {"Beta": [reset - dt for dt in (15660, 12540, 8160)]}
                self.assertEqual(look(reset - 30), [])
                forget()  # incoming mail hid the stop, so the watcher's own record has to carry it
                self.assertEqual(look(reset + 120), [("Beta" if direct else "Alpha", {"limit_over": 1})])
                self.assertEqual(look(reset + 121), [])
                self.assertEqual(matters()["limit_over"][1], "sent")
                self.assertEqual(look(reset + 181), [("Alpha", {"limit_over": 1})] if direct else [])
                self.assertEqual(look(reset + 242), [])
                self.assertEqual(matters()["limit_over"][1], "owner")
                self.assertEqual(sum(h["state"] == "sent" for h in self.d["history"] if h.get("code") == "limit_over"), 1)

    def test_a_ticket_that_leaves_the_weeks_reset_is_told_and_so_is_a_second_one(self):
        for direct in (True, False):
            with self.subTest(direct=direct):
                self.setUp()
                b, look, _, matters, row, reset, five, week = self.weekly_stop(direct)
                word = [("Beta" if direct else "Alpha", {"limit_over": 1})]
                at = reset - 4 * 86400
                row.update(stall_at=at - 1680, last_active=at - 1680)
                five.update(observed_at=at - 5, resets_at=at + 17000)
                week.update(observed_at=at - 5, remaining_percent=100, used_percent=0)  # its reset as quoted, as it was on 12-23
                self.assertEqual(look(at), word)
                # It went on for days, and used up the same week, which quotes the same reset.
                row.update(stall_at=reset - 43620, last_active=reset - 43620)
                week.update(observed_at=reset - 40000, remaining_percent=4, used_percent=96)
                five.update(observed_at=reset - 40000)
                self.assertEqual(look(reset - 39900), [])
                week.update(remaining_percent=100, used_percent=0)
                self.assertEqual(look(reset - 39800), word)

    def test_a_limit_quoted_anew_at_every_try_goes_to_the_owner_after_three_words(self):
        b, look, _, matters, row, reset, five, week = self.weekly_stop()
        told = []
        for n in range(5):  # refused each time till a quarter of an hour on
            quoted = reset + n * 900
            row.update(stall_at=quoted - 600, last_active=quoted - 600,
                       stall_reset=time.strftime("%Y-%m-%d %H:%M JST", time.gmtime(quoted + 9 * 3600)))
            told += look(quoted + 90)
        self.assertEqual(told, [("Beta", {"limit_over": 1})] * 3)
        self.assertEqual(matters()["limit_over"][1], "owner")

    def test_a_missing_reading_does_not_hide_a_member_that_the_early_word_did_not_move(self):
        b, look, _, matters, row, reset, five, week = self.weekly_stop()
        at = reset - 40000
        week.update(resets_at=reset + 604800)
        self.assertEqual(look(at), [("Beta", {"limit_over": 1})])
        week["value_status"] = "previous"
        self.assertEqual(look(at + 30), [])
        week["value_status"] = "current"
        self.assertEqual(look(at + 61), [("Alpha", {"limit_over": 1})])  # its deadline went on

    def test_a_ticket_starts_a_new_week_and_keeps_only_the_quota_readings_used(self):
        b, look, _, _, row, reset, five, week = self.weekly_stop()
        at = reset - 4 * 86400
        row.update(stall_at=at - 600, last_active=at - 600)
        five.update(observed_at=at-5, resets_at=at+12000)
        week.update(observed_at=at-5, resets_at=at+7*86400, remaining_percent=100, used_percent=0)
        self.assertEqual(look(at), [("Beta", {"limit_over": 1})])
        self.assertEqual(look(at+20), [])
        log = [h for h in w.read(self.path)["history"] if h.get("code") == "limit_over"]
        self.assertEqual([h["state"] for h in log], ["detected", "sent"])
        for h in log:
            self.assertEqual(h["limit_reset"], reset)
            self.assertEqual(h["limit_evidence"]["readings"], [
                {k: v for k, v in bucket.items() if k != "unrelated"} for bucket in (five, week)])

    def test_a_failed_early_return_is_not_repeated_on_the_same_reading(self):
        for direct in (True, False):
            with self.subTest(direct=direct):
                self.setUp()
                b, look, _, matters, row, reset, five, week = self.weekly_stop(direct)
                word = [("Beta" if direct else "Alpha", {"limit_over": 1})]
                at = reset-40000
                week.update(resets_at=reset+604800, remaining_percent=99, used_percent=1)
                self.assertEqual(look(at), word)
                self.d = w.read(self.path)
                for i in range(205):
                    w.add_history(self.d, at=at+i, state="other")
                row.update(stall_at=at+100, last_active=at+100)
                five.update(observed_at=at+400, resets_at=at+7200)
                week.update(observed_at=at+400)
                self.assertEqual(look(at+500), [])
                self.assertNotIn("limit_over", matters())
                with patch.object(w.time, "time", return_value=at+600):
                    self.assertEqual(w.news(b, "demo", self.d["targets"], stops=self.d["limit_stops"],
                                            notices=self.d["limit_notices"]), set())
                # A change only to the short window does not release the same weekly stop.
                five["resets_at"] = reset+7200
                self.assertEqual(look(at+700), [])
                week["resets_at"] += 604800
                self.assertEqual(look(at+800), word)
                self.assertEqual(look(reset+90), word)


    def test_a_pending_early_notice_preserves_the_deciding_reading_until_delivery_is_known(self):
        b, look, _, _, row, reset, five, week = self.weekly_stop()
        at = reset - 40000
        week.update(resets_at=reset + 604800)
        self.client.send.side_effect = TimeoutError()
        with self.assertRaisesRegex(w.Stop, "uncertain-delivery"):
            look(at)
        self.d = w.read(self.path)
        self.assertFalse(self.d.get("limit_notices"))
        ref, = self.d["pending"]
        week["resets_at"] += 604800
        self.assertEqual(look(at + 120), [])
        with patch.object(w.time, "time", return_value=at + 150):
            w.resolve(NS(ref=ref, verdict="delivered", mid=123), self.d, self.path)
            w.validate_patrol(self.d)
            self.assertEqual(self.d["limit_notices"]["Beta"]["windows"], {"seven_day": reset + 604800})
            with self.assertRaisesRegex(w.Stop, "invalid-limit-notices"):
                w.validate_patrol(dict(self.d, limit_notices={"Beta": dict(reset=reset, stamp=at, windows={"weekly": "bad"})}))

    def test_an_old_handoff_to_the_owner_cannot_swallow_the_actual_reset(self):
        b, look, _, matters, _, reset, _, _ = self.weekly_stop()
        key = "Beta:limit_over:%d" % reset
        self.d["events"][w.digest([key, reset])] = dict(id="0123456789abcdef", code="limit_over", agent="Beta",
            key=key, stamp=reset, action="continue", state="owner", route="direct", target="Alpha", since=reset+90)
        self.d["limit_sent"] = {"Beta": [reset - dt for dt in (15000, 12000, 8200)]}
        self.assertEqual(look(reset + 180), [("Beta", {"limit_over": 1})])
        self.assertEqual(matters()["limit_over"][1], "sent")
        self.d["events"].clear()  # temporarily unobservable after delivery
        self.assertEqual(look(reset + 210), [])
        self.assertEqual(look(reset + 8*3600), [])  # same reset even after the six-hour count expired


    def test_a_limit_stop_the_dashboard_forgets_holds_till_its_reset_and_then_its_member_is_told_to_go_on(self):
        """The dashboard says a member is stalled no more 24 hours on, or once a mail reaches it, though a week's limit holds
        (point 15 of the review plan, vvc 12-25): its matter was over, and it was taken for one at rest. Our record keeps the
        stop, and puts the dashboard's word back on its row until the member works again; the Board tells the rest."""
        week = BOARD.limit_reset(dict(act_state="stalled", stall_reason_code="usage_limit", stall_reset="2026-12-28 09:00 JST"))
        b, look, forget, matters = self.stopped_team()
        self.d.update(untested=["Beta"])
        self.assertEqual(look(5000), [])
        self.assertEqual({k: self.d["limit_stops"]["Beta"][k] for k in ("until", "at")}, {"until": week, "at": 4000})
        stalled = matters()["stalled"]
        forget(last_active=60000)  # a day on; and somebody looked at its terminal, which moves the dashboard's time (vvc: all seven)
        self.assertEqual(look(5000 + 90000), [])  # no test notice to one that cannot take it up
        self.assertEqual(matters()["stalled"], stalled)
        self.assertEqual(look(week + 200), [("Beta", {"limit_over": 1, "test_notice": 1})])  # the reset is past, and it has not moved
        self.assertEqual(look(week + 220), [])  # once
        b.live_states.return_value["Beta"].update(act_state="work", last_active=week + 300)  # it went on
        look(week + 900)
        self.assertEqual(self.d["limit_stops"], {})
        # (the looks above ran on a clock of their own: the record's times are put back to now's before it is checked)
        kept = dict(self.d, events={}, history=[], last_attempt=None, last_scan=None, last_mail=None, last_ok=None, unread=None,
                    unread_refs=None, limit_sent={}, limit_notices={}, seen_to={}, limit_stops={"Beta": {"until": week, "at": 4000, "reset": None}},
                    team_limit={"until": week})
        w.validate_patrol(kept)
        w.validate_patrol(dict(kept, team_limit={"until": week, "sticker_until": week - 1}))
        for bad in (dict(limit_stops={"Beta": {"until": "x", "at": 4000}}), dict(team_limit={"until": None}), dict(limit_stops=[]),
                    dict(team_limit={"until": week, "sticker_until": week - 300}), dict(team_limit={"until": week, "sticker_until": "old"}),
                    dict(limit_stops={"Beta": {"until": week, "at": 4000, "reset": 5}})):
            with self.subTest(bad=bad), self.assertRaisesRegex(w.Stop, "invalid-limit-stops"):
                w.validate_patrol(dict(kept, **bad))

    def test_a_post_that_ends_a_stop_restores_the_coordinator_and_peer_flags_in_that_scan(self):
        b = self.demo_board()
        stops = {"Alpha": dict(at=4000, until=8000, provider="antigravity")}
        for row in b.live_states.return_value.values():
            row.update(provider="antigravity", program="antigravity", last_active=4500)

        def scan(*args, live, **kwargs):
            stalled = live["Alpha"]["act_state"] == "stalled"
            if stalled:  # member_rows annotates a peer's prompt in place
                live["Beta"]["limit_question"] = True
            rows = [dict(agent="Alpha", acted_at=4500, turn=False, flags=[dict(code="stalled")] if stalled else []),
                    dict(agent="Beta", turn=False, flags=[])]
            items = [dict(agent="Beta", code="on_prompt", key="Beta:on_prompt", action="see", kind="owner",
                          limit=live["Beta"].get("limit_question"))]
            if not stalled:
                items.append(dict(agent="Alpha", code="unanswered", key="Alpha:unanswered:42", kind="wake", action="reply"))
            return items, rows, live, True, None

        b.scan_rounds.side_effect = scan
        with patch.object(w.time, "time", return_value=5000):
            found, ready, _, _ = w.scan(b, "demo", self.cfg, stops=stops)
            self.assertEqual(stops, {})
            self.assertIn("Alpha", ready)
            self.assertEqual({e["code"]: e.get("limit") for e in found.values()}, {"on_prompt": False, "unanswered": None})
            self.assertEqual(b.scan_rounds.call_count, 2)
            w.scan(b, "demo", self.cfg, stops=stops)
            self.assertEqual(b.scan_rounds.call_count, 3)  # only a recovery needs the second scan

    def test_news_sees_a_run_exit_after_a_plan_edit_alone_ends_a_stop(self):
        b = self.demo_board()
        b.rows_of_mail = lambda board, rows: rows
        b.resting_since, b.run_flags, b.member_runs = BOARD.resting_since, BOARD.run_flags, BOARD.member_runs
        b.live_states.return_value["Beta"].update(provider="antigravity", last_active=5200)
        log = self.path.parent / "sim.log"
        log.write_text("ALL_DONE exit=0\n")
        os.utime(log, (7000, 7000))
        start = BOARD.iso_time(3000)
        b.load.return_value[2]["members"]["Beta"]["runs"] = {"sim": dict(running="sim", running_since=start, log=str(log))}
        stops = {"Beta": dict(at=4000, until=9000, provider="antigravity")}
        b.read_history.return_value = [dict(by="Alpha", at=BOARD.iso_time(5100))]
        with patch.object(w.time, "time", return_value=7400):
            self.assertEqual(w.news(b, "demo", self.cfg["targets"], stops=stops), set())
            b.read_history.return_value.append(dict(by="Beta", at=BOARD.iso_time(5200)))
            expected = {("Beta:run_exited:sim", (start, None))}
            self.assertEqual(w.news(b, "demo", self.cfg["targets"]), expected)
            self.assertEqual(w.news(b, "demo", self.cfg["targets"], stops=stops), expected)
        self.assertIn("Beta", stops)  # a listen alone keeps no change

    def test_actions_in_the_first_five_seconds_do_not_end_a_stop(self):
        row = dict(running=True, act_state="wait", program="antigravity")
        roster = {"Beta": dict(desired="active")}
        with patch.object(w.time, "time", return_value=5000):
            for at, held in ((4000.4, True), (4005, True), (4005.1, False), (5001, True)):
                stops = {"Beta": dict(at=4000, until=8000, provider=BOARD.quota_of(row))}
                seen = w.stops_held(BOARD, stops, {"Beta": row}, roster, {"Beta": at})
                self.assertEqual((bool(stops), seen["Beta"]["act_state"]), (held, "stalled" if held else "wait"), at)


    def test_an_untracked_turn_ends_a_limit_stop_only_on_the_members_own_board_activity(self):
        for kind, action in (("antigravity", "post"), ("hermes", "plan"), ("codex", "roster")):
            with self.subTest(kind=kind):
                self.setUp()
                b, look, forget, matters = self.stopped_team(program=kind, harness_kind=kind, provider=kind)
                look(5000)
                reset = self.d["limit_stops"]["Beta"]["until"]
                forget(last_active=reset + 180)
                record = b.load.return_value[2]["members"]["Beta"]
                record.update(updated_at=BOARD.iso_time(reset + 120))  # a change by the coordinator is no proof
                self.d["limit_sent"] = {"Beta": [reset + t for t in (100, 120, 140)]}
                look(reset + 200)
                self.assertEqual(matters()["limit_over"][1], "owner")
                if action == "roster":
                    record["self_updated_at"] = BOARD.iso_time(reset + 180)
                else:
                    rows = b.scan_rounds.return_value[1]
                    next(r for r in rows if r["agent"] == "Beta")["acted_at"] = reset + 180
                self.assertEqual(look(reset + 260), [])
                self.assertNotIn("Beta", self.d["limit_stops"])
                self.assertNotIn("limit_over", matters())
                self.assertEqual(look(reset + 400), [])
                self.assertNotIn("limit_over", matters())


    def test_a_dsh_terminal_touch_cannot_cancel_a_stop(self):
        now = 50000
        record = self.path.parent / "session.jsonl.zstd"
        record.touch()
        row = dict(program="dsh", harness_kind="dsh", provider="opencode-go", running=True, act_state=None,
                   transcript_path=str(record), last_active=now - 4, history_binding="bound", observation={"state": "observed"})

        def look(stamp, stopped=now - 3600, **extra):
            os.utime(record, (stamp, stamp))
            stops = {"Beta": dict(at=stopped, until=now + 5000, provider="opencode-go")}
            live = BOARD.mid_turn(BOARD.by_its_turns(dict(row, **extra)), now)
            with patch.object(w.time, "time", return_value=now):
                seen = w.stops_held(BOARD, stops, {"Beta": live}, {"Beta": dict(desired="active")})
            return seen["Beta"]["act_state"], bool(stops)

        self.assertEqual(look(now - 7200), ("stalled", True))
        self.assertEqual(look(now - 4), ("work", False))
        # The last write can still be the turn that hit the limit. Inferred work uses the same grace as a wait.
        self.assertEqual(look(now - 8, stopped=now - 5), ("work", True))
        self.assertEqual(look(now - 4, stopped=now - 4 - w.LIMIT_MOVED), ("work", True))
        self.assertEqual(look(now - 4, stopped=now - 5 - w.LIMIT_MOVED), ("work", False))
        self.assertEqual(look(now - 7200, act_state="work"), ("work", False))
        self.assertEqual(look(now - 7200, live="⠐ running"), ("work", False))
        self.assertEqual(look(now - 7200, history_binding="unbound"), ("work", True))
        self.assertEqual(look(now - 7200, transcript_path=str(record.parent)), ("work", True))

    def test_a_forgotten_stop_ends_with_its_members_work_a_new_start_or_an_early_reset(self):
        """Its own last turn says that it went on, not a time that moves with its terminal; one started anew or switched to
        another provider is another matter; and a limit that is reset early is seen while the dashboard says nothing more."""
        for change, on in ((dict(last_active=4600), True), (dict(last_active=4600, by_turns=True), False), (dict(last_active=4100, by_turns=True), True),
                           (dict(created=4300), False), (dict(created=3000), True), (dict(provider="other"), False), (dict(running=None), True)):
            with self.subTest(change=change):
                self.setUp()
                b, look, forget, matters = self.stopped_team()
                look(5000)
                forget(**change)
                look(95000)
                self.assertEqual("Beta" in self.d["limit_stops"], on)
                self.assertEqual("stalled" in matters(), on and change.get("running", True) is True)
        self.setUp()
        b, look, forget, matters = self.stopped_team(stall_reset=None)  # dsh quotes no reset: its limits tell, as the dashboard read them
        b.limit_until = lambda row, now=None: 2e9 if not row.get("limit_back") else None
        look(5000)
        forget()
        look(95000)
        self.assertEqual([code for code in matters()], ["stalled"])
        b.limits_back = lambda live, members: {who: dict(row, limit_back=True) if row["act_state"] == "stalled" else row for who, row in live.items()}
        self.assertEqual(look(100000), [("Beta", {"limit_over": 1})])  # room again, long before its time
        told = matters()["limit_over"]
        self.assertEqual((look(100020), matters()["limit_over"]), ([], told))  # one matter, told once

    def test_test_notice_deadline_starts_at_the_first_observed_recovery(self):
        self.d["timeout"] = 1800
        event = {"test": dict(agent="Beta", route="coordinator", code="test_notice", key="Beta:test_notice", stamp=2, action="sample")}
        ready = {"Alpha", "Beta"}
        def look(now, present=ready, stopped=()):
            return w.advance(self.d, event, present, self.cfg, now, stopped=stopped)
        self.assertEqual(look(1000), {"Beta": ["test"]})
        with patch.object(w.time, "time", return_value=1000):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Beta", ["test"])
        self.assertEqual(look(1300, {"Alpha"}, {"Beta"}), {})
        w.save(self.path, self.d)
        self.d = w.read(self.path)
        self.assertEqual(look(3100), {})
        self.assertEqual(look(3999), {})
        self.assertEqual(look(4000), {"Alpha": ["test"]})


    def test_a_test_notice_is_not_late_in_the_look_that_finds_its_readers_limit_back(self):
        """Its time was counted from the last look in the stop, up to 30 minutes before: the look that found the limit back
        passed it on at once, and the coordinator's own went on the owner's sticker, as the team was only being told to go on."""
        week = BOARD.limit_reset(dict(act_state="stalled", stall_reason_code="usage_limit", stall_reset="2026-12-28 09:00 JST"))
        b, look, forget, matters = self.stopped_team()
        stop = {k: v for k, v in b.live_states.return_value["Beta"].items() if k == "act_state" or k.startswith("stall_")}
        forget(last_active=900)  # at rest, before any limit
        self.d.update(untested=["Beta"])
        self.assertEqual(look(3900), [("Beta", {"test_notice": 1})])
        b.live_states.return_value["Beta"].update(stop, last_active=4000)
        look(4060)
        self.assertEqual(look(week + 200), [("Beta", {"limit_over": 1})])
        self.assertEqual(matters()["test_notice"][1], "sent")

    def test_a_short_unquoted_reset_waits_through_quota_loss_and_the_grace_period(self):
        b, look, _, matters = self.stopped_team(stall_reset=None, provider="opencode-go")
        b.limit_until = BOARD.limit_until
        row = b.live_states.return_value["Beta"]
        bucket = dict(id="daily", remaining_percent=0, value_status="current", resets_at=11200)
        data = dict(providers=[dict(provider="opencode-go", status="ok", buckets=[bucket])])
        with patch.dict(BOARD.QUOTAS_KEPT, data=data):
            self.assertTrue(BOARD.limit_soon(row, 5000))
            look(5000)
            self.assertEqual(matters()["stalled"][1], "detected")
            self.assertEqual(self.d["limit_stops"]["Beta"]["until"], 11200)
            with patch.dict(BOARD.QUOTAS_KEPT, data=None):
                look(6000)
                look(11200 + BOARD.LIMIT_GRACE - 1)
                self.assertEqual(matters()["stalled"][1], "detected")
                self.assertEqual(look(11200 + BOARD.LIMIT_GRACE), [("Beta", {"limit_over": 1})])
            bucket.update(resets_at=4000 + BOARD.LIMIT_NEAR + 1)
            self.assertFalse(BOARD.limit_soon(row, 5000))
            bucket.update(resets_at=11200, value_status="previous")
            self.assertFalse(BOARD.limit_soon(row, 5000))


    def test_a_newer_quota_can_extend_a_saved_reset_even_on_the_first_look(self):
        stops = {"Beta": dict(at=4000, until=8000, provider="opencode-go")}
        roster = {"Beta": dict(desired="active")}
        row = dict(program="dsh", provider="opencode-go", running=True, act_state="stalled", stall_at=4000,
                   stall_reason_code="usage_limit")
        data = dict(providers=[dict(provider="opencode-go", status="ok", buckets=[
            dict(id="weekly", remaining_percent=0, resets_at=12000, value_status="current")])])
        for answer, over in ((data, None), (None, 4000)):
            with patch.object(w.time, "time", return_value=9000), patch.dict(BOARD.QUOTAS_KEPT, at=None, data=None), \
                    patch.object(BOARD, "read_quotas", return_value=answer):
                live = w.stops_held(BOARD, dict(stops), {"Beta": row}, roster)
                checked = BOARD.limits_back(live, {"members": roster})
                self.assertEqual(BOARD.limit_over(checked["Beta"]), over)
                self.assertNotIn("limit_back", row)


    def test_a_still_stalled_member_uses_its_saved_reset_through_the_last_send_check(self):
        for text in (None, "in one hour"):
            with self.subTest(text=text):
                self.setUp()
                b, look, _, _ = self.stopped_team(stall_reset=text, provider="opencode-go")
                self.d["limit_stops"] = {"Beta": dict(at=4000, until=8000, provider="opencode-go", reset=text)}
                self.assertEqual(look(8000 + w.TEAM_GRACE - 1), [])
                self.assertEqual(look(8000 + w.TEAM_GRACE), [("Beta", {"limit_over": 1})])
                self.assertNotIn("limit_back", b.live_states.return_value["Beta"])
                b.live_states.return_value["Beta"]["stall_at"] = 9100  # a distinct stop without a known reset
                self.assertEqual(look(9300), [])
                self.assertNotIn("Beta", self.d["limit_stops"])


    def test_a_reset_in_words_cannot_hide_a_known_bucket_reset(self):
        roster = {"Beta": dict(desired="active")}
        live = {"Beta": dict(program="codex", running=True, act_state="wait")}
        until = 50000
        data = dict(providers=[dict(provider="codex", status="ok",
                                    buckets=[dict(id="weekly", remaining_percent=0, resets_at=until, value_status="current")])])
        row = dict(live["Beta"], act_state="stalled", stall_reason_code="usage_limit", stall_at=1000, stall_reset="in one hour")
        stops = {}
        with patch.dict(BOARD.QUOTAS_KEPT, data=data), patch.object(w.time, "time", return_value=2000):
            w.stops_noted(BOARD, stops, {"Beta": row}, roster)
        self.assertEqual(stops["Beta"]["until"], until)
        for text in ("in one hour", None):  # a record written before this change as well
            stops["Beta"]["reset"] = text
            for when, over in ((until + w.TEAM_GRACE - 1, None), (until + w.TEAM_GRACE, 1000)):
                with patch.object(w.time, "time", return_value=when):
                    held = w.stops_held(BOARD, stops, live, roster)
                    self.assertEqual(BOARD.limit_over(held["Beta"]), over)
        stops["Beta"]["reset"] = "2026-12-28 09:00 JST"
        with patch.object(w.time, "time", return_value=until + w.TEAM_GRACE):
            self.assertIsNone(BOARD.limit_over(w.stops_held(BOARD, stops, live, roster)["Beta"]))

    def test_a_forgotten_stop_is_told_of_though_no_matter_was_open(self):
        """The watcher was in shadow while the dashboard still said so: gone active, nobody was told why its member lay still."""
        b, look, forget, matters = self.stopped_team()
        self.d["mode"] = "shadow"
        b.watcher_summary.return_value = dict(mode="shadow", scope="instance", instance="test")
        look(5000)
        forget()
        self.d.update(mode="active", events={}, untested=["Beta"])
        self.d.pop("trial", None)
        b.watcher_summary.return_value = dict(mode="active", scope="instance", instance="test")
        for at in (95000, 97000, 99000):
            look(at)
        self.assertEqual(matters()["stalled"][1], "owner")
        summary = dict(attention=True, switching=False, mode="active", clock=False, overdue=False, failures=0, unread=0)
        self.assertEqual([key.split(":")[0] for key in w.troubles(summary, self.d)], ["event"])  # and no "never seen at rest"

    def test_a_team_sticker_keeps_its_key_across_reset_jitter_but_uses_the_latest_time(self):
        boundary = 1798431600
        summary = dict(attention=True, switching=False, mode="active", clock=False, overdue=False, failures=0, unread=0)
        members = {"members": {"Alpha": {"desired": "active"}}}

        def key(state):
            with patch.object(w.time, "time", return_value=boundary - 600):
                return next(iter(w.troubles(summary, state)))

        def at(offset):
            return key(dict(events={}, pending={}, team_limit={"until": boundary + offset}))

        self.assertEqual(at(-.2), at(.2))
        state = dict(events={}, pending={})
        for offset in (-.2, .2, -.8, 1, 294, 300):
            until = boundary + offset
            w.team_limit(state, {"a": dict(agent="Alpha", code="stalled", limit=True, until=until)}, members, boundary - 600)
            self.assertEqual(state["team_limit"]["until"], until)
            self.assertEqual(key(state), at(-.2) if offset < 300 else at(300))
        self.assertNotEqual(at(-.2), at(300))


    def test_a_whole_team_at_a_limit_is_one_line_on_the_sticker_till_its_reset(self):
        """vvc 12-25: the whole team stopped at a week's limit for the night, and the watcher had to be turned off by hand.
        It looks on (only a look sees the reset come); the sticker says it once, under one key, and holds back what only
        follows from it till the reset. What only a person can do is said all the same."""
        d, now = {}, float(round(time.time()))  # integer-second resets keep their historical minute
        members = {"members": {"Alpha": dict(desired="active"), "Beta": dict(desired="active"), "Gone": dict(desired="left")}}
        found = {"a": dict(agent="Alpha", code="stalled", limit=True, until=now + 7200.),
                 "b": dict(agent="Beta", code="on_prompt", limit=True, until=now + 3600.)}
        w.team_limit(d, found, members, now)
        self.assertEqual(d["team_limit"], {"until": now + 7200.})
        w.team_limit(d, dict(found, a=dict(found["a"], until=None), b=dict(found["b"], until=None)), members, now + 7230)  # just gone by
        self.assertEqual(d["team_limit"], {"until": now + 7200.})
        for others in ({"a": found["a"]}, dict(found, b=dict(found["b"], until=None)), dict(found, b=dict(found["b"], until=now - 1))):
            team = dict(d)
            w.team_limit(team, others, members, now)  # one goes on, or its reset is not known (or gone by): not the whole team
            self.assertNotIn("team_limit", team)
        event = lambda n, who, code, **more: dict(agent=who, code=code, state="owner", since=100 + n, id="%016x" % n, route="owner",
                                                  key="%s:%s" % (who, code), stamp=1, action="see", **more)
        events = {str(n): e for n, e in enumerate([event(1, "Alpha", "stalled", limit=True, until=now + 7200.),
                                                   event(2, "Beta", "stalled", limit=True, until=now + 3600.),
                                                   event(3, "Beta", "unanswered"), event(4, "Beta", "mail_blocked")])}
        state = dict(pending={}, events=events, last_ok=now, team_limit=d["team_limit"])
        summary = dict(attention=True, switching=False, mode="active", clock=False, overdue=False, failures=0, unread=0)
        found = w.troubles(summary, state)
        self.assertEqual(list(found), ["limits:team:%d" % (int(now + 7200) // 60), "event:%016x" % 4])
        self.assertTrue(found["limits:team:%d" % (int(now + 7200) // 60)].startswith("チームの全員が利用枠の上限で止まっています（"))
        state["unread"] = dict(by="Alpha", n=2, first=now - 5000, second=now - 3000)  # the coordinator is stopped too: it could not take them up
        self.assertEqual(list(w.troubles(dict(summary, unread=2), state)), list(found))
        state["team_limit"] = {"until": now - 60}  # just gone by: the look that sees it is a minute away
        self.assertEqual(list(w.troubles(dict(summary, unread=2), state)), ["limits:team:%d" % (int(now - 60) // 60), "event:%016x" % 4])
        state["team_limit"] = {"until": now - w.TEAM_GRACE - 60}  # its limits cannot be read: they are told to go on about now (stops_held)
        self.assertEqual(list(w.troubles(dict(summary, unread=2), state)), ["limits:team:%d" % (int(now - w.TEAM_GRACE - 60) // 60), "event:%016x" % 4])
        state["team_limit"] = {"until": now - w.TEAM_GRACE - 301}  # what follows from the stop is told as before
        self.assertEqual(sorted(w.troubles(summary, state)), ["event:%016x" % n for n in (1, 2, 3, 4)])

    def test_a_test_notice_brings_a_look_forward_once_its_reader_rests(self):
        """vvc 12-25: a dsh member, at work nearly all the time, got its test notice one to three hours late, as only the
        next regular look found it at rest. A rest is news now, for one still to be tested."""
        live = {"Alpha": dict(running=True, act_state="work", last_active=100), "Beta": dict(running=True, act_state="wait", last_active=100),
                "Gamma": dict(running=True, act_state="wait", last_active=100)}
        members = {"members": {"Alpha": dict(desired="active"), "Beta": dict(desired="active"),
                               "Gamma": dict(desired="active", wake="bcc-only")}}
        b = NS(load=Mock(return_value=("folder", dict(coordinator="Alpha"), members, {})), read_rounds=Mock(return_value={}),
               live_states=Mock(return_value=live), rows_of_mail=lambda board, rows: rows, limits_back=lambda rows, members: rows,
               limit_over=lambda row, now: None, resting_since=BOARD.resting_since, member_runs=BOARD.member_runs,
               run_flags=Mock(return_value=[]), standstill=Mock(return_value=None), limit_soon=lambda row, now: False)
        targets = {"Alpha": 1, "Beta": 2, "Gamma": 3}
        self.assertEqual(w.news(b, "demo", targets), set())  # nobody to test
        self.assertEqual(w.news(b, "demo", targets, ["Alpha", "Beta", "Gamma"]), {("Beta:test_notice", 2)})  # at work, kept from waking
        self.assertFalse(w.heard(self.d, ("Beta:test_notice", 2)))
        members["members"]["Alpha"].update(wake="bcc-only")  # it gets no test notice either (can_receive)
        live["Alpha"].update(act_state="wait")
        self.assertEqual(w.news(b, "demo", targets, ["Alpha", "Gamma"]), set())
        # One that a limit stopped, which the dashboard has forgotten, does not rest; its reset is news.
        b.limit_over, b.quota_of, b.LIMIT_SETTLE = BOARD.limit_over, BOARD.quota_of, BOARD.LIMIT_SETTLE
        b.limit_reset, b.limit_until = BOARD.limit_reset, BOARD.limit_until
        stops = {"Beta": dict(until=time.time() + 9000, at=100, reset=time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + 9000)), provider=None)}
        self.assertEqual(w.news(b, "demo", targets, ["Beta"], stops), set())
        over = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() - 300))
        [(key, stamp)] = w.news(b, "demo", targets, ["Beta"], {"Beta": dict(stops["Beta"], reset=over)})
        self.assertEqual((key, list(stops)), ("Beta:limit_over:%d" % stamp, ["Beta"]))

    def test_the_sticker_leads_with_who_a_usage_limit_stopped_in_one_line(self):
        """vvc, 12-25: four of seven stopped at a week's limit, and the sticker led with a test notice instead."""
        until = time.mktime((2026, 12, 28, 9, 0, 0, 0, 0, -1))
        stalled = lambda n, who, **more: dict(agent=who, code="stalled", state="owner", since=100 + n, id="%016x" % n, route="owner",
                                             action="%s is stalled (the last turn stopped at the usage limit): …" % who, **more)
        events = {str(n): stalled(n, who, limit=True, until=until)
                  for n, who in enumerate(("GreenArchimedes", "PurpleEuler", "CreamVesalius", "SilentPauling"))}
        events["e"] = stalled(9, "NoblePasteur", limit=False, until=None)  # an error, not a limit: as before
        events["t"] = dict(agent="CloudyDirac", code="test_notice", state="detected", since=50, id="%016x" % 20,
                           route="coordinator", action="a test", held=0)
        events["u"] = dict(agent="CloudyDirac", code="unanswered", state="owner", since=60, id="%016x" % 21,
                           route="coordinator", action="read #17347")
        state = dict(events=events, pending={}, last_ok=50 + w.TEST_UNSENT)
        summary = dict(invalid=False, switching=False, mode="active", clock=False, overdue=False, failures=0, resting=False)
        found = w.troubles(summary, state)
        line = "GreenArchimedes、PurpleEuler ほか 2 体が利用枠の上限で止まっています（12/28 9:00 に戻る見込み）"
        self.assertEqual(list(found.values())[:4], [line] * 4)
        self.assertEqual(list(found)[4:], ["unsent:%016x" % 20, "event:%016x" % 9, "event:%016x" % 21])
        self.assertEqual(found["event:%016x" % 9], "NoblePasteur が利用枠かエラーで止まっています")
        question, detail = w.sticker_words("vvc", list(found.values()))
        self.assertEqual(question, "掲示板 vvc：" + line + "（ほか 3 件）")
        self.assertEqual(detail.count("利用枠の上限で止まっています"), 0)  # said once, in the headline
        # One name, two times, none known.
        self.assertEqual(w.limit_words([events["1"]]), "PurpleEuler が利用枠の上限で止まっています（12/28 9:00 に戻る見込み）")
        later = dict(events["2"], until=until + 3600 * 5 + 30)
        self.assertEqual(w.limit_words([events["1"], later]),
                         "PurpleEuler、CreamVesalius が利用枠の上限で止まっています（12/28 9:00〜12/28 14:00 に戻る見込み）")
        self.assertEqual(w.limit_words([dict(events["1"], until=None)]), "PurpleEuler が利用枠の上限で止まっています")
        # Claude Code's question at a limit comes right after them, before what is not a limit.
        events["p"] = dict(agent="RedLeeuwenhoek", code="on_prompt", state="owner", since=1, id="%016x" % 22, route="owner",
                           action="RedLeeuwenhoek waits at a prompt in its terminal", limit=True)
        self.assertEqual(list(w.troubles(summary, state))[4], "event:%016x" % 22)

    def test_a_new_unanswered_matter_waits_an_hour_after_its_reader_saw_to_the_last(self):
        """vvc, 12-25: each post taken off by itself raised the next matter, four notices in 40 minutes for one member."""
        matter = {"u": dict(agent="Beta", route="coordinator", code="unanswered", key="Beta:unanswered", action="read #42")}
        self.assertEqual(w.advance(self.d, matter, self.ready, self.cfg, 1000), {"Alpha": ["u"]})
        with patch.object(w.time, "time", return_value=1000):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", ["u"])
        self.d = w.read(self.path)
        w.begin(self.d, {"u": self.d["events"]["u"]}, "Alpha", 1100)  # taken up
        self.assertEqual(w.advance(self.d, {}, self.ready, self.cfg, 1200), {})  # its posts taken off: over
        self.assertFalse(self.d["events"])
        self.assertEqual(w.advance(self.d, matter, self.ready, self.cfg, 1300), {})  # the member's next post, too soon after
        self.assertEqual(w.advance(self.d, matter, self.ready, self.cfg, 1200 + w.ACK_QUIET - 1), {})
        self.assertEqual(w.advance(self.d, matter, self.ready, self.cfg, 1200 + w.ACK_QUIET), {"Alpha": ["u"]})
        # One that was over without being taken up (the member answered by itself) leaves no quiet.
        self.d = dict(events={}, pending={}, timeout=60, history=[])
        self.assertEqual(w.advance(self.d, matter, self.ready, self.cfg, 1000), {"Alpha": ["u"]})
        self.assertEqual(w.advance(self.d, {}, self.ready, self.cfg, 1100), {})
        self.assertEqual(w.advance(self.d, matter, self.ready, self.cfg, 1200), {"Alpha": ["u"]})


class OneMatterForEachMember(unittest.TestCase):
    """Review 15 (PlumFermi, 12-25): posts that came after the coordinator saw to a member's first ones are another matter,
    the deadline of one that waited out the quiet begins after it, a test notice waits while a limit holds its reader, and
    what the owner put away comes last on the next sticker. Tests' setUp and sticker helpers are borrowed."""
    setUp = Tests.setUp
    installed, stickers, guard, shown = Tests.installed, Tests.stickers, Tests.guard, Tests.shown

    def matter(self, *ids):
        return {"u": dict(agent="Beta", route="coordinator", code="unanswered", key="Beta:unanswered", action="read %s" % (ids,), ids=list(ids))}

    def look(self, at, *ids, ready=None):
        return w.advance(self.d, self.matter(*ids) if ids else {}, self.ready if ready is None else ready, self.cfg, at)

    def taken(self, at, *ids):
        self.assertEqual(self.look(at, *ids), {"Alpha": ["u"]})
        with patch.object(w.time, "time", return_value=at):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", ["u"])
        self.d = w.read(self.path)
        w.begin(self.d, {"u": self.d["events"]["u"]}, "Alpha", at + 5)
        return self.d["events"]["u"]["id"]

    def test_posts_that_came_after_its_reader_saw_to_the_first_are_another_matter(self):
        first = self.taken(1000, 101, 102)
        self.assertEqual(self.look(1050, 102, 103), {})  # one of those it told of is left: the same matter
        self.assertEqual(self.d["events"]["u"]["id"], first)
        self.assertEqual(self.look(1100, 103), {})  # none of them is: over, and the next waits its hour
        event = self.d["events"]["u"]
        self.assertEqual((event["id"] != first, event["state"], self.d["history"][-2]["state"]), (True, "detected", "resolved"))
        for at in (1300, 1100 + w.ACK_QUIET - 1):  # long past the deadline of the first, and never the owner's
            self.assertEqual(self.look(at, 103, 104), {})
            self.assertEqual(self.d["events"]["u"]["state"], "detected")
        self.assertEqual(self.look(1100 + w.ACK_QUIET, 103, 104), {"Alpha": ["u"]})

    def test_a_matter_with_the_owner_or_dismissed_does_not_swallow_what_comes_after(self):
        for state in ("owner", "dismissed"):
            with self.subTest(state):
                self.d.update(events={}, history=[], pending={})
                self.taken(1000, 101)
                w.record(self.d, self.d["events"]["u"], state, 1200)
                self.assertEqual(self.look(1300, 101, 102), {})
                self.assertEqual(self.d["events"]["u"]["state"], state)
                self.look(1400, 102)
                self.assertEqual(self.d["events"]["u"]["state"], "detected")
                self.assertEqual(self.look(1400 + w.ACK_QUIET, 102), {"Alpha": ["u"]})

    def test_a_matter_seen_to_without_taking_it_up_does_not_hand_its_deadline_on(self):
        self.assertEqual(self.look(1000, 101), {"Alpha": ["u"]})
        with patch.object(w.time, "time", return_value=1000):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Alpha", ["u"])
        self.d = w.read(self.path)
        self.assertEqual(self.look(1059, 101, 102), {})
        self.assertEqual(self.d["events"]["u"]["ids"], [101, 102])  # what its reader sees, should it take it up now
        self.assertEqual(self.look(1100, 103), {"Alpha": ["u"]})  # told of the new one, not the owner
        self.assertEqual(self.d["events"]["u"]["state"], "detected")

    def test_what_is_left_undone_of_a_matter_still_goes_to_the_owner(self):
        self.taken(1000, 101, 102)
        self.assertEqual(self.look(1005 + 119, 102), {})
        self.assertEqual(self.d["events"]["u"]["state"], "acknowledged")
        self.assertEqual(self.look(1005 + 120, 102, 103), {})  # twice the deadline (60 s here) after it was taken up
        self.assertEqual(self.d["events"]["u"]["state"], "owner")

    def test_the_deadline_of_what_waited_out_the_quiet_begins_after_it(self):
        self.taken(1000, 101)
        self.look(1100)
        over = 1100 + w.ACK_QUIET
        self.look(1200, 102)
        self.assertEqual(self.look(over + 10, 102, ready=set()), {})  # the coordinator cannot be reached at just that look
        self.assertEqual(self.d["events"]["u"]["state"], "detected")
        self.assertEqual(self.look(over + 50, 102), {"Alpha": ["u"]})
        self.look(over + 61, 102, ready=set())  # nor for the whole deadline
        self.assertEqual(self.d["events"]["u"]["state"], "owner")

    def test_a_test_notice_that_went_out_waits_while_a_usage_limit_holds_its_reader(self):
        notice = {"t": dict(agent="Beta", route="coordinator", code="test_notice", key="Beta:test_notice", stamp=11, action="a test")}
        go = lambda at, **more: w.advance(self.d, notice, self.ready, self.cfg, at, **more)
        self.assertEqual(go(100), {"Beta": ["t"]})
        with patch.object(w.time, "time", return_value=100):
            w.dispatch(self.client, self.cfg, self.d, self.path, "Beta", ["t"])
        self.d = w.read(self.path)
        for at in (131, 500, 5000):
            self.assertEqual(go(at, stopped={"Beta"}), {})
            self.assertEqual(self.d["events"]["t"]["state"], "sent")
        self.assertEqual(go(5029), {})  # first observed recovery, half a deadline to take it up from now
        self.assertEqual(go(5030), {})
        self.assertEqual(go(5058), {})
        self.assertEqual(go(5059), {"Alpha": ["t"]})

    def test_what_the_owner_has_put_away_comes_last_on_the_next_sticker(self):
        self.stickers()
        self.guard(("not_running", "Alpha"))
        next(iter(self.ledger.values()))["state"] = "dismissed"
        self.guard(("not_running", "Alpha"))
        self.guard(("not_running", "Alpha"), ("on_prompt", "Beta"))
        self.assertEqual(self.shown(), ["掲示板 demo：Beta が画面で答えを待っています（ほか 1 件）"])


if __name__ == "__main__":
    unittest.main()
