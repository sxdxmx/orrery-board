#!/usr/bin/env python3
"""Disposable instance-scope Mail integration test. Never connects to an existing Mail.
Supply trusted checkouts and a Python environment with Mail's dependencies.
"""
import argparse
import contextlib
from datetime import datetime
import http.server
import json
import plistlib
import os
from pathlib import Path
import runpy
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"bin"))
import boardwatcher as bw

HOST = "127.0.0.1"
TARGET = "LocalRecipient"
# The real Mail server, but for the one thing that would reach out of the test: the Mac app that draws stickers.
START = """import runpy, sys
from pathlib import Path
from agentstack_mail import peer_stickers
peer_stickers.HELPER = Path("/nonexistent/orrery-annotate")
sys.argv[0] = "agentstack_mail.cli"
runpy.run_module("agentstack_mail.cli", run_name="__main__")
"""


class Dashboard(http.server.BaseHTTPRequestHandler):
    """Only the dashboard, including its mail views, is simulated."""
    activity = "wait"
    healthy = True
    instance = None
    roster_instance = None
    recipient_instance = None
    version_down = False
    project_mode = False
    unknown = None
    omitted = None
    unknown_program = None
    local_model = None
    status = "green"
    edge_failure = False
    switch_on_topic = False
    board_post = None
    mail_ids = {}
    record = None  # the worker's conversation record (dsh)
    health_reads = 0
    quotas = None
    rested = None  # since when both agents have waited at their prompts
    working = False  # whether the worker is in a turn

    def do_GET(self):
        if not self.healthy or self.path == "/api/version" and self.version_down:
            return self.send_error(503)
        scope = ({"scope_mode": "instance", "mail_instance_id": self.instance}
                 if self.instance and not self.project_mode else {"scope_mode": "project"})
        if self.path == "/api/version":
            reply = dict(scope, api=85)
        elif self.path == "/api/agents":
            reply = dict(scope, agents=[])
            if self.roster_instance:
                reply["mail_instance_id"] = self.roster_instance
            for name in (TARGET, "LocalWorker"):
                if name == self.omitted:
                    continue
                row = dict(name=name, category="agent", running=True, mail_linked=True,
                           act_state=self.activity if name == TARGET else "work" if self.working else "wait")
                if self.rested:
                    row["last_active"] = self.rested
                if scope["scope_mode"] == "instance":
                    known = name in self.mail_ids and name != self.unknown
                    row.update(mail_instance_id=self.recipient_instance or self.instance,
                               mail_agent_id=self.mail_ids.get(name),
                               observation=dict(state="observed" if known else "unknown",
                                                reason=None if known else "unobserved"))
                if name == self.unknown_program:
                    row["program"] = ""
                elif name == self.local_model:
                    row.update(harness_kind="dsh", provider="strata")
                elif self.record and name == "LocalWorker":
                    row.update(harness_kind="dsh", transcript_path=self.record)
                elif self.quotas is not None:
                    row["program"] = "claude-code" if row["name"] == TARGET else "codex-cli"
                reply["agents"].append(row)
        elif self.path == "/api/quotas":
            reply = {"providers": self.quotas}
        elif self.path == "/api/mail-watcher-health":
            Dashboard.health_reads += 1
            reply = {"ok": True, "status": self.status, "watcher_running": True, "signal_sessions_known": True,
                     "blocked_recipients": [], "stalled_recipients": [], "stuck_recipients": []}
        elif self.path.startswith("/api/edge-messages?") and self.edge_failure:
            reply = {"ok": False, "error": "unavailable"}
        elif self.path.startswith("/api/mail/topic?") and self.switch_on_topic:
            Dashboard.roster_instance = self.instance + "-other"
            reply = {"ok": True, "messages": [dict(id=331, sender=TARGET, subject="test", body_md="check",
                                                   ts_unix=time.time()-7200, recipients=[dict(name="LocalWorker", kind="to")])]}
        elif self.path.startswith("/api/mail/topic?") and self.board_post:
            # This board has just one recipient. Show what reached its inbox, with the dashboard's whole seconds.
            post = self.board_post
            stamp = datetime.fromisoformat(post["created_ts"].replace("Z", "+00:00"))
            reply = dict(ok=True, topic=post["topic"], messages=[dict(
                id=post["id"], ts_unix=int(stamp.timestamp()), sender=post["from"], subject=post["subject"],
                body_md=post["body_md"], recipients=[dict(name=TARGET, kind=post["kind"])])])
        elif self.path.startswith(("/api/edge-messages?", "/api/mail/topic?")):
            reply = {"ok": True, "messages": []}
        else:
            return self.send_error(404)
        if self.path.startswith("/api/mail/topic?"):
            reply.update(has_more=False, next_before_id=reply["messages"][-1]["id"] if reply["messages"] else None)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(reply).encode())

    def log_message(self, *args):
        pass


def check(value, msg):
    if not value:
        raise AssertionError(msg)


@contextlib.contextmanager
def server(args, env, port, scope="instance"):
    base = Path(env["HOME"])
    check(port not in (18765, 8770) and port > 0, "reserved port")
    check(env["AGENTSTACK_MAIL_DATABASE_URL"] == "sqlite+aiosqlite:///" +
          str(base/".agentstack/mail/storage.sqlite3"), "unsafe Mail database")
    log = base/"server.log"
    with log.open("wb") as out:
        proc = subprocess.Popen([args.mail_python, "-B", "-c", START, "--host", HOST,
                                 "--port", str(port)], cwd=base, stderr=out, stdout=out, env=env)
        try:
            for _ in range(240):
                check(proc.poll() is None, "Mail failed to start. Check pinned version and dependencies.")
                if b"Uvicorn running" in log.read_bytes():
                    break
                time.sleep(.15)
            else:
                raise TimeoutError("Mail startup")
            mail = bw.Mail(port)
            h = mail.call("health_check")
            check(h["database_url"] == "sqlite+aiosqlite:///" + str(base/".agentstack/mail/storage.sqlite3"),
                  "Refusing non-test database")
            check(h["status"] == "ok" and h["scope_mode"] == scope and h["http_port"] == port,
                  "unexpected Mail scope or port")
            yield mail
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def initialize_instance(args, env, project, port):
    """Use the installer for this empty, stopped test server, never an existing installation."""
    home = Path(env["HOME"])
    root = home/".agentstack"
    init = args.mail_src.resolve().parents[2]/"scripts/lib/fresh_instance_scope.py"
    check(init.is_file(), "fresh_instance_scope.py missing from Telemetry checkout")
    result = subprocess.run([args.mail_python, "-B", str(init), "--home", str(root),
                             "--mail-db", str(root/"mail/storage.sqlite3"), "--project-key", str(project),
                             "--mcp-url", "http://%s:%d/mcp" % (HOST, port), "--runtime-dir", str(root/"runtime")],
                            cwd=home, env=env, capture_output=True, timeout=45)
    check(result.returncode == 0 and b"initialized instance scope" in result.stdout, "fresh scope initialization")


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--mail-src", type=Path, required=True, help="packages/agentstack_mail/src")
    parser.add_argument("--mail-python", default=sys.executable)
    parser.add_argument("--extra-lib", type=Path, help="optional local directory of installed dependencies")
    args = parser.parse_args()
    os.environ.pop("AGENTSTACK_RUNTIME_DIR", None)  # never the real folder of the session that runs this
    board = str(ROOT/"bin/orrery-board")
    check(os.access(board, os.X_OK), "Board must be executable")
    source = args.mail_src.resolve()
    check((source/"agentstack_mail/cli.py").is_file(), "Mail source not found")
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="bw-") as temp, \
            http.server.HTTPServer((HOST, 0), Dashboard) as dashboard:
        home = Path(temp).resolve()
        (home/".agentstack/mail").mkdir(parents=True)
        project = home/"demo-work"
        project.mkdir()
        path = str(source) + (os.pathsep + str(args.extra_lib.resolve()) if args.extra_lib else "")
        env = dict(HOME=str(home), PATH=os.environ["PATH"], TMPDIR=str(home),
                   ORRERY_BOARD_HOME=str(home/"registry"),
                   ORRERY_BOARD_DASHBOARD="http://%s:%d" % dashboard.server_address,
                   PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
        mail_env = dict(env, PYTHONPATH=path, AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true",
                        AGENTSTACK_MAIL_LLM_ENABLED="false", AGENTSTACK_MAIL_TOOLS_LOG_ENABLED="false",
                        AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE="passthrough")
        with socket.socket() as sock:
            sock.bind((HOST, 0))
            port = sock.getsockname()[1]
        check(not {18765, 8770}.intersection((port, dashboard.server_port)), "reserved port")
        mail_env.update(AGENTSTACK_MAIL_DATABASE_URL="sqlite+aiosqlite:///" +
                        str(home/".agentstack/mail/storage.sqlite3"), AGENTSTACK_MAIL_HTTP_PORT=str(port))
        thread = threading.Thread(target=dashboard.serve_forever, daemon=True)
        thread.start()

        def run(*cmd, expected=0):
            p = subprocess.run(cmd, env=env, cwd=project, capture_output=True, timeout=45)
            if p.returncode != expected:
                raise AssertionError("exit %s in %s (expected %s)" % (p.returncode, cmd[1:3], expected))
            return p.stdout

        def cli(action, *params, expected=0):
            raw = run(board, "watcher", action, "demo", *params, expected=expected)
            check(b'"secret"' not in raw, "credential in public response")
            return json.loads(raw)

        def tick():
            return cli("tick", "--apply")

        settled = set()  # the test notices, once they are dealt with

        def inbox(name, topic="bw-demo"):
            raw = mail.rpc("tools/call", {"name": "fetch_inbox", "arguments": {
                "agent_name": name, "topic": topic, "include_bodies": True}})
            data = raw.get("structuredContent") or json.loads(raw["content"][0]["text"])
            return [it for it in (data["result"] if isinstance(data, dict) else data) if it["id"] not in settled]

        def verify_delivery(batch):
            items = inbox(batch["target"])
            matching = [it for it in items if it["from"] == owner["name"] and it["id"] == batch["message_id"]
                        and batch["ref"] in it["subject"]]
            check(len(matching) == 1, "inbox mismatch")
            body = matching[0]["body_md"]
            takes = "`orrery-board watcher take demo %s --by %s`" % (batch["ref"], batch["target"])
            check((takes in body) == (batch["counts"] != {"compacted": 1}), "the command that takes the notice")
            check("orrery-board set" not in body and str(project) not in body, "forwarded Board instruction")
            check("PRIVATE_LOG_TEST" not in str(items), "forwarded raw log")
            matches = [bw.read(p) for p in signals.rglob("*.signal")
                       if bw.read(p)["message"]["id"] == batch["message_id"]]
            check(len(matches) == 1 and matches[0]["agent"] == batch["target"] and
                  matches[0]["message"]["from"] == owner["name"], "signal mismatch")

        worker = "LocalWorker"
        run(board, "init", "demo", "--dir", str(project), "--goal", "isolated",
            "--coordinator", TARGET, "--no-annotate")
        run(board, "add", "demo", worker, "--role", "compute", "--no-annotate")
        run(board, "rounds", "demo", "--every", "30m")
        patrol = project/".orrery-board/demo/rounds.json"
        mark = patrol.with_name("watcher.json")

        def began_long_ago():
            """Put back when the worker's runs went on the roster, as their logs are: else what those hold is an earlier run's."""
            path = patrol.with_name("members.json")
            roster = json.loads(path.read_text())
            line = roster["members"][worker]
            for one in (line, *(line.get("runs") or {}).values()):
                if one.get("running"):
                    one["running_since"] = "2026-01-01T00:00:00+09:00"
            path.write_text(json.dumps(roster))

        def marked(mode):
            data = bw.read(mark)
            check(data.get("version") == 2 and data.get("scope") == "instance" and data.get("mode") == mode
                  and data.get("instance") == instance
                  and set(data) == {"version", "scope", "mode", "changed", "instance"}, "bad board watcher mark")

        before = patrol.read_bytes()
        boardfile = patrol.with_name("board.json")
        root = home/".config/orrery-board-watcher-v2/demo"
        identity, state = root/"owner.json", root/"patrol.json"
        params = ("--port", str(port), "--direct", worker, "--interval", "300")
        unbound = boardfile.read_bytes()
        for action in (("preview",), ("enroll", *params)):
            stopped = cli(*action, expected=2)
            check(stopped["reason"] == "board-mail-instance-not-recorded" and "status demo" in stopped["hint"],
                  "unbound board accepted")
        check(unbound == boardfile.read_bytes() and not identity.exists(), "watcher bound the board")
        refused = subprocess.run([board, "watcher", "enroll", "demo", "--project", str(project)],
                                 env=env, cwd=project, capture_output=True, timeout=20)
        check(refused.returncode == 2 and b"instance scope does not take --project" in refused.stderr, "old option")
        print("PASS missing board binding and obsolete --project rejected without recording an instance")

        # No project or agent is created until the official fresh initializer has run.
        with server(args, mail_env, port, "project") as empty:
            instance = empty.call("health_check")["server_instance_id"]
            Dashboard.instance = instance
            run(board, "status", "demo", "--json")
            check(bw.read(boardfile).get("mail_instance_id") == instance, "status did not bind the board")
            check(cli("enroll", *params, expected=2)["reason"] == "need-instance-scope", "project Mail accepted")
        initialize_instance(args, mail_env, project, port)
        bound = boardfile.read_bytes()
        posts = patrol.with_name("posts.json")
        cached = posts.read_bytes() if posts.exists() else None
        check(cli("preview")["flags"] == [] and not identity.exists(), "preview")
        check(not mark.exists() and boardfile.read_bytes() == bound, "preview recorded state")
        print("PASS project Mail rejected, preview works on a bound board with Mail offline")

        signals = home/".agentstack/mail/signals"
        with server(args, mail_env, port) as mail:
            check(mail.preflight(instance) == instance, "Mail identity changed during initialization")
            worker_key = secrets.token_hex(32)
            for name in (TARGET, worker):
                row = mail.call("register_agent", name=name, program="test-inbox", model="no-llm",
                                registration_token=worker_key if name == worker else secrets.token_hex(32))
                Dashboard.mail_ids[name] = row["id"]
            probe_token = secrets.token_hex(32)
            disposable = mail.call("register_agent", name="DemoWatcher3", program="test-inbox", model="no-llm",
                                   registration_token=probe_token)
            reply = mail.call("retire_agent", agent_name=disposable["name"], registration_token=probe_token)
            check(reply["status"] == "retired" and reply["agent_name"] == disposable["name"]
                  and reply["project_key"] is None, "retirement receipt scope")
            print("PASS instance retirement confirmed with a null project key")
            Dashboard.project_mode = True
            check(cli("enroll", *params, expected=2)["reason"] == "dashboard-instance-mismatch", "old dashboard")
            Dashboard.project_mode, Dashboard.version_down = False, True
            check(cli("enroll", *params, expected=2)["reason"] == "dashboard-scope-unavailable", "version failed")
            Dashboard.version_down = False
            Dashboard.mail_ids[worker] += 1000
            check(cli("enroll", *params, expected=2)["reason"] == "dashboard-recipient-id-mismatch", "wrong id")
            Dashboard.mail_ids[worker] -= 1000
            probe = cli("enroll", *params)
            check(probe["targets"] == Dashboard.mail_ids and not identity.exists(), "probe")
            check(probe["server_instance_id"] == instance and "project" not in probe, "probe instance")
            check(probe["name"] == "DemoWatcher", "unexpected first candidate")
            # Occupy the candidate after the probe. The second profile deliberately
            # has no credential. A register_agent on that name would claim it.
            keyed = mail.call("register_agent", name="demowatcher", program="test-inbox", model="no-llm",
                              registration_token=secrets.token_hex(32), task_description="keyed")
            unkeyed = mail.call("register_agent", name="DemoWatcher2", program="test-inbox", model="no-llm",
                                task_description="unkeyed")

            def occupied_profiles():
                return [mail.call("whois", agent_name=row["name"], include_recent_commits=False)
                        for row in (keyed, unkeyed, disposable)]

            occupied = occupied_profiles()
            check(cli("enroll", *params, "--apply", "--confirm", probe["confirm"], expected=2)["reason"] ==
                  "check-probe-and-confirm" and not identity.exists(), "stale name confirmation was accepted")
            probe = cli("enroll", *params)
            check(probe["name"] == "DemoWatcher4", "existing or retired identity selected")
            Dashboard.recipient_instance = instance + "-other"
            check(cli("enroll", *params, "--apply", "--confirm", probe["confirm"], expected=2)["reason"] ==
                  "dashboard-recipient-mismatch" and not identity.exists(), "wrong recipient instance")
            Dashboard.recipient_instance = None
            owner = cli("enroll", *params, "--apply", "--confirm", probe["confirm"])
            check(owner["name"] == probe["name"] and owner["id"] not in {r["id"] for r in occupied},
                  "registration did not create the confirmed name")
            # existing_agent_id only checks ownership and cannot create or claim a profile.
            try:
                mail.call("register_agent", existing_agent_id=unkeyed["id"], name=unkeyed["name"],
                          program=unkeyed["program"], model=unkeyed["model"], registration_token=bw.read(identity)["secret"])
            except bw.Stop as err:
                check(str(err) == "mail-refused-register_agent", "unexpected ownership check failure")
            else:
                raise AssertionError("watcher claimed the unkeyed identity")
            check(occupied_profiles() == occupied, "registration modified an occupied profile")
            check(mail.lookup(owner["name"])["id"] == owner["id"], "new name does not resolve to the watcher")
            print("PASS confirmed numbered name skipped keyed, unkeyed and retired identities without modifying them")
            marked("shadow")
            check(owner["name"] not in (TARGET, worker) and identity.stat().st_mode & 0o777 == 0o600, "owner")
            check(bw.read(state)["version"] == 3 and all(record.get("instance") == instance and
                  record.get("scope") == "instance" and record.get("targets") == Dashboard.mail_ids and "project" not in record
                  for record in (bw.read(identity), bw.read(state))), "wrong local identity format")
            check("secret" not in bw.read(state), "private credential in patrol")
            check(cli("enroll", *params, expected=2)["result"] == "stop", "repeat enrollment")
            enrolled = [bw.read(identity), bw.read(state)]
            for path, record in zip((identity, state), enrolled):  # as if the worker had joined after the enrollment
                bw.save(path, dict(record, targets={TARGET: Dashboard.mail_ids[TARGET]}))
            later = cli("direct", "--add", worker)
            check(later["result"] == "probe-only" and later["adds"] == [worker] and bw.read(identity) != enrolled[0], "a later recipient's check")
            check(cli("direct", "--add", worker, "--apply", "--confirm", later["confirm"])["added"] == [worker]
                  and [bw.read(identity), bw.read(state)] == [enrolled[0], dict(enrolled[1], untested=[worker])], "a later recipient")
            print("PASS a member that joined later was added as a recipient, checked against the real Mail")
            try:
                mail.owner(dict(bw.read(identity), secret=secrets.token_hex(32)))
            except bw.Stop as err:
                check(str(err) == "mail-refused-register_agent", "negative control")
            else:
                raise AssertionError("wrong owner accepted")
            print("PASS instance enrollment, transitional Dashboard and row checks, invalid owner rejected")

        # A different test installation, at exactly the enrolled port and with the same working path.
        replacement = home/"replacement"
        (replacement/".agentstack/mail").mkdir(parents=True)
        other_env = dict(mail_env, HOME=str(replacement), TMPDIR=str(replacement),
                         AGENTSTACK_MAIL_DATABASE_URL="sqlite+aiosqlite:///" +
                         str(replacement/".agentstack/mail/storage.sqlite3"))
        with server(args, other_env, port, "project"):
            pass
        initialize_instance(args, other_env, project, port)
        with server(args, other_env, port) as other_mail:
            replacement_id = other_mail.preflight()
            check(replacement_id != instance, "replacement kept original instance")
            for action in (("check",), ("tick", "--apply")):
                check(cli(*action, expected=2)["reason"] == "different-mail-instance", "replacement accepted")
            check(not list((replacement/".agentstack/mail/signals").rglob("*.signal")), "replacement delivery")
        print("PASS a new Mail database at the same port rejected before delivery")

        with server(args, mail_env, port) as mail:
            check(cli("check")["id"] == owner["id"], "same id after restart")
            logs = home/"Library"/"Logs"
            check(cli("plist", "guard", expected=2)["reason"] == "missing-library-logs", "missing log folder")
            logs.parent.mkdir(exist_ok=True)
            restricted = home/"Documents"/"bin"
            restricted.mkdir(parents=True)
            logs.symlink_to(restricted, target_is_directory=True)
            for job in ("guard", "tick"):
                check(cli("plist", job, expected=2)["reason"] == "launchd-unreadable-state-or-logs", "log link")
            logs.unlink()
            logs.mkdir()
            for job, suffix in (("tick", ".log"), ("guard", ".err")):
                output = logs/("local.orrery-board.watcher.demo." + job + suffix)
                output.symlink_to(restricted/"output")
                check(cli("plist", job, expected=2)["reason"] == "launchd-unreadable-" + output.name,
                      "protected output link")
                output.unlink()
            env["AGENTSTACK_HOME"] = str(home/"Documents"/"stack")
            check(cli("plist", "tick", expected=2)["reason"] == "launchd-unreadable-agentstack-home",
                  "protected stack path")
            env.update(AGENTSTACK_PORT="", AGENTSTACK_HOME=os.path.relpath(home/".agentstack", project),
                       ORRERY_BOARD_HOME=os.path.relpath(home/"registry", project))
            for script in ("orrery-board", "boardwatcher.py"):
                shutil.copy2(ROOT/"bin"/script, restricted/script)
            for job in ("tick", "guard"):
                raw = run(board, "watcher", "plist", "demo", job)
                data = plistlib.loads(raw)
                extra = ["--apply", "--listen"] if job == "tick" else []
                check(data["StartInterval"] == 300 and data["RunAtLoad"] is False and
                      data["ProgramArguments"][1:] == [board, "watcher", job, "demo"] + extra and
                      data["EnvironmentVariables"]["HOME"] == str(home), "plist")
                job_env = data["EnvironmentVariables"]
                check(job_env["ORRERY_BOARD_HOME"] == str(home/"registry") and
                      job_env["AGENTSTACK_HOME"] == str(home/".agentstack") and "AGENTSTACK_PORT" not in job_env,
                      "launchd environment")
                if sys.platform == "darwin":
                    jobfile = home/(job + ".plist")
                    jobfile.write_bytes(raw)
                    run("/usr/bin/plutil", "-lint", str(jobfile))
                refused = run(str(restricted/"orrery-board"), "watcher", "plist", "demo", job, expected=2)
                check(json.loads(refused)["reason"] == "launchd-unreadable-program", "protected program")
            env["ORRERY_BOARD_HOME"] = str(home/"registry")
            del env["AGENTSTACK_PORT"], env["AGENTSTACK_HOME"]
            print("PASS same identity after server restart, both plists checked, Documents rejected" +
                  (", plutil -lint" if sys.platform == "darwin" else ""))
            active = ("active", "--confirm", owner["name"], "--legacy-off")
            cli("mode", *active, expected=2)
            seen = patrol.with_name("seen.json")
            untouched = seen.read_bytes() if seen.exists() else None
            Dashboard.activity = "work"
            cli("preview")
            cli("tick")
            check((seen.read_bytes() if seen.exists() else None) == untouched, "preview or shadow dry run wrote seen")
            tick()
            check(TARGET in bw.read(seen)["work_since"], "applied shadow did not observe working")
            Dashboard.activity = "wait"
            working = seen.read_bytes()
            cli("tick")
            check(seen.read_bytes() == working, "dry run cleared working time")
            check(tick()["flags"] == 0, "initial shadow")
            check(TARGET not in bw.read(seen)["work_since"], "applied shadow did not observe wait")
            cli("mode", *active)
            marked("active")
            Dashboard.activity = "work"
            waiting = seen.read_bytes()
            cli("tick")
            check(seen.read_bytes() == waiting, "active dry run wrote seen")
            Dashboard.activity = "wait"
            print("PASS preview and dry ticks left seen.json untouched, applied shadow tracked work")
            # The first active look tests whether its recipients can take a notice. One is in a sandbox like that of Codex
            # (workspace-write): it reads everything, and writes only in its project.
            first = tick()
            check({(x["target"], tuple(x["counts"].items())) for x in first["sent"]} == {(who, (("test_notice", 1),)) for who in (worker, TARGET)},
                  "a test notice for each recipient")
            for batch in first["sent"]:
                verify_delivery(batch)
                body = [it["body_md"] for it in inbox(batch["target"]) if it["id"] == batch["message_id"]][0]
                check("受け取れるかの試し" in body, "what a test notice asks")
            refs = {batch["target"]: batch["ref"] for batch in first["sent"]}
            fence = ["/usr/bin/sandbox-exec", "-p", '(version 1)(allow default)(deny file-write*)(allow file-write* (literal "/dev/null") '
                     '(subpath "%s"))' % project] if sys.platform == "darwin" else []
            untouched, left = state.read_bytes(), patrol.with_name("taken.json")
            if fence:
                check(json.loads(run(*fence, board, "watcher", "ack", "demo", cli("events")["events"][0]["id"], "--ref", refs[TARGET],
                                     "--by", TARGET, expected=3))["reason"] == "PermissionError", "the sandbox lets the state be written")
            taken = json.loads(run(*fence, board, "watcher", "take", "demo", refs[TARGET], "--by", TARGET))
            check(taken["result"] == "taken" and [m["code"] for m in taken["matters"]] == ["test_notice"], "taken in a sandbox")
            if fence:
                check(taken["receipt"] == "left-on-the-board" and state.read_bytes() == untouched and list(bw.read(left)) == [refs[TARGET]],
                      "its receipt is left in the board's folder")
            check(not tick()["sent"] and not left.exists() and cli("events")["untested"] == [worker], "the next look files it")
            check(cli("take", refs[worker], "--by", worker)["result"] == "taken" and not tick()["sent"], "taken outside")
            check(not cli("events")["events"] and "untested" not in cli("events") and "unread" not in bw.read(state), "both can read")
            settled.update(batch["message_id"] for batch in first["sent"])
            for one in signals.rglob("*.signal"):
                one.unlink()
            print("PASS a test notice to each recipient, taken from %s and its receipt filed by the next look" %
                  ("a macOS sandbox that writes only in the project" if fence else "its own shell"))
            health_reads = Dashboard.health_reads
            quiet = tick()
            check(Dashboard.health_reads == health_reads+1, "inconsistent health snapshots")
            check(quiet["flags"] == 0 and not quiet["sent"] and not inbox(worker) and not inbox(TARGET)
                  and not list(signals.rglob("*.signal")), "normal active tick must be quiet")
            # A pre-mark patrol can still be stopped. No credentials belong in the restored fields.
            local = bw.read(state)
            binding = {key: local.pop(key) for key in ("root", "created", "instance")}
            bw.save(state, local)
            cli("mode", "off")
            marked("off")
            restored = bw.read(state)
            check(all(restored[k] == v for k, v in binding.items()) and "secret" not in restored, "old patrol stop")
            bw.save(state, dict(restored, instance="different"))
            cli("mode", "off")
            marked("off")
            check(bw.read(state)["instance"] == instance, "repeated off repair")
            print("PASS off repaired missing and incorrect patrol bindings from the private owner")
            # Same HOME, different registry. Even read-only events must not leak from the first board.
            other = home/"other"
            other.mkdir()
            env["ORRERY_BOARD_HOME"] = str(home/"second-registry")
            run(board, "init", "demo", "--dir", str(other), "--goal", "namesake",
                "--coordinator", TARGET, "--no-annotate")
            original = state.read_bytes()
            check(tick()["result"] == "off", "off tick must not resolve a board")
            for action in (("events",), ("mode", "off"), ("mode", "shadow"), ("check",),
                           ("plist", "guard"), ("retire", "--confirm", owner["name"])):
                check(cli(*action, expected=2)["reason"] == "watcher-board-mismatch", "namesake accepted")
            check(state.read_bytes() == original and not (other/".orrery-board/demo/watcher.json").exists(),
                  "namesake wrote state")
            env["ORRERY_BOARD_HOME"] = str(home/"registry")
            check(cli("check")["id"] == owner["id"], "namesake retired owner")
            print("PASS same-name board in another registry could not inspect, stop or retire this watcher")
            cli("mode", "shadow")
            marked("shadow")
            cli("mode", *active, expected=2)
            print("PASS quiet active tick delivered nothing, re-entry needs a new shadow tick")
            log = project/"test.log"
            log.write_text("PRIVATE_LOG_TEST ALL_DONE exit=7\n")
            old = time.time()-3600
            os.utime(log, (old, old))
            run(board, "set", "demo", worker, "--status", "blocked", "--running", "test", "--log", str(log))
            began_long_ago()
            check(tick()["flags"] == 2, "shadow flags")
            check(not list(signals.rglob("*.signal")), "shadow sent Mail")
            cli("mode", "active", "--confirm", owner["name"], expected=2)
            Dashboard.unknown = TARGET
            check(cli("mode", *active, expected=2)["reason"] == "coordinator-unavailable", "unobserved coordinator")
            Dashboard.unknown = None
            Dashboard.status = "red"
            cli("mode", *active, expected=2)
            Dashboard.status, Dashboard.activity = "green", "ask"
            cli("mode", *active, expected=2)
            check(cli("health")["mode"] == "shadow", "bad cutover")
            Dashboard.activity = "wait"
            cli("mode", *active)
            run(board, "rounds", "demo", "--json", expected=1)
            check(before == patrol.read_bytes(), "legacy patrol was advanced")
            env["ORRERY_BOARD_HOME"] = str(home/"second-registry")
            original = state.read_bytes()
            check(cli("tick", "--apply", expected=2)["reason"] == "watcher-board-mismatch"
                  and state.read_bytes() == original, "active namesake tick")
            env["ORRERY_BOARD_HOME"] = str(home/"registry")
            print("PASS shadow, explicit cutover gates, legacy patrol blocked without consuming markers")
            run(board, "rebind", "demo", "--from", "owner", expected=1)
            check(boardfile.read_bytes() == bound, "active rebind changed the board")
            plan = patrol.with_name("plan.json")
            original_plan = plan.read_bytes()
            try:
                plan.write_bytes(b"{broken")
                cli_error = run(board, "watcher", "tick", "demo", "--apply", expected=1)
                check(not cli_error and cli("guard", expected=4)["failures"] == 1, "plan failure not recorded")
            finally:
                plan.write_bytes(original_plan)
            print("PASS active rebind refused and a bound plan read failure reached guard")
            Dashboard.switch_on_topic = True
            check(cli("tick", "--apply", expected=2)["reason"] == "dashboard-instance-mismatch", "instance flipped")
            check(cli("events")["events"] == [] and (posts.read_bytes() if posts.exists() else None) == cached,
                  "cross-instance state")
            Dashboard.switch_on_topic = False
            Dashboard.roster_instance = instance + "-other"
            for action in [("check",), ("tick", "--apply"), ("preview",)]:
                check(cli(*action, expected=2)["reason"] == "dashboard-instance-mismatch", "cross-instance")
            Dashboard.roster_instance = None
            Dashboard.recipient_instance = instance + "-other"
            check(cli("tick", "--apply", expected=2)["reason"] == "dashboard-recipient-mismatch", "row instance")
            Dashboard.recipient_instance = None
            Dashboard.mail_ids[worker] += 1000
            check(cli("tick", "--apply", expected=2)["reason"] == "dashboard-recipient-id-mismatch", "changed id")
            run(board, "rounds", "demo", "--from", TARGET, "--review", "--json", expected=1)
            # A refused review may reserve a generation, but cannot advance any read marker.
            prior = json.loads(before)
            before = patrol.read_bytes()
            check(json.loads(before) in (prior, dict(prior, generation=prior.get("generation", 0)+1)),
                  "manual review used a namesake recipient")
            Dashboard.mail_ids[worker] -= 1000
            intact = state.read_bytes()
            try:
                damaged = bw.read(state)
                damaged["targets"][worker] += 1000
                bw.save(state, damaged)
                check(cli("tick", "--apply", expected=2)["reason"] == "invalid-owner", "inconsistent patrol targets")
                damaged.pop("targets")
                bw.save(state, damaged)
                check(cli("guard", expected=4)["invalid"], "guard accepted missing targets")
            finally:
                state.write_bytes(intact)
            print("PASS review checked target IDs and patrol required matching recipient numbers")
            check(not inbox(worker) and not inbox(TARGET) and not list(signals.rglob("*.signal")), "cross-instance send")
            print("PASS instance change during scan and recipient mismatches rejected, no cached posts or deliveries")
            run(board, "set", "demo", worker, "--wake", "bcc-only")
            Dashboard.activity = "ask"
            check(not tick()["sent"], "prompt and bcc-only must not be woken")
            check(cli("guard", expected=4)["owner"] >= 1, "owner alert missing")
            run(board, "set", "demo", worker, "--wake", "normal")
            Dashboard.unknown = worker
            check(not tick()["sent"] and not inbox(worker) and not list(signals.rglob("*.signal")), "unknown row")
            Dashboard.unknown = None
            Dashboard.activity = "wait"
            print("PASS an unobserved waiting recipient was held during active dispatch")
            sent = tick()["sent"]
            check({x["target"] for x in sent} == {worker, TARGET} and len(sent)==2, "routing")
            for batch in sent:
                verify_delivery(batch)
            check(not tick()["sent"] and len(list(signals.rglob("*.signal"))) == 2, "repeated notices")
            check(len(inbox(worker)) == 1 and len(inbox(TARGET)) == 1, "expected one per recipient")
            events = cli("events")["events"]
            check(all(e["action"] and not {"flag", "command", "arrow"} & e.keys() for e in events)
                  and "PRIVATE_LOG_TEST" not in str(events), "local event instructions")
            direct = next(e for e in events if e["code"] == "run_exited")
            co = next(e for e in events if e["code"] == "blocked")
            check(direct["target"] == worker and co["target"] == TARGET, "wrong destination")
            intact = state.read_bytes()
            try:
                damaged = bw.read(state)
                k = next(iter(damaged["events"]))
                damaged["events"]["wrong"] = damaged["events"].pop(k)
                bw.save(state, damaged)
                check(cli("guard", expected=4)["invalid"], "guard accepted wrong event key")
                check(cli("tick", "--apply", expected=2)["reason"] == "invalid-event-key", "damaged event accepted")
                damaged["events"][k] = damaged["events"].pop("wrong")
                del damaged["events"][k]["action"]
                bw.save(state, damaged)
                check(cli("guard", expected=4)["invalid"], "guard accepted missing action")
                check(cli("tick", "--apply", expected=2)["reason"] == "invalid-event", "missing action accepted")
                check(len(list(signals.rglob("*.signal"))) == 2, "damaged event resent")
            finally:
                state.write_bytes(intact)
            print("PASS guard and tick rejected a changed event key or missing action without resending")
            cli("ack", co["id"], "--ref", co["ref"], "--by", TARGET)
            print("PASS bcc-only and prompt held, owner alert, direct and coordinator routing, 2 inbox items and signals, no duplicates")
            Dashboard.healthy = False
            cli("tick", "--apply", expected=2)
            check(cli("guard", expected=4)["failures"] == 1 and len(cli("events")["events"]) == 2, "bad scan")
            Dashboard.healthy = True
            Dashboard.edge_failure = True
            cli("tick", "--apply", expected=2)
            check(len(cli("events")["events"]) == 2, "lost events on an HTTP 200 error")
            Dashboard.edge_failure = False
            # Manipulate only the throwaway local clock records, not the Mail database.
            local = bw.read(state)
            for e in local["events"].values():
                if e["id"] == direct["id"]:
                    e["since"] -= 1900
            bw.save(state, local)
            sent = tick()["sent"]
            check(len(sent)==1 and sent[0]["target"] == TARGET, "escalation")
            verify_delivery(sent[0])
            check(not tick()["sent"], "escalation repeated")
            check(cli("health")["failures"] == 0, "health not recovered")
            print("PASS failed Dashboard scan retained events, ACK, one timeout escalation and recovery")
            run(board, "set", "demo", worker, "--status", "waiting", "--running", "")
            tick()
            check(not any(e["code"] in ("blocked", "run_exited") for e in cli("events")["events"]), "resolution")
            check(before == patrol.read_bytes(), "watcher advanced patrol")
            review = json.loads(run(board, "rounds", "demo", "--from", TARGET, "--review", "--json"))
            reviewed = bw.read(patrol)
            check(review["posts_read"] is True and reviewed["posts_read_by"] == TARGET and
                  reviewed["posts_read_at"] == review["at"] and
                  reviewed["posts_read_at"] != json.loads(before).get("posts_read_at"), "manual review")
            before = patrol.read_bytes()
            tick()
            check(before == patrol.read_bytes(), "tick consumed manual review markers")
            print("PASS only rounds --review advanced posts_read_at during active")
            log.write_text("PRIVATE_LOG_TEST ALL_DONE exit=0\n")
            os.utime(log, (old, old))
            for label in ("first", "second"):
                run(board, "set", "demo", worker, "--run", label, "--running", "batch", "--log", str(log))
            began_long_ago()
            sent = tick()["sent"]
            check(len(sent) == 1 and sent[0]["target"] == worker and sent[0]["counts"] == {"run_exited": 2},
                  "two runs must share one notice")
            verify_delivery(sent[0])
            check(not tick()["sent"], "repeat batch")
            ref = sent[0]["ref"]
            check(cli("take", ref, "--by", TARGET, expected=2)["reason"] == "notice-for-someone-else", "taken by another")
            check(cli("take", "bw-" + "0"*16, "--by", worker, expected=2)["reason"] == "unknown-ref", "made-up reference")
            for _ in range(2):
                taken = cli("take", ref, "--by", worker)
                check(taken["result"] == "taken" and sorted(m["about"] for m in taken["matters"]) == ["first", "second"]
                      and all(m["agent"] == worker and m["action"] for m in taken["matters"]), "one command takes the notice")
                check([e["state"] for e in cli("events")["events"]] == ["acknowledged"]*2, "and marks it begun")
            for label in ("first", "second"):
                run(board, "set", "demo", worker, "--run", label, "--running", "")
            check(not tick()["sent"] and before == patrol.read_bytes(), "unexpected repeat after clearing runs")
            check(cli("take", ref, "--by", worker)["result"] == "over", "a notice that is over")
            print("PASS two named runs grouped into one verified notice, taken with one command, and no repeat")
            run(board, "set", "demo", worker, "--run", "third", "--running", "batch", "--log", str(log))
            began_long_ago()
            said = subprocess.run([board, "members", "demo", "--from", worker, "--to", TARGET, "--subject", "@%s the batch" % TARGET],
                                  env=dict(env, AGENT_NAME=worker), cwd=project, capture_output=True, timeout=45)
            check(said.returncode == 0 and b"note: your run third ended at" in said.stderr, "the answer it posts from tells it of its run's end")
            # members only prepares the post. Send that JSON to the disposable Mail and let the next
            # tick see the delivered message through the simulated dashboard, as on an active board.
            draft = json.loads(said.stdout)
            def third_pending():
                return "third" in bw.read(patrol.with_name("members.json"))["members"][worker].get("runs", {})

            check(third_pending() and not inbox(TARGET, draft["topic"]), "a draft alone cleared the run or posted")
            receipt = mail.call("send_message", sender_name=worker, sender_token=worker_key,
                                body_md="The third batch finished successfully.", **draft)
            delivered, = inbox(TARGET, draft["topic"])
            check(receipt["verified_sender"] and receipt["deliveries"][0]["payload"]["id"] == delivered["id"]
                  and delivered["from"] == worker and delivered["subject"] == draft["subject"] and third_pending(),
                  "worker's post was not delivered or run disappeared before the tick")
            with patch.object(Dashboard, "board_post", delivered):
                check(not tick()["sent"] and not cli("events")["events"], "a notice for what it had been told when it posted")
            history = json.loads(run(board, "runs", "demo", "--json"))["history"]
            check(not third_pending() and [r.get("reported_post") for r in history if r.get("run") == "third"] == [delivered["id"]],
                  "the tick did not retire the run once against its actual post")
            print("PASS a draft kept its run until a tick saw the member's post in Mail, then no notice or event remained")
            record = home/"LocalWorker.jsonl"
            Dashboard.record = str(record)
            record.write_text(json.dumps(dict(type="compaction/end", seq=1, time=time.time()*1000, data={})) + "\n")
            check(not tick()["sent"], "a member at rest was woken for a summary alone")
            Dashboard.working = True
            check(not tick()["sent"], "a member was told of its summary with no time to use the board of itself")
            # The same program, but for how long that time is (nobody waits for 20 minutes here).
            brisk = home/"brisk"
            brisk.mkdir()
            for script in ("orrery-board", "boardwatcher.py"):
                shutil.copy2(ROOT/"bin"/script, brisk/script)
            text = (brisk/"boardwatcher.py").read_text()
            check(text.count("\nSUMMARY_WAIT = 1200\n") == 1, "the wait to shorten")
            (brisk/"boardwatcher.py").write_text(text.replace("\nSUMMARY_WAIT = 1200\n", "\nSUMMARY_WAIT = 1\n"))
            time.sleep(1.2)
            sent = json.loads(run(str(brisk/"orrery-board"), "watcher", "tick", "demo", "--apply"))["sent"]
            check(len(sent) == 1 and sent[0]["target"] == worker and sent[0]["counts"] == {"compacted": 1},
                  "a summary is told to the member itself")
            verify_delivery(sent[0])
            body = [it["body_md"] for it in inbox(worker) if it["id"] == sent[0]["message_id"]][0]
            check("`orrery-board skill`" in body and "`orrery-board status demo`" in body, "what to read again")
            noted, was = bw.read(patrol), json.loads(before)
            marks, earlier = noted.pop("compacted"), was.pop("compacted", {})
            check(marks[worker] > time.time()-60 and dict(earlier, **{worker: marks[worker]}) == marks and noted == was,
                  "the one mark on the record")
            before = patrol.read_bytes()
            check(not tick()["sent"] and not cli("events")["events"] and before == patrol.read_bytes(), "summary told twice")
            check("summarized" not in run(board, "rounds", "demo", "--from", TARGET, "--review").decode(), "asked again by a round")
            before = patrol.read_bytes()
            Dashboard.record, Dashboard.working = None, False
            print("PASS a summarized conversation told to its member alone, on the board's record, and never again")
            # Another summary, at rest: it waits for a notice to go along with. The answer to the member's own command
            # says it once (from a sandbox as well), the next look files that, and no notice brings it again.
            Dashboard.record = str(record)
            with record.open("a") as more:
                more.write(json.dumps(dict(type="compaction/end", seq=2, time=time.time()*1000, data={})) + "\n")
            time.sleep(1.2)
            brisk_tick = lambda: json.loads(run(str(brisk/"orrery-board"), "watcher", "tick", "demo", "--apply"))
            check(not brisk_tick()["sent"], "a member at rest was woken for a summary alone")
            kept = [e for e in cli("events")["events"] if e["code"] == "compacted"]
            check(len(kept) == 1 and cli("events").get("waiting") == {worker: [k for k, e in bw.read(state)["events"].items()
                                                                              if e["id"] == kept[0]["id"]]}, "kept for its member")
            answer = subprocess.run([*fence, board, "members", "demo", "--from", worker, "--to", TARGET, "--subject", "@%s next" % TARGET],
                                    env=dict(env, AGENT_NAME=worker), cwd=project, capture_output=True, timeout=45)
            check(answer.returncode == 0 and b"note: small matters the board's watcher kept for you" in answer.stderr
                  and b"compacted" in answer.stderr and list(bw.read(left)) == ["said:" + kept[0]["id"]], "said in its own answer")
            again = subprocess.run([board, "status", "demo"], env=dict(env, AGENT_NAME=worker), cwd=project, capture_output=True, timeout=45)
            check(again.returncode == 0 and b"small matters" not in again.stderr, "said twice")
            check(not brisk_tick()["sent"] and not left.exists(), "the next look files it")
            check([e.get("said", {}).get("by") for e in cli("events")["events"] if e["code"] == "compacted"] == [worker]
                  and "waiting" not in cli("events"), "on the record as said")
            Dashboard.working = True
            time.sleep(1.2)
            check(not brisk_tick()["sent"], "a summary said in an answer was sent as well")
            check(bw.read(patrol)["compacted"][worker] > marks[worker], "the summary on the board's record")
            Dashboard.record, Dashboard.working = None, False
            before = patrol.read_bytes()
            print("PASS a summary at rest said once in its member's own answer%s, and never sent" % (" in a sandbox" if fence else ""))
            # As launchd runs it: the tick stays on, and a run that ends brings the next look forward.
            Dashboard.rested = time.time()
            lines = home/"listen.log"
            with lines.open("wb") as out:
                listener = subprocess.Popen([board, "watcher", "tick", "demo", "--apply", "--listen"], cwd=project, env=env, stdout=out, stderr=out)
            try:
                said = lambda: [json.loads(line) for line in lines.read_text().splitlines()]
                for _ in range(100):
                    if said():
                        break
                    time.sleep(.2)
                check(len(said()) == 1 and not said()[0]["sent"], "the tick's own look")
                started = time.time()
                short = home/"short.log"
                run(board, "launch", "demo", worker, "--run", "short", "--log", str(short), "--running", "short", "--", "/bin/sleep", "2")
                while len(said()) < 2 and time.time() < started + 40:
                    time.sleep(.2)
                check(len(said()) == 2 and said()[1]["why"] == "run-over" and len(said()[1]["sent"]) == 1, "no look at the run's end")
                sent, took = said()[1]["sent"][0], time.time() - short.stat().st_mtime
                check(sent["target"] == worker and sent["counts"] == {"run_ended": 1}, "the run's end is told to its member")
                verify_delivery(sent)
                check(listener.poll() is None and took < 25, "listening ended, or late: %.0f s" % took)
                check(not tick()["sent"], "a tick beside it told it again")
            finally:
                listener.terminate()
                ended = listener.wait(timeout=15)
            check(ended == 0, "it ends cleanly when it is told to")
            run(board, "set", "demo", worker, "--run", "short", "--running", "")
            tick()
            check(not cli("events")["events"], "the run's end was not closed")
            print("PASS a run's end told to its resting member after %.0f s, by a tick that listens, and once" % took)
            # The whole team at rest with work left: the coordinator's, once, until something comes of it.
            run(board, "plan", "demo", "task", "next", "--title", "the next step", "--owner", worker, "--from", TARGET)
            history = patrol.parent/"plan-history.jsonl"
            (patrol.parent/"runs.jsonl").unlink()  # the run above has only just ended: something came of the work then
            Dashboard.rested = time.time() - 900
            check(not tick()["sent"], "the plan has just changed")
            os.utime(history, (time.time() - 800,)*2)
            sent = tick()["sent"]
            check(len(sent) == 1 and sent[0]["target"] == TARGET and sent[0]["counts"] == {"standstill": 1}, "a standstill")
            verify_delivery(sent[0])
            matter, = cli("take", sent[0]["ref"], "--by", TARGET)["matters"]
            check("next (%s)" % worker in matter["action"], "what can go on")
            before = {e["id"] for e in cli("events")["events"]}
            Dashboard.activity = "work"  # the coordinator reads it, and leaves it at that
            check(not tick()["sent"] and {e["id"] for e in cli("events")["events"]} == before, "its own turn ended the standstill")
            Dashboard.activity = "wait"
            check(not tick()["sent"] and {e["id"] for e in cli("events")["events"]} == before, "told twice")
            run(board, "plan", "demo", "task", "next", "--status", "done", "--from", TARGET)
            check(not tick()["sent"] and not cli("events")["events"], "a standstill with nothing left to do")
            Dashboard.rested = None
            before = patrol.read_bytes()
            print("PASS a team at a standstill told to the coordinator once, with what can go on, until something came of it")
            run(board, "rounds", "demo", "--from", TARGET, "--quota", "on")
            limits = [dict(provider="claude", status="ok", buckets=[dict(id="7d", remaining_percent=4)]),
                      dict(provider="codex", status="ok", buckets=[dict(id="5h", remaining_percent=6)])]
            Dashboard.quotas = limits
            sent = tick()["sent"]
            check(len(sent) == 1 and sent[0]["counts"] == {"quota_low": 2} and sent[0]["target"] == TARGET,
                  "low quota group")
            verify_delivery(sent[0])

            def quota_events():
                return {e["key"]: (e["id"], e["state"], e["since"]) for e in cli("events")["events"]
                        if e["code"] == "quota_low"}

            previous = quota_events()
            check(set(previous) == {"quota:claude:7d", "quota:codex:5h"}, "quota identities")
            cli("dismiss", previous["quota:claude:7d"][0], "--confirm", "demo")
            previous = quota_events()
            Dashboard.omitted = worker
            check(not tick()["sent"] and quota_events() == previous, "missing quota user closed an incident")
            Dashboard.omitted = None
            Dashboard.unknown_program = worker
            check(not tick()["sent"] and quota_events() == previous, "unknown program closed an incident")
            Dashboard.unknown_program = None
            check(not tick()["sent"] and quota_events() == previous, "returning quota user triggered a duplicate")
            Dashboard.quotas = [dict(provider="claude", status="partial", buckets=[dict(id="5h", remaining_percent=80)])]
            check(not tick()["sent"] and quota_events() == previous, "lost partial or absent provider event")
            Dashboard.quotas = [limits[0], dict(provider="codex", status="partial", buckets=[
                dict(id="5h", remaining_percent=6), dict(id="weekly", remaining_percent=3, value_status="previous")])]
            check(not tick()["sent"] and quota_events() == previous, "unverified low quota group")
            Dashboard.quotas = [dict(provider="claude", status="ok", partial=True,
                                     buckets=[dict(id="7d", value_status="unknown")]),
                                dict(provider="codex", status="stale",
                                     buckets=[dict(id="5h", value_status="previous", remaining_percent=80)])]
            check(not tick()["sent"] and quota_events() == previous, "lost unknown or previous quota")
            Dashboard.quotas = [limits[0], dict(provider="codex", status="stale",
                                                 buckets=[dict(id="5h", value_status="current", remaining_percent=80)])]
            check(not tick()["sent"] and quota_events() == previous, "stale provider counted as recovery")
            Dashboard.quotas = limits
            check(not tick()["sent"] and quota_events() == previous, "repeated quota notice")
            Dashboard.local_model = worker
            check(not tick()["sent"] and quota_events() == {"quota:claude:7d": previous["quota:claude:7d"]},
                  "switch to strata kept the old Codex event or changed another provider")
            Dashboard.local_model = None
            sent = tick()["sent"]
            check(len(sent) == 1 and sent[0]["target"] == TARGET and sent[0]["counts"] == {"quota_low": 1},
                  "return to low Codex quota did not produce one notice")
            verify_delivery(sent[0])
            returned = quota_events()
            check(returned["quota:codex:5h"][0] != previous["quota:codex:5h"][0] and
                  returned["quota:claude:7d"] == previous["quota:claude:7d"] and not tick()["sent"],
                  "quota episode or dismissal carried across providers incorrectly")
            print("PASS switching to strata closed the Codex event, returning to Codex sent one fresh notice")
            for limit in limits:
                limit["buckets"][0]["remaining_percent"] = 80
            check(not tick()["sent"] and not quota_events(), "quota recovery")
            run(board, "rounds", "demo", "--from", TARGET, "--quota", "off")
            Dashboard.quotas = None
            before = patrol.read_bytes()
            print("PASS partial and missing providers preserved event ids, dismissal and deadlines until recovery")
            oldclock = bw.read(state)
            oldclock["last_ok"] -= 650
            bw.save(state, oldclock)
            check(cli("guard", expected=4)["overdue"], "stale detection")
            status = json.loads(run(board, "status", "demo", "--json"))
            check(status["rounds"]["watcher"]["overdue"] and "secret" not in str(status), "status health")
            cli("mode", "off")
            check(tick()["result"]=="off", "off switch")
            run(board, "rounds", "demo", "--from", TARGET, "--json")
            check(before != patrol.read_bytes(), "manual patrol not restored")
            for prior in ("active", "shadow"):
                bw.save(mark, dict(bw.read(mark), mode=prior))
                refused = cli("retire", "--confirm", owner["name"], expected=2)
                check(refused["reason"] == "rerun-mode-off-to-refresh-mark", "incomplete stop")
                cli("mode", "off")
                marked("off")
            check(not mail.call("whois", agent_name=owner["name"], include_recent_commits=False).get("retired_at"),
                  "incomplete stop allowed retirement")
            print("PASS off with a stale active or shadow mark required repair before retirement")
            check(boardfile.read_bytes() == bound, "watcher changed board binding")
            check(cli("retire", "--confirm", owner["name"])["result"] == "retired", "retire")
            cli("mode", "off")
            marked("retired")
            cli("mode", "shadow", expected=2)
            cli("check", expected=2)
            cli("plist", "guard", expected=2)
            cli("plist", "tick", expected=2)
            cli("enroll", *params, expected=2)
            check(tick()["result"] == "off", "retired watcher restarted")
            a = mail.call("whois", agent_name=owner["name"], include_recent_commits=False)
            check(a.get("retired_at") and "secret" not in bw.read(identity), "retirement state")
            print("PASS resolution, stale heartbeat, status output, rollback, manual patrol restored and retirement")
            for name in ("moved-empty", "moved-new"):
                run(board, "init", name, "--dir", str(project), "--goal", "isolated",
                    "--coordinator", TARGET, "--no-annotate")
                run(board, "status", name, "--json")
                enroll = (board, "watcher", "enroll", name, *params[:2])
                candidate = json.loads(run(*enroll))
                registered = json.loads(run(*enroll, "--apply", "--confirm", candidate["confirm"]))["name"]
                expected = "MovedEmptyWatcher" if name == "moved-empty" else "MovedNewWatcher"
                check(candidate["name"] == registered == expected, "wrong name for a hyphenated board")
                run(board, "watcher", "tick", name, "--apply")
                run(board, "watcher", "mode", name, "active", "--confirm", registered, "--legacy-off")
                folder = project/".orrery-board"/name
                marker = folder/"watcher.json"
                marker.rename(home/(name + "-held-mark"))
                Dashboard.instance = replacement_id
                try:
                    run(board, "rebind", name, "--from", "owner")
                    if name == "moved-new":
                        bw.save(marker, dict(version=2, scope="instance", instance=replacement_id,
                                             mode="active", changed=time.time()))
                    preserved = marker.read_bytes() if marker.exists() else None
                    stopped = json.loads(run(board, "watcher", "mode", name, "off"))
                    check(stopped["mode"] == "off" and "switching" not in bw.read(root.parent/name/"patrol.json"),
                          "rebound watcher did not finish switching")
                    check(not json.loads(run(board, "watcher", "guard", name))["attention"], "guard still alerted")
                    retired = json.loads(run(board, "watcher", "retire", name, "--confirm", registered))
                    check(retired["result"] == "retired" and all(r["mark_updated"] is False and
                          r["reason"] == "board-rebound-no-own-mark" for r in (stopped, retired)), "rebind result")
                    check((marker.read_bytes() if marker.exists() else None) == preserved, "rebound mark changed")
                    check(mail.call("whois", agent_name=registered, include_recent_commits=False).get("retired_at"),
                          "original Mail did not retire watcher")
                finally:
                    Dashboard.instance = instance
                print("PASS off, guard and retirement after rebind preserved the board mark in " + name)
            # Losing an established patrol cannot be treated like an interrupted enrollment.
            run(board, "init", "recovery", "--dir", str(project), "--goal", "isolated",
                "--coordinator", TARGET, "--no-annotate")
            run(board, "status", "recovery", "--json")
            command = (board, "watcher", "enroll", "recovery", *params[:2])
            fingerprint = json.loads(run(*command))["confirm"]
            created = json.loads(run(*command, "--apply", "--confirm", fingerprint))
            recovery = root.parent/"recovery"/"patrol.json"
            recovery.rename(recovery.with_suffix(".held"))
            retire = (board, "watcher", "retire", "recovery", "--confirm", created["name"])
            checked = (board, "watcher", "check", "recovery")
            for attempt in (checked, retire):
                check(json.loads(run(*attempt, expected=2))["reason"] == "restore-patrol-and-review-deliveries",
                      "missing patrol permitted owner-only operation")
            check(not mail.call("whois", agent_name=created["name"], include_recent_commits=False).get("retired_at"),
                  "lost patrol allowed retirement")
            print("PASS established patrol loss blocked check and retirement")
            # Model the earlier point at which the first patrol has never been saved.
            ownerfile = recovery.parent/"owner.json"
            local = bw.read(ownerfile)
            check(local["patrol_created"] is True, "missing creation marker")
            local["patrol_created"] = False
            bw.save(ownerfile, local)
            check(json.loads(run(*retire, expected=2))["reason"] == "restore-patrol-and-review-deliveries",
                  "shadow mark ignored")
            folder = project/".orrery-board"/"recovery"
            (folder/"watcher.json").rename(home/"held-mark")
            got = json.loads(run(board, "watcher", "check", "recovery"))
            check(got["mode"] == "absent" and got["id"] == created["id"], "owner recovery")
            # The board is identifiable, but updating its mark will fail even for a privileged test runner.
            rules = folder/".gitignore"
            rules.rename(home/"held-rules")
            rules.mkdir()
            result = json.loads(run(*retire))
            check(result["result"] == "retired" and result["mark_updated"] is False and not recovery.exists(),
                  "retire without initial patrol")
            local = bw.read(recovery.parent/"owner.json")
            check(local["phase"] == "retired" and "secret" not in local, "retired credential retained")
            check(mail.call("whois", agent_name=created["name"], include_recent_commits=False).get("retired_at"),
                  "server did not retire")
            rules.rmdir()
            (home/"held-rules").rename(rules)
            print("PASS interrupted enrollment allowed retirement and credential removal despite mark failure")

            # A board of its own for what a shadow keeps, a rest, a coordinator in a turn and the owner's sticker.
            (home/".agentstack/runtime").mkdir(mode=0o700)  # an ORRERY that has run any agent has it
            run(board, "init", "notice", "--dir", str(project), "--goal", "isolated",
                "--coordinator", TARGET, "--no-annotate")
            run(board, "add", "notice", worker, "--role", "compute", "--no-annotate")
            run(board, "status", "notice", "--json")

            def notice(action, *more, expected=0):
                raw = run(board, "watcher", action, "notice", *more, expected=expected)
                check(b'"secret"' not in raw and b'"sender_token"' not in raw, "credential in public response")
                return json.loads(raw)

            command = ("--port", str(port), "--interval", "300", "--escalate", "60")
            enrolled = notice("enroll", *command, "--apply", "--confirm", notice("enroll", *command)["confirm"])
            own = root.parent/"notice"
            run(board, "set", "notice", worker, "--status", "blocked")
            seen = [notice("tick", "--apply") for _ in range(2)]
            check([x["marks"] for x in seen] == [[dict(agent=worker, code="blocked", route="coordinator")]]*2
                  and [x["would_send"] for x in seen] == [[dict(target=TARGET, counts={"blocked": 1})], []]
                  and not any(x["sent"] for x in seen), "shadow rehearsal")
            kept = notice("events", "--history")
            check(not kept["events"] and not kept["history"] and
                  [(h["state"], h["target"]) for h in kept["rehearsal"]["history"]] == [("detected", None), ("sent", TARGET)]
                  and not inbox(TARGET, "bw-notice"), "shadow record")
            print("PASS shadow rehearsed one notice, kept what it was and sent nothing")
            for stop, go in ((("rounds", "notice", "--stop", "--force", "--from", TARGET), ()),
                             (("close", "notice", "--why", "over", "--from", "owner"),
                              ("reopen", "notice", "--from", "owner"))):
                run(board, *stop)
                check(notice("tick", "--apply")["result"] == "resting", "a stopped board was looked at")
                rest = notice("guard")
                check(rest["resting"] and not rest["attention"] and rest["failures"] == 0, "a rest raised the guard")
                notice("mode", "active", "--confirm", enrolled["name"], "--legacy-off", expected=2)
                if go:
                    run(board, *go)
                run(board, "rounds", "notice", "--start", "--from", TARGET)
                check(notice("tick", "--apply")["result"] == "shadow" and not notice("health")["resting"], "no return")
            print("PASS a stopped or closed board rests without a failure and goes on after it")
            notice("mode", "active", "--confirm", enrolled["name"], "--legacy-off")
            check("rehearsal" not in notice("events"), "rehearsal carried into active")
            local = bw.read(own/"patrol.json")
            check(local.pop("untested") == [TARGET], "who is to be tested")
            bw.save(own/"patrol.json", local)  # that test was seen above: here on with a coordinator that has passed it
            Dashboard.activity = "work"

            def later(seconds=61):  # only the throwaway local record's clock
                local = bw.read(own/"patrol.json")
                for e in local["events"].values():
                    e["since"] -= seconds
                bw.save(own/"patrol.json", local)

            check(not notice("tick", "--apply")["sent"], "a coordinator in a turn was told at once")
            later()
            sent = notice("tick", "--apply")["sent"]
            items = inbox(TARGET, "bw-notice")
            check(len(sent) == 1 and sent[0]["target"] == TARGET and [i["id"] for i in items] == [sent[0]["message_id"]]
                  and items[0]["from"] == enrolled["name"], "a coordinator in a turn was not told at the deadline")
            check(notice("guard")["owner"] == 0, "the owner was told instead")
            print("PASS a coordinator in a turn got its notice at the deadline, not the owner")
            Dashboard.activity = "wait"
            later()
            check(not notice("tick", "--apply")["sent"], "told twice")
            guard, note = ("guard", "--sticker", "--quiet", "none"), own/"guard-sticker.json"
            # START disconnects the Mac helper. Run the actual guard with only
            # its local notification function replaced, including on retry.
            with patch.dict(os.environ, env, clear=True), patch.object(bw, "notify") as local, \
                    patch.object(bw, "emit") as output, patch.object(bw.sys, "platform", "darwin"):
                module = SimpleNamespace(**runpy.run_path(board))
                for attempt in (1, 2):
                    try:
                        bw.main(module, ["guard", "notice", "--sticker", "--notify", "--quiet", "none"])
                    except SystemExit as exc:
                        check(exc.code == 4, "unexpected guard result")
                    else:
                        raise AssertionError("owner alert missing")
                    check(local.call_count == attempt and "sticker_failed" not in output.call_args.kwargs,
                          "storage alone silenced the local notification")
            print("PASS a stored sticker with no display fell back to the mocked Mac notification on both checks")
            for _ in range(2):
                alert = notice(*guard, expected=4)
                check(alert["owner"] == 1 and "sticker_failed" not in alert, "sticker")
            up = bw.read(note)["note"]
            identity = bw.read(own/"owner.json")
            check(up["stored"] is True and worker in up["question"] and len(up["keys"]) == 1
                  and not up["shown"] and note.stat().st_mode & 0o777 == 0o600
                  and mail.sticker(identity, up)["status"] == "pending", "sticker record")
            sample = notice(*guard, "--sample")  # only the test sticker, even with an outstanding owner alert
            memo = bw.read(note)
            check(sample == dict(result="sample", stored=True, phone="ready",
                                 status="helper_unavailable" if sys.platform == "darwin" else "mac_required")
                  and memo["note"] == up and len(memo["back"]) == 1, "sample")
            notice(*guard, expected=4)
            check(len(bw.read(note)["back"]) == 1, "a sample went before it could be seen")
            memo = bw.read(note)
            memo["back"][0]["after"] = time.time() - 1  # its time is over
            bw.save(note, memo)
            notice(*guard, expected=4)
            check(not bw.read(note)["back"] and bw.read(note)["note"] == up, "a sample stayed up")
            print("PASS sample reported the display status without handling the outstanding alert, and went by itself")
            run(board, "set", "notice", worker, "--status", "standby")
            notice("tick", "--apply")
            check(not notice(*guard)["attention"] and not note.exists() and mail.sticker(identity, up)["status"] == "dismissed",
                  "sticker not taken back")
            run(board, "set", "notice", worker, "--status", "blocked")
            notice("tick", "--apply")
            for _ in range(2):
                later()
                notice("tick", "--apply")
            notice(*guard, expected=4)
            anew = bw.read(note)["note"]
            check(anew["request"] != up["request"], "a new matter under an old number")

            # The phone: ORRERY's own code that lists the stickers and puts one away or answers it (dashboard/mobile_stickers.py),
            # on the throwaway Mail, with the sender's credential from the runtime folder as dashboard/server.py takes it.
            phone_code = args.mail_src.resolve().parents[2]/"dashboard/mobile_stickers.py"
            check(phone_code.is_file(), "mobile_stickers.py missing from Telemetry checkout")
            phone = SimpleNamespace(**runpy.run_path(str(phone_code)))
            key_file = home/".agentstack/runtime"/("agent_token_" + enrolled["name"])

            def ledger():
                return contextlib.closing(sqlite3.connect("file:%s?mode=ro" % (home/".agentstack/mail/storage.sqlite3"), uri=True))

            def deliver(scope, name, request, resolution):
                r = mail.rpc("tools/call", {"name": "send_sticker", "arguments": dict(
                    project_key=scope, sender_name=name, sender_token=key_file.read_text().strip(), request_id=request,
                    question="Resolve", resolution=resolution)})
                check("resolved" in json.dumps(r), "Mail refused the phone")

            def on_phone(action, words, **more):
                with ledger() as db:
                    db.row_factory = sqlite3.Row
                    card = next(item for item in phone.page(db)["items"] if words in item["question"])
                check(card["name"] == enrolled["name"], "sender on the phone")
                return phone.resolve(ledger, action, dict(key=card["key"], revision=card["revision"], operation_id=str(uuid.uuid4()),
                                                          origin_instance=card["origin_instance"], **more), deliver)

            def signals_left():
                return [p for p in signals.rglob("*.signal") if p.parent.name == enrolled["name"]]
            check(key_file.read_text() == identity["secret"] and key_file.stat().st_mode & 0o777 == 0o600, "credential for the phone")
            held = key_file.read_bytes()
            key_file.unlink()  # as it was before: ORRERY finds no credential for the sender
            try:
                refused = on_phone("dismiss", worker)
            except FileNotFoundError:
                refused = 503
            check(refused == 503, "put away without a credential")
            key_file.write_bytes(held)
            check(on_phone("dismiss", worker) == 200, "the phone could not put a sticker away")
            for _ in range(2):
                check("sticker_failed" not in notice(*guard, expected=4) and
                      (bw.read(note)["note"], bw.read(note)["seen"]) == (None, anew["keys"]), "a sticker put away came back")
            notice(*guard, "--sample")
            check(on_phone("reply", "試し", text="届いた") == 200, "the phone could not answer a sticker")
            check(len(signals_left()) == 1, "an answer is mail to the sender")
            memo = bw.read(note)
            memo["back"][0]["after"] = time.time() - 1
            bw.save(note, memo)
            notice(*guard, expected=4)
            check(not bw.read(note)["back"] and not signals_left(), "an answer was left standing as a notice")
            print("PASS one sticker told each matter once on the real Mail, was taken back, and stayed away once put away")
            print("PASS ORRERY's own phone code put a sticker away and answered one, with the credential lent for it")
            run(board, "close", "notice", "--from", "owner", "--why", "take a break")
        # Mail is now stopped. Repeating the confirmed operation only repairs the mark.
        check(json.loads(run(*retire))["mark_updated"] is True and bw.read(folder/"watcher.json")["mode"] == "retired",
              "offline retirement mark repair")
        print("PASS explicit retry repaired the retirement mark with Mail offline")
        closed = notice("tick", "--apply")
        check(closed["mode"] == "active" and closed["result"] == "resting" and not closed["sent"]
              and closed["uncertain"] == 0 and notice("guard")["resting"], "closed board needed Mail")
        run(board, "reopen", "notice", "--from", "owner")
        check(notice("tick", "--apply")["result"] == "resting", "reopening alone woke the watcher")
        print("PASS closed and stopped active boards rested with Mail offline")
        run(board, "rounds", "notice", "--start", "--from", TARGET)
        with server(args, mail_env, port):
            Dashboard.version_down = True
            notice("tick", "--apply", expected=2)
            failed = notice("guard", expected=4)
            check(failed["failures"] == 1 and not failed["resting"], "a resumed board was still marked as resting")
            Dashboard.version_down = False
            notice("mode", "off")
            check(notice("retire", "--confirm", enrolled["name"])["result"] == "retired", "retire")
            check(not list((home/".agentstack/runtime").glob("agent_token_*Watcher*")), "a retired credential was left to the phone")
        print("PASS a failed first scan after resume left resting and reported its failure")
        dashboard.shutdown()


if __name__ == "__main__":
    main()
