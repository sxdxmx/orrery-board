"""Tests for orrery-board. ORRERY_BOARD_TEST_PYTHON picks the interpreter that runs the command
(the command must also work under macOS /usr/bin/python3, which is 3.9)."""
import datetime
import gzip
import contextlib
import http.client
import traceback
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "bin" / "orrery-board"
PYTHON = os.environ.get("ORRERY_BOARD_TEST_PYTHON", sys.executable)


@pytest.fixture
def env(tmp_path):
    return {"PATH": os.defpath, "HOME": str(tmp_path / "home"), "ORRERY_BOARD_HOME": str(tmp_path / "registry"),
            # Nothing listens on port 9: annotation and live state fail fast and are reported, not fatal.
            "ORRERY_BOARD_DASHBOARD": "http://127.0.0.1:9",
            # Each change shows at once (the viewer's own caching has its own test).
            "ORRERY_BOARD_POSTS_SECONDS": "0", "ORRERY_BOARD_HEALTH_SECONDS": "0", "ORRERY_BOARD_PROCESS_SECONDS": "0",
            "ORRERY_BOARD_RESUME_SETTLE_SECONDS": "0"}


def board(env, *args, check=True):
    result = subprocess.run([PYTHON, str(CLI), *args], env=env, capture_output=True, text=True, timeout=30)
    if check and result.returncode != 0:
        raise AssertionError(result.stderr)
    return result


def members(env, *args):
    return json.loads(board(env, "members", "demo", *args).stdout)


def live(name, **extra):
    row = {"name": name, "running": True, "category": "agent", "act_state": "wait", "resume_capability": "not_required"}
    row.update(extra)
    return row


def assistant(message_id, model, timestamp, **usage):
    """One line of a Claude Code record: an answer and its token counts."""
    return json.dumps({"timestamp": timestamp, "message": {"id": message_id, "role": "assistant", "model": model, "usage": usage}})


class FakeDashboard:
    """Just enough of the ORRERY dashboard: /api/agents, /api/spawn-names, /api/edge-messages, /api/exit,
    /api/jump, /api/annotate, and the pictures: /portrait (a PNG for Galileo only, initials as SVG for any other
    name) and /assets/<mark>.svg."""

    def __init__(self, rows):
        self.rows = {row["name"]: row for row in rows}
        self.messages = []  # one row per recipient, as the Mail database keeps them
        self.health = {"status": "green", "stuck_recipients": [], "blocked_recipients": [], "stalled_recipients": []}
        self.calls = []
        self.after_resume = {}  # fields a member's row takes once resumed (a question on its screen)
        self.agent_lists = 0  # how often /api/agents was asked
        self.edge_calls = 0  # how often /api/edge-messages was asked
        self.edge_down = False  # /api/edge-messages fails while its agents still answer
        self.edge_soft_fail = False  # /api/edge-messages answers a failure with 200, as the real one does: {"ok": false}
        self.agents_broken = False  # /api/agents answers 200 with no agent list; "listed": an error beside an empty list
        self.project = None  # project scope: /api/agents names its scope_mode and project_key, as the real one does
        self.topic_soft_fail = False  # /api/mail/topic answers a failure with 200 (ok false)
        self.version_soft_fail = False  # /api/version answers a failure with 200 (ok false, an error)
        self.topic_api = False  # /api/mail/topic (ORRERY API 80 and later); an older dashboard answers 404
        self.topic_page = 200  # the most posts one /api/mail/topic reply holds
        self.topic_calls = 0
        self.quotas = {"providers": []}  # /api/quotas: what is left of each provider's usage limits
        self.quota_calls = 0
        self.instance = None  # /api/version's mail_instance_id (instance scope); None: a dashboard that names none
        self.version_down = False  # /api/version fails while the other routes answer
        self.on_exit = None  # called with the session an exit was asked for, once its row has stopped (a race in a test)
        self.on_jump = None  # the same for a resume, once its row runs
        self.on_get = None  # called with each GET's path before it is answered
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, data, kind="application/json"):
                body = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                url = urllib.parse.urlparse(self.path)
                if fake.on_get:
                    fake.on_get(url.path)
                if url.path == "/api/spawn-names":
                    self.reply(200, {"providers": [{"id": "claude"}, {"id": "strata", "locality": "local"}]})
                elif url.path == "/portrait":
                    name = urllib.parse.parse_qs(url.query)["name"][0]
                    fake.calls.append(("/portrait", name))
                    if name == "Galileo":
                        self.reply(200, b"\x89PNG Galileo", "image/png")
                    else:
                        self.reply(200, b"<svg>initials</svg>", "image/svg+xml")
                elif url.path == "/api/mail-watcher-health":
                    self.reply(200, fake.health)
                elif url.path == "/api/version" and fake.version_down:
                    self.reply(503, {"ok": False, "error": "busy"})
                elif url.path == "/api/version" and fake.version_soft_fail:
                    self.reply(200, {"ok": False, "error": "booting"})
                elif url.path == "/api/version":
                    self.reply(200, {"api": 85, "scope_mode": "instance" if fake.instance else "project",
                                     "mail_instance_id": fake.instance})
                elif url.path.startswith("/assets/"):
                    self.reply(200, b"<svg>mark</svg>", "image/svg+xml")
                elif url.path == "/api/quotas":
                    fake.quota_calls += 1
                    self.reply(200, fake.quotas)
                elif url.path == "/api/mail/topic" and not fake.topic_api:
                    self.reply(404, {"ok": False, "error": "not found"})
                elif url.path == "/api/mail/topic" and fake.topic_soft_fail:
                    self.reply(200, {"ok": False, "error": "busy"})
                elif url.path == "/api/mail/topic":
                    fake.topic_calls += 1
                    query = urllib.parse.parse_qs(url.query)
                    before = int(query["before_id"][0]) if "before_id" in query else None
                    self.reply(200, fake.topic(query["topic"][0], int(query["limit"][0]), before))
                elif url.path == "/api/edge-messages" and fake.edge_down:
                    self.reply(503, {"ok": False, "error": "busy"})
                elif url.path == "/api/edge-messages" and fake.edge_soft_fail:
                    self.reply(200, {"ok": False, "error": "AGENTSTACK_PROJECT_KEY or AGENTSTACK_VAULT is not configured"})
                elif url.path == "/api/agents" and fake.agents_broken:
                    self.reply(200, dict({"ok": False, "error": "busy"}, **({"agents": []} if fake.agents_broken == "listed" else {})))
                elif url.path == "/api/edge-messages":
                    fake.edge_calls += 1
                    query = urllib.parse.parse_qs(url.query)
                    self.reply(200, {"ok": True, "messages": fake.edge(query["a"][0], query["b"][0], int(query["limit"][0]))})
                else:
                    fake.agent_lists += 1
                    reply = {"ts": 0, "agents": [dict({"mail_instance_id": fake.instance}, **row) if fake.instance else row
                                                 for row in fake.rows.values()]}
                    if fake.instance:  # instance scope (API 62): the roster and each of its rows name their Mail
                        reply.update(scope_mode="instance", mail_instance_id=fake.instance)
                        if fake.project:  # a mixed answer (a dashboard between scopes) names a project too
                            reply["project_key"] = fake.project
                    elif fake.project:  # project scope: the roster and each row name their project (dashboard/server.py)
                        reply.update(scope_mode="project", project_key=fake.project)
                        reply["agents"] = [dict({"project_key": fake.project}, **row) for row in reply["agents"]]
                    self.reply(200, reply)

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.calls.append((self.path, payload.get("session") or payload.get("name")))
                self.reply(*fake.act(self.path, payload))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def act(self, path, payload):
        if path == "/api/annotate":
            self.rows[payload["name"]]["annot"] = {"role": payload.get("role"), "group": payload.get("group")}
            return 200, {"ok": True}
        row = self.rows[payload["session"]]
        if path == "/api/exit":
            row.update(running=False, category="retired", act_state=None, resume_capability="ready")
            if self.on_exit:
                self.on_exit(payload["session"])
            return 200, {"ok": True, "actions": ["exit-sent"]}
        if row.get("resume_capability") not in ("ready", "verification_required"):
            return 400, {"ok": False, "error": "refused", "resume_capability": row.get("resume_capability")}
        row.update(running=True, category="agent", act_state="wait", resume_capability="not_required")
        row.update(self.after_resume.get(payload["session"], {}))
        if self.on_jump:
            self.on_jump(payload["session"])
        return 200, {"ok": True, "actions": ["resume-command-accepted"]}

    def posted(self, path):
        return [agent for called, agent in self.calls if called == path]

    def topic(self, topic, limit, before=None):
        """The posts of a topic as /api/mail/topic lists them: newest first, each with every recipient, paged by id."""
        posts = {}
        for row in self.messages:
            if row.get("topic") != topic:
                continue
            post = posts.setdefault(row["id"], {
                "id": row["id"], "ts": row["ts"], "ts_unix": row["ts_unix"], "sender": row["sender"], "subject": row["subject"],
                "body_md": row["body"], "importance": row.get("importance", "normal"), "ack_required": False,
                "thread_id": None, "reply_to": None, "recipients": []})
            post["recipients"].append({"name": row["recipient"], "kind": row["kind"], "read_ts": row.get("read_ts"), "ack_ts": None})
        ordered = sorted(posts.values(), key=lambda post: post["id"], reverse=True)
        if before is not None:
            ordered = [post for post in ordered if post["id"] < before]
        page = ordered[:min(limit, self.topic_page)]
        more = len(ordered) > len(page)
        return {"ok": True, "topic": topic, "order": "newest_first", "count": len(page), "has_more": more,
                "messages": page, "next_before_id": page[-1]["id"] if page else None}

    def edge(self, a, b, limit=200):
        """The messages between two agents, newest first and at most ``limit`` of them, every topic together,
        one row each (the dashboard keeps the first recipient row it meets)."""
        rows, seen = [], set()
        for message in sorted(self.messages, key=lambda message: message["ts_unix"], reverse=True):
            if {message["sender"], message["recipient"]} == {a, b} and message["id"] not in seen:
                seen.add(message["id"])
                rows.append(message)
        return rows[:min(200, limit)]


def test_roster_and_post_lists(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    board(env, "add", "demo", "AceAlpha", "--role", "slides", "--owns", "decks/ch01/source.html", "--no-annotate")
    board(env, "add", "demo", "BoldBeta", "--role", "verify", "--no-annotate")

    post = members(env, "--from", "CoolChief", "--to", "AceAlpha")
    assert post == {"topic": "board-demo", "subject_prefix": "[demo]", "to": ["AceAlpha"], "bcc": ["BoldBeta"]}
    assert members(env, "--from", "AceAlpha", "--to", "all")["to"] == ["BoldBeta", "CoolChief"]
    assert members(env, "--from", "AceAlpha", "--to", "all")["bcc"] == []
    assert board(env, "members", "demo", "--to", "NoSuchAgent", check=False).returncode != 0

    board(env, "set", "demo", "BoldBeta", "--status", "done", "--task", "checked ch01")
    saved = json.loads((work / ".orrery-board" / "demo" / "members.json").read_text())["members"]
    assert saved["BoldBeta"]["status"] == "done" and saved["BoldBeta"]["task"] == "checked ch01"
    assert saved["AceAlpha"]["owns"] == ["decks/ch01/source.html"]
    assert saved["CoolChief"]["role"] == "coordinator"

    board(env, "set", "demo", "BoldBeta", "--desired", "left")
    assert members(env, "--from", "CoolChief", "--to", "AceAlpha")["bcc"] == []

    status = board(env, "status", "demo").stdout
    assert "dashboard unreachable" in status and "AceAlpha" in status and "goal: ship it" in status
    assert board(env, "list").stdout.split()[0] == "demo"


def test_init_refuses_bad_names_and_duplicates(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    assert board(env, "init", "Bad Name", "--dir", str(work), "--goal", "x", check=False).returncode != 0
    board(env, "init", "demo", "--dir", str(work), "--goal", "x")
    assert board(env, "init", "demo", "--dir", str(work), "--goal", "x", check=False).returncode != 0
    assert board(env, "set", "demo", "Nobody", "--status", "done", check=False).returncode != 0


def test_pause_exits_only_ready_idle_members_and_resume_brings_the_team_back(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    fake = FakeDashboard([live("CoolChief"), live("AceAlpha"), live("BoldBeta", act_state="work"), live("CalmGamma")])
    env["ORRERY_BOARD_DASHBOARD"] = fake.url
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    for agent in ("AceAlpha", "BoldBeta", "CalmGamma"):
        board(env, "add", "demo", agent, "--role", "worker", "--no-annotate")
    for agent in ("CoolChief", "AceAlpha", "BoldBeta"):
        board(env, "set", "demo", agent, "--desired", "paused")

    assert "would exit AceAlpha" in board(env, "pause", "demo", "--from", "CoolChief", "--dry-run", check=False).stdout
    assert fake.posted("/api/exit") == []

    result = board(env, "pause", "demo", "--from", "CoolChief", check=False)
    assert result.returncode == 1  # BoldBeta is busy and CalmGamma has not marked itself paused
    assert fake.posted("/api/exit") == ["AceAlpha"]
    assert "busy       BoldBeta" in result.stdout and "not ready  CalmGamma" in result.stdout
    assert "kept       CoolChief" in result.stdout and fake.rows["CoolChief"]["running"]
    saved = json.loads((work / ".orrery-board" / "demo" / "members.json").read_text())["members"]
    assert saved["AceAlpha"]["desired"] == "paused" and "paused_at" in saved["AceAlpha"]
    assert saved["CalmGamma"]["desired"] == "active"

    # A reboot later: the coordinator is gone too, and one member is past ORRERY's retention.
    fake.rows["CoolChief"].update(running=False, category="gone", act_state=None, resume_capability="ready")
    fake.rows["DeadDelta"] = {"name": "DeadDelta", "running": False, "category": "retired",
                              "resume_capability": "retention_expired"}
    board(env, "add", "demo", "DeadDelta", "--role", "worker", "--no-annotate")
    result = board(env, "resume", "demo", check=False)
    assert result.returncode == 1  # DeadDelta cannot come back
    assert fake.posted("/api/jump") == ["CoolChief", "AceAlpha"]  # coordinator first
    assert "retention_expired" in result.stdout and "orrery-board brief demo DeadDelta" in result.stdout
    assert "--to CoolChief" in result.stdout  # an outside caller wakes only the coordinator
    assert fake.rows["AceAlpha"]["annot"] == {"role": "worker", "group": "demo"}
    saved = json.loads((work / ".orrery-board" / "demo" / "members.json").read_text())["members"]
    assert saved["CoolChief"]["desired"] == saved["AceAlpha"]["desired"] == saved["BoldBeta"]["desired"] == "active"
    assert "resumed_at" in saved["AceAlpha"] and saved["DeadDelta"]["desired"] == "active"


def test_brief_hands_a_member_over(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    board(env, "add", "demo", "AceAlpha", "--role", "slides", "--owns", "decks/ch01/source.html",
          "--task", "第1章を直す", "--no-annotate")
    text = board(env, "brief", "demo", "AceAlpha").stdout
    for part in ("ship it", str(work), "decks/ch01/source.html", "第1章を直す", "board-demo", "CoolChief"):
        assert part in text
    assert "fetch_topic" in board(env, "brief", "demo", "CoolChief").stdout
    # A member reads the member rules; the coordinator's brief starts with the coordinator rules (the plain skill has
    # none of them) and asks it to let ORRERY name children, whatever its role is called.
    assert "`orrery-board skill` で読んで従って" in text and "--coordinator" not in text
    roster_file = work / ".orrery-board" / "demo" / "members.json"
    roster = json.loads(roster_file.read_text())
    roster["members"]["CoolChief"]["role"] = "窓口役 + coordinator"  # a role named in words of the team's own
    roster_file.write_text(json.dumps(roster))
    lead = board(env, "brief", "demo", "CoolChief").stdout.splitlines()
    assert "`orrery-board skill --coordinator`" in lead[1] and "窓口役の決まりを読みました" in lead[1]
    assert "名前を指定しないで" in lead[2] and "orrery-board add" in lead[2]
    assert not any("`orrery-board skill` で読んで従って" in line for line in lead)


def usage_board(env, tmp_path, worker_record):
    """A board whose coordinator, Strata worker and Codex worker have records, plus an outside helper."""
    work = tmp_path / "work"
    work.mkdir()
    records = tmp_path / "records"
    (records / "chief" / "subagents").mkdir(parents=True)
    first = assistant("m1", "claude-sonnet-5-5", "2026-12-04T00:00:01Z", input_tokens=10, output_tokens=100,
                      cache_creation_input_tokens=1000, cache_creation={"ephemeral_1h_input_tokens": 1000})
    (records / "chief.jsonl").write_text("\n".join([
        json.dumps({"timestamp": "2026-12-04T00:00:00Z", "message": {"role": "user", "content": "no usage here"}}),
        first, first,  # one answer is written as one line per content block
        assistant("m2", "claude-sonnet-5-5", "2026-12-04T00:00:02Z", cache_read_input_tokens=1000000, output_tokens=1000),
        assistant("m3", "<synthetic>", "2026-12-04T00:00:03Z", input_tokens=0, output_tokens=0),
    ]) + "\n")
    (records / "chief" / "subagents" / "agent-1.jsonl").write_text(
        assistant("s1", "claude-haiku-5-5", "2026-12-04T00:00:04Z", input_tokens=200000) + "\n")
    (records / "helper.jsonl").write_text("\n".join([
        assistant("h1", "claude-opus-5-5", "2020-01-01T00:00:00Z", input_tokens=1000000),  # before the board started
        assistant("h2", "claude-opus-5-5", "2100-01-01T00:00:00Z", input_tokens=1000000),
    ]) + "\n")
    fake = FakeDashboard([
        live("CoolChief", harness_kind="claude", transcript_path=str(records / "chief.jsonl")),
        live("AceAlpha", harness_kind="dsh", provider="strata", model_id="qwen-test", transcript_path=str(worker_record)),
        live("BoldBeta", harness_kind="codex"),
        live("OutsideOwl", harness_kind="claude", transcript_path=str(records / "helper.jsonl")),
    ])
    env["ORRERY_BOARD_DASHBOARD"] = fake.url
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    for agent in ("AceAlpha", "BoldBeta"):
        board(env, "add", "demo", agent, "--role", "worker", "--no-annotate")


DSH_RECORD = "\n".join([
    json.dumps({"type": "assistant/message", "time": 1796342400000,
                "data": {"usage": {"inputTokens": 5, "outputTokens": 50, "cacheReadTokens": 500, "cacheWriteTokens": 100}}}),
    json.dumps({"type": "turn/end", "time": 1796342401000, "data": {"reason": {"kind": "error", "error": {"status": 502}}}}),
]) + "\n"


def test_usage_adds_up_each_members_record_and_prices_it(env, tmp_path):
    worker = tmp_path / "worker.jsonl"
    worker.write_text(DSH_RECORD)
    usage_board(env, tmp_path, worker)

    report = json.loads(board(env, "usage", "demo", "--with", "OutsideOwl", "--json").stdout)
    agents = {item["agent"]: item for item in report["agents"]}
    sonnet = agents["CoolChief"]["models"]["claude-sonnet-5-5"]
    assert sonnet["calls"] == 2 and sonnet["cache_write_1h"] == 1000 and sonnet["cache_read"] == 1000000
    assert sonnet["cost"] == pytest.approx((10 * 2 + 1000 * 4 + 100 * 10 + 1000000 * 0.1 + 1000 * 10) / 1e6)
    assert agents["CoolChief"]["models"]["claude-haiku-5-5 >100K"]["cost"] == pytest.approx(0.1)
    strata = agents["AceAlpha"]["models"]["qwen-test (local)"]
    assert strata["total"] == 655 and strata["cost"] == 0
    assert agents["AceAlpha"]["notes"] == ["turns that ended in an error: 1"]
    assert agents["BoldBeta"]["models"] == {} and agents["BoldBeta"]["notes"][0].startswith("not counted")
    assert agents["OutsideOwl"]["models"]["claude-opus-5-5"]["calls"] == 1  # counted from the board's start
    assert report["total_cost"] == pytest.approx(sonnet["cost"] + 0.1 + 4.0, abs=1e-4)
    # BoldBeta runs Codex, whose records are not read: the total says that it is not the whole.
    assert report["not_counted"] == ["BoldBeta"] and report["cost_incomplete"] is True

    table = board(env, "usage", "demo", "--with", "OutsideOwl").stdout
    assert "qwen-test (local)" in table and "from the board's start" in table and "$4.22+?" in table
    assert "the total is of 3 of the 4 agents" in table
    board(env, "handover", "demo", "BoldBeta", "AceAlpha", "--from", "owner", "--no-annotate")
    board(env, "usage", "demo")  # one who left is still listed, and still not counted
    assert board(env, "usage", "demo", "--since", "yesterday", check=False).returncode != 0


ZSTD = shutil.which("zstd") or next((p for p in ("/opt/homebrew/bin/zstd", "/usr/local/bin/zstd") if os.path.exists(p)), None)


@pytest.mark.skipif(ZSTD is None, reason="needs the zstd command")
def test_usage_reads_compressed_dsh_records(env, tmp_path):
    plain = tmp_path / "worker.jsonl"
    plain.write_text(DSH_RECORD)
    subprocess.run([ZSTD, "-q", str(plain), "-o", str(tmp_path / "worker.jsonl.zstd")], check=True)
    usage_board(env, tmp_path, tmp_path / "worker.jsonl.zstd")
    report = json.loads(board(env, "usage", "demo", "--json").stdout)
    strata = next(item for item in report["agents"] if item["agent"] == "AceAlpha")["models"]["qwen-test (local)"]
    assert strata["total"] == 655


def audit_stamp(second):
    return "2024-01-01T00:00:%02dZ" % second


def audit_call(second, name, command=None):
    args = {"command": command} if command is not None else {"query": "not for display"}
    return json.dumps({"type": "assistant", "timestamp": audit_stamp(second), "message": {"role": "assistant", "content": [
        {"type": "tool_use", "name": name, "id": "call-%d" % second, "input": args}]}})


@pytest.fixture
def audit_board(env, tmp_path):
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # keep the interpreter's import cache out of the file snapshot on macOS
    chief, worker = tmp_path / "chief.jsonl", tmp_path / "worker.jsonl"
    work, fake = team(env, tmp_path,
                      live("CoolChief", harness_kind="claude", transcript_path=str(chief)),
                      live("AceAlpha", harness_kind="dsh", transcript_path=str(worker)),
                      live("BoldBeta", harness_kind="codex", transcript_path=str(chief)),
                      live("OutsideOwl", harness_kind="claude", transcript_path=str(chief)))
    folder = work / ".orrery-board" / "demo"
    header = folder / "board.json"
    data = json.loads(header.read_text())
    data.update(created_at=audit_stamp(10), closed={"at": audit_stamp(50)})
    header.write_text(json.dumps(data))
    roster = folder / "members.json"
    members = json.loads(roster.read_text())
    members["members"]["AceAlpha"]["desired"] = "left"
    roster.write_text(json.dumps(members))
    fake.instance = WATCHED_INSTANCE
    fake.calls.clear()
    try:
        yield SimpleNamespace(folder=folder, header=header, chief=chief, worker=worker, fake=fake)
    finally:
        fake.server.shutdown()
        fake.server.server_close()


def test_audit_lists_only_calls_on_the_roster_in_open_periods(env, audit_board):
    case = audit_board
    search = audit_call(10, "WebSearch")
    case.chief.write_text("\n".join([
        audit_call(9, "WebFetch"), search, search,
        audit_call(20, "Bash", "ls; curl -s https://example.org && git fetch origin || git clone https://example.org/r"),
        audit_call(30, "Bash", "git clone hidden"), audit_call(40, "Bash", "pip install numpy"),
        audit_call(50, "WebFetch"), audit_call(51, "Bash", "wget after"),
        json.dumps({"timestamp": audit_stamp(45), "message": {"role": "user", "content": [
            {"type": "tool_result", "content": "curl example.org"}, {"type": "tool_use", "name": "WebFetch"}]}}),
    ]) + "\n")
    extra = case.chief.parent / "chief" / "subagents"
    extra.mkdir(parents=True)
    (extra / "child.jsonl").write_text(audit_call(15, "mcp__Web_fetch") + "\n")
    header = json.loads(case.header.read_text())
    header["closings"] = [{"at": audit_stamp(30), "reopened_at": audit_stamp(40)}]
    case.header.write_text(json.dumps(header))
    report = json.loads(board(env, "audit", "demo", "--json").stdout)
    assert report["board"] == "demo" and report["not_counted"] == ["AceAlpha", "BoldBeta"]
    assert [a["agent"] for a in report["agents"]] == ["CoolChief", "AceAlpha", "BoldBeta"]
    chief = report["agents"][0]
    assert chief["counted"] and chief["counts"] == {"web": 2, "git": 1, "download": 1, "package": 1}
    assert [(r["file"], r["lines"]) for r in chief["records"]] == [("chief.jsonl", 9), ("child.jsonl", 1)]
    assert [(e["tool"], e["command"]) for e in chief["events"]] == [
        ("WebSearch", None), ("mcp__Web_fetch", None), ("Bash", "curl -s https://example.org"),
        ("Bash", "git clone https://example.org/r"), ("Bash", "pip install numpy")]
    assert [[datetime.datetime.fromisoformat(stamp).timestamp() - 1704067200 for stamp in gap] for gap in report["closed"]] == [[30, 40]]
    text = board(env, "audit", "demo").stdout
    assert text.count("left out, as the board was closed") == 1
    assert "web 2" in text and "child.jsonl" in text and "not for display" not in text
    assert len([line for line in text.splitlines() if "Bash" in line]) == 3
    window = json.loads(board(env, "audit", "demo", "--since", "2024-01-01T09:00:20+09:00",
                              "--until", audit_stamp(40), "--json").stdout)
    assert window["agents"][0]["counts"] == {"git": 1, "download": 1} and window["closed"]
    assert not json.loads(board(env, "audit", "demo", "--until", audit_stamp(30), "--json").stdout)["closed"]
    for option in ("--since", "--until"):
        assert board(env, "audit", "demo", option, "later", check=False).returncode
    for since in (40, 41):  # an empty range would count nothing
        assert board(env, "audit", "demo", "--since", audit_stamp(since), "--until", audit_stamp(40), check=False).returncode
    assert board(env, "audit", "missing", check=False).returncode


def test_audit_reads_a_whole_claude_record_and_counts_each_call_once(env, audit_board):
    """As Claude Code writes them: what goes to the model is kept again without a time, a fork's record repeats the message
    that started it, and the subagents of a workflow have a folder of their own."""
    case, call = audit_board, audit_call(20, "WebSearch")
    sent = json.dumps({"type": "api-request-blob", "message": json.loads(call)["message"]})
    case.chief.write_text(call + "\n" + sent + "\n")
    flow = case.chief.parent / "chief" / "subagents" / "workflows" / "wf_1"
    flow.mkdir(parents=True)
    (flow.parent.parent / "fork.jsonl").write_text(call + "\n")
    (flow / "agent.jsonl").write_text(audit_call(21, "WebFetch") + "\n")
    chief = json.loads(board(env, "audit", "demo", "--json").stdout)["agents"][0]
    assert chief["counted"] and [event["tool"] for event in chief["events"]] == ["WebSearch", "WebFetch"]
    assert [(r["file"], r["bad_lines"]) for r in chief["records"]] == [("chief.jsonl", 0), ("fork.jsonl", 0), ("agent.jsonl", 0)]


def test_audit_marks_calls_outside_a_members_stay_on_the_roster(env, audit_board):
    case = audit_board
    case.chief.write_text("\n".join(audit_call(second, "WebSearch") for second in (12, 20, 28, 35, 42)) + "\n")
    roster = case.folder / "members.json"
    data = json.loads(roster.read_text())
    data["members"]["CoolChief"].update(spans=[[audit_stamp(15), audit_stamp(25)]], added_at=audit_stamp(30), desired="left",
                                        left_at=audit_stamp(40))
    roster.write_text(json.dumps(data))
    chief = json.loads(board(env, "audit", "demo", "--json").stdout)["agents"][0]
    assert chief["counts"] == {"web": 5} and [event["member"] for event in chief["events"]] == [False, True, False, True, False]
    assert board(env, "audit", "demo").stdout.count("WebSearch (not on the roster then)") == 3


def test_audit_tells_when_a_record_begins_only_after_its_member_joined(env, audit_board):
    """The dashboard points to a member's newest conversation: calls from before a new one are in a record it does not name."""
    case, begun = audit_board, 1704067200
    roster = case.folder / "members.json"
    data = json.loads(roster.read_text())
    for record in data["members"].values():
        record["added_at"] = audit_stamp(20)
    roster.write_text(json.dumps(data))
    header = json.loads(case.header.read_text())
    header["closed"]["at"] = "2024-01-01T03:00:00Z"
    case.header.write_text(json.dumps(header))
    helper = case.chief.parent / "chief" / "subagents" / "helper.jsonl"  # one of these begins whenever it is called
    helper.parent.mkdir(parents=True)
    helper.write_text(json.dumps({"type": "user", "timestamp": "2024-01-01T02:00:00Z"}) + "\n")
    for second, whole in ((79, True), (81, False)):  # a member joins as it starts, give or take a minute
        case.chief.write_text(json.dumps({"type": "user", "timestamp": cli_module().iso_time(begun + second)}) + "\n")
        case.worker.write_text(json.dumps({"type": "turn/start", "time": (begun + second) * 1000}) + "\n")
        agents = json.loads(board(env, "audit", "demo", "--json").stdout)["agents"][:2]
        assert [(agent["counted"], agent["counts"]) for agent in agents] == [(whole, {} if whole else None)] * 2
    assert board(env, "audit", "demo").stdout.count("jsonl: begins only at") == 2
    later = json.loads(board(env, "audit", "demo", "--since", "2024-01-01T00:01:30Z", "--json").stdout)["agents"][:2]
    assert all(agent["counted"] for agent in later)


@pytest.mark.skipif(ZSTD is None, reason="needs the zstd command")
def test_audit_reads_compressed_dsh_calls_of_a_departed_member(env, audit_board):
    case = audit_board

    def call(second, name, args, kind="tool/call"):
        return json.dumps({"time": 1704067200000 + second * 1000 + 123, "type": kind,
                           "data": {"callId": "step-1", "name": name, "arguments": json.dumps(args)}})

    case.worker.write_text("\n".join([
        call(5, "web_search", {}), call(17, "web_search", {"query": "not for display"}),
        call(18, "bash", {"command": "cd build\nbrew install demo | git clone lib", "description": "wget ignored"}),
        call(19, "bash", {"command": "curl ignored"}, "tool/result")]) + "\n")
    packed = case.worker.with_suffix(".jsonl.zstd")
    subprocess.run([ZSTD, "-q", str(case.worker), "-o", str(packed)], check=True)
    case.worker.unlink()
    case.fake.rows["AceAlpha"]["transcript_path"] = str(packed)
    text = board(env, "audit", "demo", "--json").stdout
    assert "not for display" not in text and "ignored" not in text
    worker = json.loads(text)["agents"][1]
    assert worker["counted"] and worker["records"] == [{"file": packed.name, "lines": 4, "bad_lines": 0}]
    assert [(e["tool"], e["command"]) for e in worker["events"]] == [
        ("web_search", None), ("bash", "brew install demo"), ("bash", "git clone lib")]
    assert datetime.datetime.fromisoformat(worker["events"][0]["time"]).timestamp() == 1704067217.123


def test_audit_explains_gaps_instead_of_counting_unreadable_as_zero(env, audit_board):
    case = audit_board
    case.chief.write_text(audit_call(15, "Bash", "ls; git fetch origin") + "\n")
    data = json.loads(board(env, "audit", "demo", "--json").stdout)
    chief, absent, codex = data["agents"]
    assert chief["counted"] and chief["counts"] == {} and not chief["events"]
    assert not absent["counted"] and absent["counts"] is None and "not found" in absent["notes"][0]
    assert not codex["counted"] and codex["counts"] is None and "not read" in codex["notes"][0]
    assert codex["records"] == []
    text = board(env, "audit", "demo").stdout
    assert text.count("unreadable") == 2 and text.count("0 recorded") == 1
    case.chief.write_text(audit_call(17, "WebFetch") + "\n{bad\n")
    del case.fake.rows["BoldBeta"]
    del case.fake.rows["AceAlpha"]["transcript_path"]
    data = json.loads(board(env, "audit", "demo", "--json").stdout)
    chief, absent, missing = data["agents"]
    assert not chief["counted"] and chief["counts"] == {"web": 1} and chief["records"][0]["bad_lines"] == 1
    assert "no conversation record" in absent["notes"][0] and "not on the dashboard" in missing["notes"][0]
    case.fake.agents_broken = True
    offline = json.loads(board(env, "audit", "demo", "--json").stdout)
    assert all(a["counts"] is None and "dashboard unavailable" in a["notes"] for a in offline["agents"])


def test_audit_refuses_members_before_lookup_and_does_not_write(env, audit_board, tmp_path):
    case = audit_board
    case.chief.write_text(audit_call(20, "WebSearch") + "\n")
    requests = []
    case.fake.on_get = requests.append
    for caller in ("CoolChief", "AceAlpha"):  # even after leaving
        result = board(dict(env, AGENT_NAME=caller), "audit", "demo", "--json", check=False)
        assert result.returncode and "only the owner" in result.stderr and not result.stdout
    assert requests == []

    def snapshot():
        return {f: (f.stat().st_mtime_ns, f.read_bytes()) for f in tmp_path.rglob("*") if f.is_file()}

    before = snapshot()
    result = board(dict(env, AGENT_NAME="OutsideOwl"), "audit", "demo", "--json")
    assert json.loads(result.stdout)["agents"][0]["counts"] == {"web": 1}
    assert snapshot() == before and requests == ["/api/version", "/api/agents"] and not case.fake.calls
    case.fake.rows["CoolChief"]["mail_instance_id"] = OTHER_INSTANCE
    assert not json.loads(board(env, "audit", "demo", "--json").stdout)["agents"][0]["records"]
    del case.fake.rows["CoolChief"]["mail_instance_id"]
    case.fake.project = "mixed"
    assert not json.loads(board(env, "audit", "demo", "--json").stdout)["agents"][0]["records"]
    move = case.folder / ".rebind.json"
    move.write_text("{}")
    assert board(env, "audit", "demo", check=False).returncode and move.read_text() == "{}"


def test_audit_skips_unrelated_sessions_and_rechecks_the_roster_before_printing(env, audit_board, monkeypatch, capsys):
    cli = cli_module()
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    monkeypatch.setenv("AGENT_NAME", "OutsideOwl")
    monkeypatch.setattr(cli, "by_its_turns", lambda _: pytest.fail("activity lookup reads unrelated sessions"))
    seen = []
    original = cli.record_path

    def locate(row):
        seen.append(row["name"])
        return original(row)

    monkeypatch.setattr(cli, "record_path", locate)
    audit_board.chief.write_text(audit_call(20, "WebSearch") + "\n")
    assert cli.audit_report("demo")["agents"][0]["counts"] == {"web": 1}
    assert seen == ["CoolChief", "AceAlpha"]

    def worked(path):  # on a board at work the roster changes all the time
        roster = audit_board.folder / "members.json"
        data = json.loads(roster.read_text())
        data["members"]["BoldBeta"]["updated_at"] = path
        roster.write_text(json.dumps(data))

    audit_board.fake.on_get = worked
    assert cli.audit_report("demo")["agents"][0]["counts"] == {"web": 1}

    def joined(path):
        if path == "/api/agents":
            roster = audit_board.folder / "members.json"
            data = json.loads(roster.read_text())
            data["members"][newcomer] = {"role": "worker"}
            roster.write_text(json.dumps(data))

    audit_board.fake.on_get = joined
    for newcomer, reason in (("LateLark", "changed during the audit"), ("OutsideOwl", "only the owner")):
        with pytest.raises(SystemExit, match=reason):
            cli.cmd_audit(SimpleNamespace(name="demo", since=None, until=None, json=True))
        assert not capsys.readouterr().out


def test_audit_redacts_before_truncating_in_text_and_json(env, audit_board):
    commands = ['curl -H "Authorization: Bearer abc" https://example.org',
                "wget https://example.org/?token=hidden", "curl https://example.org/?unrelated=hidden",
                "gh api --key hidden", "curl --password=hidden", "ssh -o Secret:hidden host",
                "curl --token='hidden value'", "wget https://name:hidden@example.org",
                r'curl -d "{\"password\":\"hidden\"}"', "curl -H 'Cookie: sid=hidden' x", "curl --oauth2-bearer hidden x",
                "curl https://example.org/" + "x" * 200, "curl 'two\nlines'"]
    audit_board.chief.write_text(audit_call(20, "Bash", "; ".join(commands)) + "\n")
    text = board(env, "audit", "demo").stdout
    raw = board(env, "audit", "demo", "--json").stdout
    for output in (text, raw):
        assert "abc" not in output and "hidden" not in output and "Bearer" not in output and "…" in output
    heads = [e["command"] for e in json.loads(raw)["agents"][0]["events"]]
    assert len(heads) == len(commands) and all(0 < len(h) <= 160 and "\n" not in h for h in heads)
    assert all(h.endswith("…") for h in heads[:-1]) and len(heads[-2]) == 160


def test_audit_matches_shell_command_heads_and_web_tools():
    cli = cli_module()
    cases = {
        "git": ["git clone local", "git fetch http://test", "git pull https://test", "git ls-remote git@host:repo",
                "git remote add o ssh://host/repo", "git submodule add https://test"],
        "github": ["gh repo view"],
        "download": ["/usr/bin/CURL -s x", "Wget x"],
        "package": ["brew install", "brew fetch", "brew upgrade", "brew tap", "pip install", "pip3 download",
                    "python -m pip install", "python3 -m pip download", "uv pip install", "uv add", "uvx", "pipx",
                    "npm install", "pnpm i", "yarn add", "npx", "cargo install", "cargo add", "cargo fetch",
                    "go get", "go install", "lake update", "lake exe cache get", "apt install", "apt-get install",
                    "conda install", "mamba install"],
        "remote": ["ssh h", "scp f h:a", "rsync -a host:path .", "rsync . me@host:/tmp", "nc", "telnet"],
    }
    for kind, commands in cases.items():
        assert list(cli.audit_matches("BASH", {"command": " && ".join(commands)})) == [(kind, s) for s in commands]
    local = """ls; git fetch origin && git pull || git ls-remote origin | git remote add o local
git submodule update; rsync . ./copies; git status https://example.org; brew list; lake exe other get
echo 'example; git clone repo' "test && curl x"; printf data # note | wget y
cat <<'EOF'
curl not-a-call
EOF
echo done"""
    assert not list(cli.audit_matches("Bash", {"command": local}))
    for tool in ("WebSearch", "webfetch", "mcp__web_search", "WEB_FETCH", "mcp__fetch_url", "browser_open",
                 "ChromeTabs", "mcp__playwright__go"):
        assert list(cli.audit_matches(tool, {})) == [("web", None)]
    assert not list(cli.audit_matches("Write", {"command": "curl x"}))
    assert list(cli.audit_matches("Monitor", {"command": "tail -f log | curl -d @- x"})) == [("download", "curl -d @- x")]
    assert list(cli.audit_matches("Monitor", {"ws": {"url": "wss://test"}})) == [("web", None)]


@pytest.mark.parametrize("command,found", [
    ("timeout -k 5 30 git clone --depth 1 https://test/r", ["git clone --depth 1 https://test/r"]),
    ("timeout $LIMIT curl x", ["curl x"]),
    ("for n in 1 2; do curl -O https://test/$n; done", ["curl -O https://test/$n"]),
    ("if ! wget -q x; then brew install y; else npx z; fi", ["wget -q x", "brew install y", "npx z"]),
    ("curl x 2>&1 & curl y &> log; wait", ["curl x 2>&1", "curl y &> log"]),
    ('TAG=$(curl -s "https://test/x y" | head -1)', ['curl -s "https://test/x y"']),
    ('echo "it is $(curl -s "https://test/x y"); curl no"', ['curl -s "https://test/x y"']),
    ("diff <(curl x) `wget y`; get() { curl z; }", ["curl x", "wget y", "curl z"]),
    ("(cd src && git -C r -c a=b fetch https://test/r)", ["git -C r -c a=b fetch https://test/r"]),
    ("sudo -u me -E apt-get -y install x; sshpass -p hidden ssh host", ["apt-get -y install x", "ssh host"]),
    ("env -i A=1 bash -lc 'curl \"x;y\" | tee z'; eval 'curl w'", ['curl "x;y"', "curl w"]),
    ("bash -c \"$(curl -fsSL x)\"; eval \"$(curl y)\"; sh -c 'z=$(curl z)'", ["curl -fsSL x", "curl y", "curl z"]),
    ('(bash -c "gh $(curl $(cat url))")', ["curl $(cat url)", "gh …"]),
    ("nohup nice -n 10 python3.12 -I -m pip install x > log 2>&1 &", ["python3.12 -I -m pip install x > log 2>&1"]),
    ("\"$PY\" -m pip install x; 2>log pip3.12 -q install y", ['"$PY" -m pip install x', "pip3.12 -q install y"]),
    ("find . | xargs -n 1 -P 4 curl -O", ["curl -O"]),
    ("orrery-board launch demo AceAlpha --log l -- wget x", ["wget x"]),
    ("lake -R update; lake exe cache get!", ["lake -R update", "lake exe cache get!"]),
    ("cat <<'END-OF' > f\ncurl no\nEND-OF\ncurl yes", ["curl yes"]),
    ("cat <<\\E-1; tr a b <<<x\ncurl no\nE-1\ncurl yes", ["curl yes"]),
    ("curl -K <(echo x) https://test/y; echo ${x%% #*} ${y:-$(wget z)}", ["curl -K <(echo x) https://test/y", "wget z"]),
    ("git commit -m \"$(cat <<'EOF'\nIt's \"so; curl no\"\nEOF\n)\" && curl yes", ["curl yes"]),
    ("echo $((1<<N)) ${x#*;} $'it\\'s; curl no'\ncurl yes", ["curl yes"]),
    ("command -v curl; which curl; xargs -0 grep -l curl; bash run.sh curl; curl.sh", []),
    ("git -C clone diff; git -C r fetch origin; npm --prefix install run x; python3 -m http.server; lake exe cache put", []),
])
def test_audit_finds_a_command_wherever_the_shell_runs_it(command, found):
    assert [head for _, head in cli_module().audit_matches("Bash", {"command": command})] == found


@pytest.mark.parametrize("kind,listed,left", [
    ("git", ["git push https://test main", "git -C r push --tags git@host:repo", "git push ssh://host/repo"],
     ["git push", "git push -u origin main"]),
    ("package", ["uv run --with x y", "uv run --with=x y", "uv -q run --with-requirements x y",
                 "uv run -q --no-project --python 3.12 --with x y"],
     ["uv run x --with y", "uv run --no-project x y --with z", "uv run --with-editable . x", "uv sync"]),
])
def test_audit_lists_a_push_to_an_address_and_what_uv_run_gets(kind, listed, left):
    found = cli_module().audit_matches("Bash", {"command": "; ".join(listed + left)})
    assert list(found) == [(kind, command) for command in listed]


def test_audit_sets_calls_to_this_mac_itself_apart(env, audit_board):
    cli = cli_module()
    near = ["curl -sS --max-time 5 -o out.json http://127.0.0.1:8770/api > log", "curl -d @x -XPOST localhost:80/", "nc -z -G 2 ::1 $PORT",
            "wget http://[::1]:8000/", 'curl "http://LOCALHOST:$PORT?x=http://test"']
    far = ["curl http://localhost@test/", "curl http://localhost:80@test/", "curl http://localhost.test/", "curl http://127.0.0.1.test/",
           "curl -x localhost:3128 test", "curl -e http://localhost/ test", "curl -H 'Origin: http://localhost' test",
           "curl http://localhost/ http://test/", 'curl "$URL"', "curl", "nc test 80", "ssh localhost", "ssh test curl localhost"]
    for commands, apart in ((near, True), (far, False)):
        for command in commands:
            assert [kind == "loopback" for kind, _ in cli.audit_matches("Bash", {"command": command})] == [apart], command
    audit_board.chief.write_text("\n".join([audit_call(20, "Bash", "curl localhost; curl test"), audit_call(21, "Bash", "curl ::1")]))
    chief = json.loads(board(env, "audit", "demo", "--json").stdout)["agents"][0]
    assert chief["counts"] == {"download": 1, "loopback": 2} and len(chief["events"]) == 3
    text = board(env, "audit", "demo").stdout
    assert "1 recorded match · download 1\n  2 to this Mac itself" in text and text.count("this Mac   Bash") == 2
    audit_board.chief.write_text(audit_call(20, "Bash", "curl localhost") + "\n{cut")
    text = board(env, "audit", "demo").stdout  # nothing else was found, but not everything was read
    assert "incomplete" in text and "1 to this Mac itself" in text and "0 recorded" not in text


def test_audit_finds_the_executable_after_assignments_and_skips_heredoc_prose():
    cli = cli_module()
    command = """LOG_LEVEL=quiet TARGET='some path' brew install demo && SETTING="xx; curl no" curl yes
cat <<'EOF'
here's a description
git clone no
EOF
FLAG=1 wget yes
VALUE=/path/to/curl
"""
    assert list(cli.audit_matches("bash", {"command": command})) == [
        ("package", "brew install demo"), ("download", "curl yes"), ("download", "wget yes")]


def test_audit_uses_current_claude_history_only_and_stops_at_now(env, audit_board):
    case = audit_board
    data = json.loads(case.header.read_text())
    del data["closed"]
    case.header.write_text(json.dumps(data))
    chief = case.fake.rows["CoolChief"]
    del chief["transcript_path"]
    chief["history_session_id"] = "current"
    path = Path(env["HOME"]) / ".claude" / "projects" / "demo" / "current.jsonl"
    path.parent.mkdir(parents=True)
    message = json.loads(audit_call(15, "WebSearch"))
    message["message"]["content"].insert(0, {"type": "tool_use", "name": "Bash", "input": {}})
    future = dict(json.loads(audit_call(20, "WebFetch")), timestamp="2099-01-01T00:00:00Z")
    path.write_text(json.dumps(message) + "\n" + json.dumps(future) + "\n")
    case.worker.mkdir()  # a record that exists but cannot be read as a file
    chief_item, worker, _ = json.loads(board(env, "audit", "demo", "--json").stdout)["agents"]
    assert not chief_item["counted"] and chief_item["counts"] == {"web": 1}
    assert chief_item["records"][0]["file"] == path.name and chief_item["records"][0]["bad_lines"] == 1
    assert worker["counts"] is None and "could not be read" in worker["notes"][0]
    chief["history_binding"] = "stale"
    assert not json.loads(board(env, "audit", "demo", "--json").stdout)["agents"][0]["records"]
    data["closings"] = [{"at": audit_stamp(30), "reopened_at": "?"}]
    case.header.write_text(json.dumps(data))
    assert "when board" in board(env, "audit", "demo", check=False).stderr


def test_viewer_shows_the_board_and_who_got_each_post(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    fake = FakeDashboard([live("CoolChief"), live("AceAlpha", act_state="work"), live("BoldBeta"), live("OutsideOwl")])
    env["ORRERY_BOARD_DASHBOARD"] = fake.url
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    for agent in ("AceAlpha", "BoldBeta"):
        board(env, "add", "demo", agent, "--role", "worker", "--no-annotate")
    later = time.time() + 60

    def message(number, sender, recipient, kind, topic="board-demo", read=False):
        return {"id": number, "ts": "2026-12-04T00:00:00+00:00", "ts_unix": later + number, "sender": sender,
                "recipient": recipient, "kind": kind, "topic": topic, "subject": "[demo] post %d" % number,
                "body": "see `fem/x.py`", "read_ts": "2026-12-04T00:01:00+00:00" if read else None}

    fake.messages = [message(1, "CoolChief", "AceAlpha", "to", read=True), message(1, "CoolChief", "BoldBeta", "bcc"),
                     message(2, "AceAlpha", "CoolChief", "to"),  # BoldBeta never got this one
                     message(3, "CoolChief", "AceAlpha", "to", topic=None),  # not a board post
                     message(4, "OutsideOwl", "CoolChief", "to")]
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0", "--with", "OutsideOwl"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stdout.readline().split()[-1].rstrip("/")

        def get(path, host=None):
            request = urllib.request.Request(url + path, headers={"Host": host} if host else {})
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.read().decode("utf-8")

        assert "ORRERY Board" in get("/")
        asked = fake.agent_lists
        boards = json.loads(get("/api/boards"))["boards"]
        assert [item["name"] for item in boards] == ["demo"]
        # The page of boards: its members, coordinator first, and how many work, wait or have stopped.
        assert boards[0]["names"] == ["CoolChief", "AceAlpha", "BoldBeta"] and boards[0]["live"] == {"work": 1, "wait": 2, "stop": 0}
        assert boards[0]["tasks"] == {"done": 0, "total": 0} and boards[0]["owner_calls"] == 0 and boards[0]["updated"]
        members = json.loads(get("/api/board?name=demo"))["members"]
        assert [m["agent"] for m in members] == ["CoolChief", "AceAlpha", "BoldBeta"]
        assert fake.agent_lists == asked + 1  # the page of boards and the board share one look at the dashboard
        assert members[1]["live"]["act_state"] == "work"
        posts = json.loads(get("/api/posts?name=demo"))["posts"]
        assert [post["id"] for post in posts] == [4, 2, 1]
        assert posts[2]["recipients"] == {"AceAlpha": {"kind": "to", "read": True}, "BoldBeta": {"kind": "bcc", "read": False}}
        assert posts[2]["missing"] == [] and posts[1]["missing"] == ["BoldBeta"] and posts[0]["missing"] == []
        assert [post["unconfirmed"] for post in posts] == [[], [], []]
        # A busy pair pushes posts 1 and 2 out of its window: the board kept them, with whom they reached.
        fake.messages += [message(10 + n, "CoolChief", "AceAlpha", "to", topic="elsewhere") for n in range(200)]
        posts = json.loads(get("/api/posts?name=demo"))["posts"]
        assert [post["id"] for post in posts] == [4, 2, 1]
        assert posts[2]["recipients"] == {"AceAlpha": {"kind": "to", "read": True}, "BoldBeta": {"kind": "bcc", "read": False}}
        assert posts[2]["unconfirmed"] == [] and posts[1]["missing"] == ["BoldBeta"]
        assert "posts.json" in (work / ".orrery-board" / "demo" / ".gitignore").read_text()
        # One it had not seen before the push: the other pair still shows it, and its busy pair's delivery cannot be told.
        fake.messages += [message(5, "CoolChief", "AceAlpha", "to"), message(5, "CoolChief", "BoldBeta", "bcc")]
        fifth = next(post for post in json.loads(get("/api/posts?name=demo"))["posts"] if post["id"] == 5)
        assert list(fifth["recipients"]) == ["BoldBeta"] and fifth["missing"] == [] and fifth["unconfirmed"] == ["AceAlpha"]
        fake.messages.append(message(300, "BoldBeta", "CoolChief", "to"))  # newer than the busy pair's window
        posts = json.loads(get("/api/posts?name=demo"))["posts"]
        assert posts[0]["id"] == 300 and posts[0]["missing"] == ["AceAlpha"] and posts[0]["unconfirmed"] == []
        data = json.loads(get("/api/board?name=demo"))
        assert data["plan"]["tasks"] == [] and data["overlaps"] == [] and data["plan"]["version"] == 1
        assert [entry["kind"] for entry in data["plan_history"]] == ["init"]
        assert data["members"][0]["flags"] == [] and data["members"][0]["brief"] is None
        fake.health["blocked_recipients"] = ["BoldBeta"]  # the viewer shows what the mail watcher cannot reach
        # The roster's flags are status's (post 300 left AceAlpha out), each with its words for the page.
        flags = json.loads(get("/api/board?name=demo"))["members"][2]["flags"]
        assert [flag["code"] for flag in flags] == ["mail_blocked", "post_missed"] and all(flag["text"] for flag in flags)
        assert "unanswered" in json.loads(get("/api/posts?name=demo"))
        with pytest.raises(urllib.error.HTTPError) as missing:
            get("/api/board?name=nosuch")
        assert missing.value.code == 404 and "no board named nosuch" in json.loads(missing.value.read())["error"]
        with pytest.raises(urllib.error.HTTPError) as refused:
            get("/api/boards", host="attacker.example")  # another site's page cannot read it through DNS tricks
        assert refused.value.code == 403
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_viewer_gathers_once_for_many_pages_tags_its_data_and_guards_the_page(env, tmp_path):
    """Pages refreshing together share one gathering of the posts; unchanged data comes back as 304 Not Modified,
    a big reply is gzipped, the page carries its security headers, and another site's page cannot pull the data."""
    for key in ("ORRERY_BOARD_POSTS_SECONDS", "ORRERY_BOARD_HEALTH_SECONDS", "ORRERY_BOARD_PROCESS_SECONDS"):
        env.pop(key)  # the defaults: the viewer's caching on
    work, fake = team(env, tmp_path)
    fake.messages = [{"id": n, "ts": "2026-12-04T00:00:00+00:00", "ts_unix": time.time() + n, "sender": "CoolChief",
                      "recipient": "AceAlpha", "kind": "to", "topic": "board-demo", "subject": "[demo] post %d" % n,
                      "body": "x" * 400, "read_ts": None} for n in range(1, 30)]
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stdout.readline().split()[-1].rstrip("/")

        def fetch(path, **headers):
            request = urllib.request.Request(url + path, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    return response.status, dict(response.headers), response.read()
            except urllib.error.HTTPError as error:
                return error.code, dict(error.headers), error.read()

        status, headers, body = fetch("/api/posts?name=demo")
        asked = fake.edge_calls
        assert status == 200 and asked > 0 and len(json.loads(body)["posts"]) == 29
        threads = [threading.Thread(target=fetch, args=("/api/posts?name=demo",)) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert fake.edge_calls == asked  # four more pages within POSTS_SECONDS: no new gathering
        assert fetch("/api/posts?name=demo", **{"If-None-Match": headers["ETag"]})[0] == 304
        status, zipped, body = fetch("/api/posts?name=demo", **{"Accept-Encoding": "gzip"})
        assert zipped.get("Content-Encoding") == "gzip" and len(json.loads(gzip.decompress(body))["posts"]) == 29
        status, page, _ = fetch("/")
        assert "frame-ancestors 'none'" in page["Content-Security-Policy"] and page["X-Frame-Options"] == "DENY"
        assert fetch("/api/boards", **{"Sec-Fetch-Site": "cross-site"})[0] == 403  # another site's page
        assert fetch("/api/boards", **{"Sec-Fetch-Site": "same-origin"})[0] == 200
        assert fetch("/api/board?name=nosuch")[0] == 404
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_viewer_lets_in_only_named_tailnet_users_through_tailscale_serve(env):
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0", "--tailnet-host", "box.example.ts.net.",
                               "--tailnet-user", "owner@example.com"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stdout.readline().split()[-1].rstrip("/")

        def status(headers):
            request = urllib.request.Request(url + "/api/boards", headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                return error.code

        tailnet = "box.example.ts.net:8797"
        assert status({}) == 200  # this machine's browser
        assert status({"Host": tailnet, "Tailscale-User-Login": "owner@example.com"}) == 200
        assert status({"Host": tailnet, "Tailscale-User-Login": "someone@example.com"}) == 403
        assert status({"Host": tailnet}) == 403
        assert status({"X-Forwarded-For": "100.64.0.9"}) == 403  # forwarded without a user, even with a local Host
    finally:
        server.terminate()
        server.wait(timeout=10)
    assert board({"PATH": os.defpath, "HOME": env["HOME"]}, "serve", "--tailnet-host", "box.example.ts.net",
                 check=False).returncode != 0


def test_viewer_passes_on_the_dashboards_portraits_and_marks_and_serves_its_type(env):
    fake = FakeDashboard([])
    env["ORRERY_BOARD_DASHBOARD"] = fake.url
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stdout.readline().split()[-1].rstrip("/")

        def fetch(path):
            try:
                with urllib.request.urlopen(url + path, timeout=10) as response:
                    return response.status, response.headers.get("Content-Type"), response.headers.get("Cache-Control"), response.read()
            except urllib.error.HTTPError as error:
                return error.code, None, None, b""

        status, kind, cache, body = fetch("/portrait?name=DeftGalileo")
        assert (status, kind, body) == (200, "image/png", b"\x89PNG Galileo") and "max-age" in cache
        assert fake.posted("/portrait") == ["DeftGalileo", "Galileo"]  # the whole name first, then its scientist
        fetch("/portrait?name=DeftGalileo")
        assert len(fake.posted("/portrait")) == 2  # kept, not asked again
        assert fetch("/portrait?name=PlainName")[0] == 404  # the dashboard's initials are not a portrait
        assert fetch("/portrait?name=../secret")[0] == 404
        status, kind, _, body = fetch("/logo/anthropic.svg")
        assert (status, kind, body) == (200, "image/svg+xml", b"<svg>mark</svg>")
        assert fetch("/logo/elsewhere.svg")[0] == 404
        status, kind, cache, body = fetch("/fonts/fraunces-latin.woff2")
        assert status == 200 and kind == "font/woff2" and body[:4] == b"wOF2" and "max-age" in cache
        assert fetch("/fonts/../bin/orrery-board")[0] == 404
        page = fetch("/")[3].decode("utf-8")
        assert "文脈" not in page and "/portrait?name=" in page
        # ORRERY's look and Lucide's icons are files of their own, under their own licenses; the page only points at them.
        assert "<symbol" not in page and "--panel:" not in page and not re.search(r"#[0-9a-fA-F]{6}\b", page)
        for path, kind, inside in (("/orrery/theme.css", "text/css; charset=utf-8", b"--panel:"),
                                   ("/orrery/sprite.svg", "image/svg+xml", b'id="board-mark"'),
                                   ("/orrery/board-icon.svg", "image/svg+xml", b"<svg"),
                                   ("/orrery/board-icon-180.png", "image/png", b"\x89PNG"),
                                   ("/orrery/manifest.webmanifest", "application/manifest+json", b'"standalone"'),
                                   ("/lucide/icons.svg", "image/svg+xml", b'id="i-copy"')):
            status, served, cache, body = fetch(path)
            assert (status, served) == (200, kind) and inside in body and "max-age" in cache and path[1:] in page
        # the board as a web app, for a phone's home screen: the icons its manifest names are served, at the sizes it gives
        manifest = json.loads(fetch("/orrery/manifest.webmanifest")[3])
        assert manifest["name"] == "ORRERY Board" and manifest["start_url"] == "../"
        for entry in manifest["icons"] + [{"src": "board-icon-180.png", "sizes": "180x180"}]:
            status, served, _, body = fetch("/orrery/" + entry["src"])
            side = int.from_bytes(body[16:20], "big")
            assert (status, served, body[:4], "%dx%d" % (side, side)) == (200, "image/png", b"\x89PNG", entry["sizes"])
        assert fetch("/orrery/LICENSE")[0] == 404 and fetch("/orrery/../../bin/orrery-board")[0] == 404
    finally:
        server.terminate()
        server.wait(timeout=10)


def post_rows(number, sender, recipients, subject, body, minutes_ago, topic="board-demo"):
    """One message as the dashboard lists it: a row per recipient, from ``{name: kind}``."""
    stamp = time.time() - minutes_ago * 60
    return [{"id": number, "ts": "2026-12-04T00:00:00+00:00", "ts_unix": stamp, "sender": sender, "recipient": name,
             "kind": kind, "topic": topic, "subject": subject, "body": body, "read_ts": None}
            for name, kind in recipients.items()]


def kept_version(folder, number):
    """A kept version of the plan (gzipped since versions are packed)."""
    return json.loads(gzip.decompress((folder / "plan-versions" / ("v%04d.json.gz" % number)).read_bytes()))


def team(env, tmp_path, *rows):
    """Board demo with CoolChief (coordinator), AceAlpha and BoldBeta, on a fake dashboard."""
    work = tmp_path / "work"
    work.mkdir()
    fake = FakeDashboard(list(rows) or [live("CoolChief"), live("AceAlpha"), live("BoldBeta")])
    env["ORRERY_BOARD_DASHBOARD"] = fake.url
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    for agent in ("AceAlpha", "BoldBeta"):
        board(env, "add", "demo", agent, "--role", "worker", "--no-annotate")
    return work, fake


def test_plan_threads_and_tasks(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    board(env, "add", "demo", "AceAlpha", "--role", "slides", "--no-annotate")
    chief = ("--from", "CoolChief")
    board(env, "plan", "demo", "thread", "ui", "--title", "Slides", "--goal", "chapter 1 deck", *chief)
    board(env, "plan", "demo", "task", "t1", "--title", "draft ch01", "--owner", "AceAlpha", "--thread", "ui", *chief)
    board(env, "plan", "demo", "task", "t2", "--title", "check ch01", *chief)
    assert board(env, "plan", "demo", "task", "t3", "--title", "x", "--thread", "nosuch", *chief, check=False).returncode != 0
    assert board(env, "plan", "demo", "task", "t4", *chief, check=False).returncode != 0  # a new task needs a title
    board(env, "plan", "demo", "task", "t1", "--status", "done", "--note", "design in #1271")
    plan = json.loads(board(env, "plan", "demo", "--json").stdout)
    assert plan["goal"] == "ship it" and [thread["id"] for thread in plan["threads"]] == ["ui"] and plan["version"] == 4
    assert {task["id"]: (task.get("owner"), task.get("thread"), task["status"]) for task in plan["tasks"]} == {
        "t1": ("AceAlpha", "ui", "done"), "t2": (None, None, "todo")}
    text = board(env, "plan", "demo").stdout
    assert "plan v4: 1/2 tasks done" in text and "ui Slides [1/1]: chapter 1 deck" in text and "(no thread)" in text
    assert "plan v4: 1/2 tasks done" in board(env, "status", "demo").stdout
    assert board(env, "plan", "demo", "thread", "ui", "--remove", *chief, check=False).returncode != 0  # needs --why
    board(env, "plan", "demo", "thread", "ui", "--remove", "--why", "one thread is enough", *chief)
    plan = json.loads(board(env, "plan", "demo", "--json").stdout)
    assert plan["threads"] == [] and "thread" not in plan["tasks"][0]
    board(env, "plan", "demo", "goal", "ship it today", "--why", "the date moved", *chief)
    assert json.loads(board(env, "status", "demo", "--json").stdout)["goal"] == "ship it today"


def test_posts_reads_earlier_posts_that_are_not_in_the_inbox(env, tmp_path):
    _, fake = team(env, tmp_path)
    body = "\n".join("line %d" % n for n in range(10))
    fake.messages = (post_rows(1271, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] @AceAlpha design", body, 90)
                     + post_rows(1272, "AceAlpha", {"CoolChief": "to", "BoldBeta": "bcc"}, "[demo] @CoolChief [done] draft",
                                 "done: decks/a.html", 30)
                     + post_rows(1273, "CoolChief", {"AceAlpha": "to"}, "elsewhere", "not the board", 10, topic=None))
    text = board(env, "posts", "demo").stdout
    assert text.index("#1272") < text.index("#1271") and "#1273" not in text
    assert "line 5" in text and "line 9" not in text and "4 more lines" in text
    assert "line 9" in board(env, "posts", "demo", "--id", "1271").stdout
    assert "#1271" not in board(env, "posts", "demo", "--from", "AceAlpha").stdout
    assert "#1272" not in board(env, "posts", "demo", "--grep", "DESIGN").stdout
    assert [post["id"] for post in json.loads(board(env, "posts", "demo", "--json", "--oldest-first").stdout)] == [1271, 1272]
    absent = board(env, "posts", "demo", "--id", "9999", check=False)
    assert absent.returncode == 1 and "#9999" in absent.stderr


def test_posts_come_from_the_topic_with_every_recipient(env, tmp_path):
    # ORRERY API 80 and later: the posts come from /api/mail/topic, page by page, each with every recipient. The mail
    # between members outside the board has no topic in common: it is gathered pair by pair, and only when needed.
    _, fake = team(env, tmp_path)
    fake.topic_api, fake.topic_page = True, 2
    # Posted after the members joined (a minute or so from now), so each member was due every post.
    fake.messages = (post_rows(1271, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] @AceAlpha design", "design", -1)
                     + post_rows(1272, "AceAlpha", {"CoolChief": "to"}, "[demo] @CoolChief [done] draft", "done", -2)
                     + post_rows(1273, "BoldBeta", {"CoolChief": "to", "AceAlpha": "cc"}, "[demo] @CoolChief why", "why?", -3)
                     + post_rows(1274, "CoolChief", {"AceAlpha": "to"}, "elsewhere", "not the board", -4, topic=None))
    posts = json.loads(board(env, "posts", "demo", "--json").stdout)
    assert [post["id"] for post in posts] == [1273, 1272, 1271]
    assert posts[2]["recipients"]["BoldBeta"] == {"kind": "bcc", "read": False}
    assert posts[1]["missing"] == ["BoldBeta"] and posts[1]["unconfirmed"] == []  # the forgotten bcc shows at once
    assert fake.topic_calls == 2 and fake.edge_calls == 0  # two pages, and no pair asked
    # A number the board does not hold may be mail between members outside it: only then are the pairs asked.
    assert "not the board" in board(env, "posts", "demo", "--id", "1274").stdout
    assert fake.edge_calls > 0
    # An older dashboard (no /api/mail/topic) still gets the posts pair by pair.
    fake.topic_api = False
    assert [post["id"] for post in json.loads(board(env, "posts", "demo", "--json").stdout)] == [1273, 1272, 1271]


def test_brief_quotes_the_posts_the_record_names_and_the_plan(env, tmp_path):
    _, fake = team(env, tmp_path)
    fake.messages = post_rows(1271, "AceAlpha", {"CoolChief": "to", "BoldBeta": "bcc"}, "[demo] @CoolChief design",
                              "mesh 4/8, 8/16\nHowland check", 60)
    board(env, "set", "demo", "AceAlpha", "--task", "再開したら #1271 の設計どおり作る")
    board(env, "plan", "demo", "task", "t1", "--title", "scf study", "--owner", "AceAlpha", "--from", "CoolChief")
    text = board(env, "brief", "demo", "AceAlpha").stdout
    assert "再開できませんでした" not in text and "orrery-board posts demo" in text
    assert "### #1271" in text and "Howland check" in text and "scf study (AceAlpha) <-" in text
    assert "## 計画の最近の変更" in text and "CoolChief：task t1 added" in text
    assert "（元の会話は再開できませんでした）" in board(env, "brief", "demo", "AceAlpha", "--reason",
                                               "元の会話は再開できませんでした").stdout
    env["ORRERY_BOARD_DASHBOARD"] = "http://127.0.0.1:9"
    assert "#1271：ダッシュボードに届かず" in board(env, "brief", "demo", "AceAlpha").stdout


def test_handover_moves_the_role_files_and_plan_tasks(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    first = tmp_path / "first.md"
    first.write_text("第1章を直してください")
    board(env, "add", "demo", "AceAlpha", "--role", "slides", "--owns", "decks/ch01", "--task", "第1章を直す",
          "--brief-file", str(first), "--no-annotate")
    board(env, "plan", "demo", "task", "t1", "--title", "draft ch01", "--owner", "AceAlpha", "--from", "CoolChief")
    folder = work / ".orrery-board" / "demo"
    assert (folder / "briefs" / "AceAlpha.md").read_text() == "第1章を直してください\n"
    stamp = json.loads((folder / "members.json").read_text())["members"]["AceAlpha"]["updated_at"]
    time.sleep(1.1)
    first.write_text("第1章を直してください（全文）")
    board(env, "set", "demo", "AceAlpha", "--brief-file", str(first))
    assert json.loads((folder / "members.json").read_text())["members"]["AceAlpha"]["updated_at"] == stamp
    assert (folder / "briefs" / "AceAlpha.md").read_text() == "第1章を直してください（全文）\n"
    assert board(env, "handover", "demo", "AceAlpha", "NewNova", "--from", "AceAlpha", check=False).returncode != 0
    result = board(env, "handover", "demo", "AceAlpha", "NewNova", "--no-annotate", "--from", "CoolChief")
    assert "NewNova took over AceAlpha" in result.stdout and "plan tasks t1" in result.stdout
    saved = json.loads((folder / "members.json").read_text())["members"]
    assert saved["AceAlpha"]["desired"] == "left" and saved["AceAlpha"]["handed_to"] == "NewNova"
    assert saved["AceAlpha"]["last_task"] == "第1章を直す"
    assert saved["NewNova"]["role"] == "slides" and saved["NewNova"]["owns"] == ["decks/ch01"]
    assert saved["NewNova"]["desired"] == "active" and "AceAlpha の引き継ぎ" in saved["NewNova"]["task"]
    assert json.loads(board(env, "plan", "demo", "--json").stdout)["tasks"][0]["owner"] == "NewNova"
    kept = (folder / "briefs" / "NewNova.md").read_text()
    assert "ship it" in kept and "decks/ch01" in kept and str(folder / "briefs" / "AceAlpha.md") in kept
    assert members(env, "--from", "CoolChief", "--to", "NewNova")["bcc"] == []
    assert "handover AceAlpha -> NewNova" in board(env, "plan", "demo", "history").stdout
    board(env, "handover", "demo", "CoolChief", "CalmChief", "--no-annotate", "--from", "CoolChief")
    assert json.loads((folder / "board.json").read_text())["coordinator"] == "CalmChief"
    assert board(env, "handover", "demo", "Nobody", "NewNova", "--from", "CalmChief", check=False).returncode != 0


def test_pause_waits_for_a_working_member_to_finish_its_turn(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    fake = FakeDashboard([live("CoolChief"), live("AceAlpha", act_state="work")])
    env["ORRERY_BOARD_DASHBOARD"] = fake.url
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    board(env, "add", "demo", "AceAlpha", "--role", "worker", "--no-annotate")
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    assert "add --wait" in board(env, "pause", "demo", "--from", "CoolChief", check=False).stdout
    threading.Timer(3, lambda: fake.rows["AceAlpha"].update(act_state="wait")).start()
    result = board(env, "pause", "demo", "--from", "CoolChief", "--wait", "20")
    assert "waiting    AceAlpha" in result.stdout and "paused     AceAlpha" in result.stdout
    assert fake.posted("/api/exit") == ["AceAlpha"]


def test_status_flags_stalls_and_overlapping_files(env, tmp_path):
    _, fake = team(env, tmp_path, live("CoolChief"),
                   live("AceAlpha", act_state="work", last_active=time.time() - 3600, ctx_used=73, ctx_window="262K"),
                   live("BoldBeta"), live("CalmGamma", running=False, category="gone", act_state=None))
    board(env, "add", "demo", "CalmGamma", "--role", "worker", "--no-annotate")
    board(env, "set", "demo", "AceAlpha", "--owns", "examples")
    board(env, "set", "demo", "BoldBeta", "--owns", "examples/scf.py", "fem/x.py")
    fake.messages = (post_rows(1300, "CoolChief", {"BoldBeta": "to", "AceAlpha": "bcc", "CalmGamma": "bcc"},
                               "[demo] @BoldBeta please check", "x", 45)
                     + post_rows(1301, "AceAlpha", {"CoolChief": "to"}, "[demo] @CoolChief [done] a", "y", 40))
    text = board(env, "status", "demo").stdout
    assert "! working, but no activity for" in text and "context: 73% of 262K" in text
    assert "! idle; woken by #1300" in text and "! not running, and not marked paused" in text
    assert "! owns overlap: AceAlpha (examples) and BoldBeta (examples/scf.py)" in text
    data = json.loads(board(env, "status", "demo", "--json").stdout)
    flags = {row["agent"]: [flag["code"] for flag in row["flags"]] for row in data["members"]}
    assert flags == {"CoolChief": [], "AceAlpha": ["quiet"], "BoldBeta": ["unanswered"], "CalmGamma": ["not_running"]}


def test_unanswered_skips_notices_and_counts_task_updates(env, tmp_path):
    _, fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "t1", "--title", "check", "--owner", "BoldBeta", "--from", "CoolChief")

    def flags():
        rows = json.loads(board(env, "status", "demo", "--json").stdout)["members"]
        return {row["agent"]: [flag["code"] for flag in row["flags"]] for row in rows}

    fake.messages = post_rows(1400, "CoolChief", {"AceAlpha": "to", "BoldBeta": "to"}, "[demo] @全員 始めます",
                              "各自の作業 ID です。\n\n返事は要りません。", 45)
    assert flags() == {"CoolChief": [], "AceAlpha": [], "BoldBeta": []}  # a notice asks for nothing
    fake.messages += post_rows(1401, "CoolChief", {"AceAlpha": "to", "BoldBeta": "to"}, "[demo] @AceAlpha @BoldBeta start", "go", 40)
    assert flags() == {"CoolChief": [], "AceAlpha": ["unanswered"], "BoldBeta": ["unanswered"]}
    board(env, "plan", "demo", "task", "t1", "--status", "working", "--from", "BoldBeta")  # it started: that answers
    assert flags() == {"CoolChief": [], "AceAlpha": ["unanswered"], "BoldBeta": []}


REPLY_TEAM = ("CloudyDirac", "AceAlpha", "BoldBeta", "CalmGamma", "DreamDelta", "EvenEuler")


@pytest.fixture
def reply_flags(tmp_path, monkeypatch):
    """The same member rows status and a watcher see, with a six-person audience and no live dashboard."""
    cli = cli_module()
    monkeypatch.setattr(cli, "dashboard_instance", lambda: (True, None))
    sent = int(time.time()) - 3600
    start = cli.iso_time(sent - 3600)
    header = dict(name="demo", coordinator="CoolChief", created_at=start)

    def flags(subject, body="", *, to=6, cc=0, size=6, changes=False, leaves=None):
        audience = REPLY_TEAM[:size]
        roster = {name: dict(added_at=start, desired="active") for name in ("CoolChief", *audience)}
        if changes:
            roster["Late"] = dict(added_at=cli.iso_time(sent + 600), desired="active")
            roster["Gone"] = dict(added_at=start, desired="left", left_at=cli.iso_time(sent - 600))
        if leaves:  # after the post
            roster[leaves].update(desired="left", left_at=cli.iso_time(sent + 600))
        recipients = {name: {"kind": "to" if i < to else "cc" if i < to + cc else "bcc"}
                      for i, name in enumerate(audience)}
        post = dict(id=904, sender="CoolChief", ts_unix=sent, subject="[demo] " + subject, body=body, recipients=recipients)
        rows, _, _, read = cli.member_rows("demo", tmp_path, header, {"members": roster}, cli.normal_plan({}),
                                          live={name: live(name) for name in roster}, record=False, health={},
                                          mail=lambda: {"posts": [post], "outside": []})
        assert read
        return {row["agent"] for row in rows if "unanswered" in codes(row)}
    return flags


@pytest.mark.parametrize("subject,body,to,cc,expected", [
    ("@all オーナー決定 D2", "", 6, 0, set()),
    ("@CloudyDirac 次の確認", "", 6, 0, {"CloudyDirac"}),
    ("F→all: 共有", "", 5, 0, set()),
    ("途中経過", "", 6, 0, set()),
    ("予定を共有", "", 2, 4, set()),
    ("B→CloudyDirac: 次の確認", "", 6, 0, {"CloudyDirac"}),
    ("B->cLoUdYdIrAc: 次の確認", "@BoldBeta も確認", 2, 4, {"CloudyDirac", "BoldBeta"}),
    ("@CloudyDiracX", "@CloudyDirac-2 @CloudyDirac_extra", 6, 0, set()),
    ("@cloudydirac", "", 6, 0, {"CloudyDirac"}),
    ("共有", "確認は @CloudyDirac、結果は @EvenEuler", 6, 0, {"CloudyDirac", "EvenEuler"}),
    ("@ALL", "@EvenEuler は写しのみ", 5, 0, set()),
    ("連絡", "@全員 @AceAlpha", 1, 1, {"AceAlpha"}),
    ("共有", "@All", 2, 0, set()),
    ("F->ALL: 連絡", "", 2, 0, set()),
    ("F→全員: 確認", "@BoldBeta", 2, 1, {"BoldBeta"}),
    ("B→AceAlpha: 確認", "", 0, 6, {"AceAlpha"}),
    ("@CloudyDirac,AceAlpha 確認", "@BoldBeta, CalmGamma", 6, 0, {"CloudyDirac", "AceAlpha", "BoldBeta"}),
    ("B→CloudyDirac,AceAlpha: 確認", "", 6, 0, {"CloudyDirac", "AceAlpha"}),
    ("B→@CloudyDirac: 確認", "", 6, 0, {"CloudyDirac"}),
    ("F→@all: 連絡", "", 6, 0, set()),
    ("@全員3時に集合", "", 2, 0, set()),
    ("連絡", "a@CloudyDirac.example へ", 6, 0, set()),
], ids=["all", "named", "arrow-all-with-copy", "plain", "to-and-cc", "arrow-name", "two-names",
        "longer-names", "case", "body", "bcc", "body-all-ja", "body-all", "ascii-arrow", "arrow-all-ja", "only-cc",
        "list", "arrow-list", "arrow-at-name", "arrow-at-all",
        "all-ja-then-a-figure", "mail-address"])
def test_unanswered_broadcast_only_asks_named_direct_recipients(reply_flags, subject, body, to, cc, expected):
    assert reply_flags(subject, body, to=to, cc=cc) == expected


def test_unanswered_broadcast_uses_the_roster_before_the_post(reply_flags):
    assert reply_flags("着手しました", size=3, changes=True) == set()


def test_a_member_that_leaves_later_does_not_change_who_owes_an_answer(reply_flags):
    """Reckoned from the roster of now, a notice to three became a request to the two that stayed, a request to three of
    four was dropped once the fourth left, and one to a single member went to all the others once that one had left."""
    assert reply_flags("着手しました", size=3) == reply_flags("着手しました", size=3, leaves="BoldBeta") == set()
    assert reply_flags("確認をお願いします", to=3, size=4, leaves="CalmGamma") == set(REPLY_TEAM[:3])  # it had a copy
    for subject in ("B→BoldBeta: 確認", "@BoldBeta 確認"):
        assert reply_flags(subject) == {"BoldBeta"} and reply_flags(subject, leaves="BoldBeta") == set()


def test_unanswered_preserves_roles_partial_delivery_and_small_teams(reply_flags):
    assert reply_flags("F→C: 相談") == set(REPLY_TEAM)
    for subject in ("F→C, D: 相談", "D→E GDR: 相談", "A→C 相談", "F→CloudyDirac,C: 相談"):
        assert reply_flags(subject) == set(REPLY_TEAM), subject
    assert reply_flags("F->C: @CloudyDirac", "@all", to=2, cc=4) == set(REPLY_TEAM)
    assert reply_flags("確認", to=2) == set(REPLY_TEAM[:2])
    assert reply_flags("確認", to=5) == set(REPLY_TEAM[:5])  # a copy in bcc does not make it a broadcast
    assert reply_flags("@CloudyDirac", to=1, cc=1) == set(REPLY_TEAM[:2])
    assert reply_flags("転記 F→all: @allied", to=2) == set(REPLY_TEAM[:2])
    for size in (1, 2):
        assert reply_flags("確認", size=size) == set(REPLY_TEAM[:size])


def test_unanswered_still_ignores_reports_and_explicit_notices(reply_flags):
    for tag in ("[done]", "[paused]"):
        assert reply_flags("@CloudyDirac " + tag) == set()
    for text in ("返事は要りません。", "No reply is needed."):
        assert reply_flags("B→CloudyDirac: 確認", text) == set()


def test_flags_members_the_mail_watcher_cannot_reach(env, tmp_path):
    _, fake = team(env, tmp_path)

    def flags():
        rows = json.loads(board(env, "status", "demo", "--json").stdout)["members"]
        return {row["agent"]: [flag["code"] for flag in row["flags"]] for row in rows}

    fake.health.update(status="yellow", blocked_recipients=["BoldBeta"], stalled_recipients=["BoldBeta"])
    assert flags() == {"CoolChief": [], "AceAlpha": [], "BoldBeta": ["mail_blocked"]}
    assert "! a notice is not confirmed delivered" in board(env, "status", "demo").stdout
    fake.health.update(status="green", blocked_recipients=[], stalled_recipients=[])  # the notice got in
    assert flags()["BoldBeta"] == []


def test_members_spares_tight_members_and_prompts_and_gives_the_whole_message(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha", act_state="ask"), live("BoldBeta"), live("TightGemma"))
    board(env, "add", "demo", "TightGemma", "--role", "review", "--no-annotate")
    board(env, "set", "demo", "TightGemma", "--wake", "bcc-only")
    post = members(env, "--from", "CoolChief", "--to", "all")
    assert post["to"] == ["BoldBeta"] and post["bcc"] == ["AceAlpha", "TightGemma"]  # at a prompt, and bcc-only
    named = board(env, "members", "demo", "--from", "CoolChief", "--to", "TightGemma,BoldBeta")
    assert json.loads(named.stdout)["to"] == ["BoldBeta"] and "bcc-only" in named.stderr
    assert members(env, "--from", "CoolChief", "--to", "TightGemma", "--force-wake")["to"] == ["TightGemma"]
    asked = board(env, "members", "demo", "--from", "CoolChief", "--to", "AceAlpha")
    assert json.loads(asked.stdout)["to"] == [] and "prompt" in asked.stderr
    body = tmp_path / "body.md"
    body.write_text("see fem/x.py\n")
    whole = members(env, "--from", "CoolChief", "--to", "BoldBeta", "--subject", "@BoldBeta check", "--body-file", str(body), "--no-reply")
    assert whole["subject"] == "[demo] @BoldBeta check" and whole["body_md"] == "see fem/x.py\n\n返事は要りません。"
    assert set(whole) == {"topic", "to", "bcc", "subject", "body_md"}  # send_message's arguments, as they are to send
    rows = {row["agent"]: [flag["code"] for flag in row["flags"]] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}
    assert rows["AceAlpha"] == ["on_prompt"]
    board(env, "set", "demo", "TightGemma", "--wake", "normal")
    assert "wake" not in json.loads((work / ".orrery-board" / "demo" / "members.json").read_text())["members"]["TightGemma"]


def test_posts_leave_out_members_who_retired(env, tmp_path):
    # ORRERY Mail refuses a message with a retired agent among its recipients: a coordinator that retired its members
    # first and then closed the board had its close refused until it took them out of bcc by hand
    gone = live("BoldBeta", running=False, category="retired", retired=True, act_state=None)
    work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha"), gone)
    everyone = board(env, "members", "demo", "--from", "CoolChief", "--to", "all")
    post = json.loads(everyone.stdout)
    assert post["to"] == ["AceAlpha"] and post["bcc"] == []
    assert "BoldBeta retired, so the post leaves it out" in everyone.stderr and "--desired left" in everyone.stderr
    assert members(env, "--from", "CoolChief", "--to", "AceAlpha,BoldBeta")["to"] == ["AceAlpha"]
    assert members(env, "--from", "CoolChief")["bcc"] == ["AceAlpha"]  # nobody woken: copies, but none to BoldBeta
    closing = json.loads(board(env, "close", "demo", "--why", "done", "--from", "CoolChief", "--dry-run").stdout)
    assert "BoldBeta" not in closing["to"] + closing["bcc"] and closing["bcc"] == ["AceAlpha"]
    board(env, "set", "demo", "BoldBeta", "--desired", "left")
    assert "retired" not in board(env, "members", "demo", "--from", "CoolChief", "--to", "all").stderr  # off the roster


def test_standby_and_folders_left_to_others(env, tmp_path):
    work, _ = team(env, tmp_path)
    board(env, "plan", "demo", "task", "t1", "--title", "check", "--owner", "BoldBeta", "--status", "done", "--from", "CoolChief")
    board(env, "set", "demo", "BoldBeta", "--status", "standby")
    board(env, "plan", "demo", "task", "t1", "--note", "kept", "--from", "CoolChief")  # the plan leaves standby alone
    data = json.loads(board(env, "status", "demo", "--json").stdout)
    beta = next(row for row in data["members"] if row["agent"] == "BoldBeta")
    assert beta["status"] == "standby" and beta["flags"] == []
    board(env, "set", "demo", "AceAlpha", "--owns", "review")
    board(env, "set", "demo", "BoldBeta", "--owns", "review/topology")
    assert data["overlaps"] == [] and json.loads(board(env, "status", "demo", "--json").stdout)["overlaps"]
    board(env, "set", "demo", "AceAlpha", "--except", "review/topology")
    assert json.loads(board(env, "status", "demo", "--json").stdout)["overlaps"] == []


def test_task_order_eta_owner_calls_and_results(env, tmp_path):
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"

    def plan():
        return json.loads((folder / "plan.json").read_text())

    board(env, "plan", "demo", "thread", "fp", "--title", "chaos", "--why", "first plan", "--from", "CoolChief")
    told = board(env, "plan", "demo", "task", "runs", "--title", "runs", "--owner", "AceAlpha", "--thread", "fp",
                 "--why", "first plan", "--from", "CoolChief")
    assert "--to AceAlpha" in told.stderr  # the task's owner, not everyone, for a new thread with its task
    board(env, "plan", "demo", "task", "read", "--title", "read", "--owner", "BoldBeta", "--after", "runs", "--from", "CoolChief")
    assert board(env, "plan", "demo", "task", "read", "--after", "nosuch", "--from", "CoolChief", check=False).returncode != 0
    assert board(env, "plan", "demo", "task", "runs", "--after", "read", "--from", "CoolChief", check=False).returncode != 0
    version = plan()["version"]
    board(env, "plan", "demo", "task", "runs", "--eta", "2020-01-01T06:00", "--artifact", "out/a.csv", "--run", "job 3850", "--from", "AceAlpha")
    board(env, "plan", "demo", "task", "runs", "--artifact", "out/b.csv", "--from", "AceAlpha")
    runs = next(task for task in plan()["tasks"] if task["id"] == "runs")
    assert plan()["version"] == version and runs["artifacts"] == ["out/a.csv", "out/b.csv"] and runs["runs"] == ["job 3850"]
    assert runs["eta"].startswith("2020-01-01T06:00")
    board(env, "plan", "demo", "task", "runs", "--artifact", "", "--from", "AceAlpha")
    assert "artifacts" not in next(task for task in plan()["tasks"] if task["id"] == "runs")
    board(env, "plan", "demo", "task", "read", "--needs", "owner", "--verified-by", "CoolChief", "--evidence", "FIX.md", "--from", "CoolChief")
    text = board(env, "status", "demo").stdout
    assert "waits for runs [todo]" in text and "? needs owner: read read" in text and "verified by CoolChief" in text
    rows = {row["agent"]: [flag["code"] for flag in row["flags"]] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}
    assert rows["AceAlpha"] == ["eta_passed"] and rows["BoldBeta"] == []
    soon = board(env, "plan", "demo", "task", "runs", "--eta", "23:59", "--from", "AceAlpha")
    assert soon.returncode == 0 and datetime.datetime.fromisoformat(next(task for task in plan()["tasks"] if task["id"] == "runs")["eta"]) > datetime.datetime.now().astimezone()


def test_plan_apply_writes_one_version_from_a_file(env, tmp_path):
    work, _ = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    spec = tmp_path / "plan.json"
    spec.write_text(json.dumps({"goal": "measure the floor",
                                "threads": [{"id": "floor", "title": "noise floor"}],
                                "tasks": [{"id": "f1", "title": "design", "owner": "AceAlpha", "thread": "floor"},
                                          {"id": "f2", "title": "fill", "owner": "BoldBeta", "thread": "floor", "after": ["f1"],
                                           "artifacts": ["FLOOR.md"]}]}))
    dry = board(env, "plan", "demo", "apply", str(spec), "--why", "new direction", "--from", "CoolChief", "--dry-run")
    assert "+ task f2" in dry.stdout and "nothing saved" in dry.stdout and json.loads((folder / "plan.json").read_text())["tasks"] == []
    done = board(env, "plan", "demo", "apply", str(spec), "--why", "new direction", "--post", "8440", "--from", "CoolChief")
    plan = json.loads((folder / "plan.json").read_text())
    assert plan["version"] == 2 and plan["goal"] == "measure the floor" and [t["id"] for t in plan["tasks"]] == ["f1", "f2"]
    assert "plan v2: 4 change(s)" in done.stdout and "--to all" in done.stderr  # a new goal concerns everyone
    assert "no change" in board(env, "plan", "demo", "apply", str(spec), "--why", "x", "--from", "AceAlpha").stdout
    spec.write_text(json.dumps({"tasks": [{"id": "f3", "title": "extra"}]}))
    refused = board(env, "plan", "demo", "apply", str(spec), "--why", "x", "--from", "AceAlpha", check=False)
    assert refused.returncode != 0 and "coordinator" in refused.stderr  # members propose plan changes on the board
    spec.write_text(json.dumps({"tasks": [{"id": "f2", "after": ["nosuch"]}]}))
    assert board(env, "plan", "demo", "apply", str(spec), "--why", "x", "--from", "CoolChief", check=False).returncode != 0
    assert json.loads((folder / "plan.json").read_text())["version"] == 2


def test_announce_link_decide_and_mail_outside_the_board(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha"), live("BoldBeta"), live("TightGemma"))
    board(env, "add", "demo", "TightGemma", "--role", "review", "--no-annotate")
    board(env, "set", "demo", "TightGemma", "--wake", "bcc-only")
    folder = work / ".orrery-board" / "demo"
    request = tmp_path / "request.md"
    request.write_text("please run the floor table")
    out = board(env, "plan", "demo", "task", "f1", "--title", "floor", "--owner", "AceAlpha", "--why", "owner said go",
                "--from", "CoolChief", "--announce", "--body-file", str(request))
    message = json.loads(out.stdout)  # one post: the request and the version's diff
    assert message["to"] == ["AceAlpha"] and message["subject"] == "[demo] [plan] v2: owner said go"
    assert message["body_md"].startswith("please run the floor table") and "+ task f1 floor (AceAlpha)" in message["body_md"]
    assert "plan demo link --version 2 --post" in out.stderr  # tied to the version it announced, once sent
    fake.messages = (post_rows(9000, "AceAlpha", {"CoolChief": "to"}, "[demo] @CoolChief half done", "x", 1)
                     + post_rows(9001, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, message["subject"], message["body_md"], 0))
    wrong = board(env, "plan", "demo", "link", "--post", "9000", "--from", "CoolChief", check=False)
    assert wrong.returncode != 0 and "not the announcement of v2" in wrong.stderr  # a number guessed while sending
    board(env, "plan", "demo", "link", "--post", "9001", "--from", "CoolChief")
    assert "v2 announced in #9001" in board(env, "plan", "demo", "history").stdout
    assert "（#9001）" in board(env, "brief", "demo", "AceAlpha").stdout
    decided = board(env, "decide", "demo", "--quote", "始めて良い\n計算は 2 本まで", "--from", "CoolChief")
    note = json.loads(decided.stdout)
    assert note["subject"].startswith("[demo] [decision] owner: 始めて良い") and note["to"] == []
    assert "> 計算は 2 本まで" in note["body_md"]
    assert json.loads((folder / "decisions.jsonl").read_text().splitlines()[0])["id"] == "D1"
    fake.messages = post_rows(9100, "AceAlpha", {"TightGemma": "to", "BoldBeta": "to"}, "progress", "half done", 0, topic=None)
    data = json.loads(board(env, "status", "demo", "--json").stdout)
    assert [item["id"] for item in data["outside"]] == [9100]
    flags = {row["agent"]: [flag["code"] for flag in row["flags"]] for row in data["members"]}
    assert flags["TightGemma"] == ["woken_quiet"]  # bcc-only, yet woken by mail outside the board
    assert "went outside the board" in board(env, "status", "demo").stdout
    assert "[outside the board]" in board(env, "posts", "demo", "--id", "9100").stdout
    adopted = json.loads(board(env, "adopt", "demo", "9100", "--from", "CoolChief").stdout)
    assert adopted["subject"] == "[demo] [adopted #9100] progress" and "half done" in adopted["body_md"]
    assert adopted["to"] == [] and adopted["body_md"].endswith("返事は要りません。")


def test_long_runs_and_restart_at_a_turns_end(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha", parent_agent="CoolChief"), live("BoldBeta"))
    log = tmp_path / "run.log"
    log.write_text("step 1\n")
    old = time.time() - 2 * 3600
    os.utime(log, (old, old))
    board(env, "set", "demo", "AceAlpha", "--running", "floor table", "--log", str(log))
    assert codes(status_rows(env)["AceAlpha"]) == []  # that it runs was said just now
    on_since(work, "AceAlpha", 150)
    text = board(env, "status", "demo").stdout
    assert "running: floor table" in text and "written 120 min ago" in text
    rows = {row["agent"]: [flag["code"] for flag in row["flags"]] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}
    assert rows["AceAlpha"] == ["log_quiet"]
    board(env, "set", "demo", "AceAlpha", "--running", "")
    record = json.loads((work / ".orrery-board" / "demo" / "members.json").read_text())["members"]["AceAlpha"]
    assert not {"running", "log", "running_since"} & set(record)

    assert board(env, "restart", "demo", "AceAlpha", "--from", "BoldBeta", check=False).returncode != 0  # coordinator's call
    done = board(env, "restart", "demo", "AceAlpha", "--from", "CoolChief")
    assert "restarted AceAlpha" in done.stdout and fake.posted("/api/exit") == ["AceAlpha"] and fake.posted("/api/jump") == ["AceAlpha"]
    assert "waits until woken" in done.stdout and "members demo --from CoolChief --to AceAlpha" in done.stdout
    lone = board(env, "restart", "demo", "BoldBeta", "--from", "CoolChief", check=False)
    assert lone.returncode != 0 and "--standalone-ok" in lone.stderr  # started by hand, perhaps with its own settings
    fake.rows["AceAlpha"]["act_state"] = "work"
    busy = board(env, "restart", "demo", "AceAlpha", "--from", "CoolChief", check=False)
    assert busy.returncode != 0 and "--when-idle" in busy.stderr
    assert "since the board started" in board(env, "usage", "demo", "--since", "start").stdout


def test_announce_wakes_a_bcc_only_member_only_with_force_wake(env, tmp_path):
    team(env, tmp_path)
    board(env, "set", "demo", "BoldBeta", "--wake", "bcc-only")
    board(env, "plan", "demo", "task", "b1", "--title", "beta work", "--owner", "BoldBeta", "--from", "CoolChief")
    held = json.loads(board(env, "plan", "demo", "task", "b1", "--title", "beta 2", "--why", "rename", "--from", "CoolChief",
                            "--announce", "--to", "BoldBeta").stdout)
    assert held["to"] == [] and "BoldBeta" in held["bcc"]
    woken = json.loads(board(env, "plan", "demo", "task", "b1", "--title", "beta 3", "--why", "rename again",
                             "--from", "CoolChief", "--announce", "--to", "BoldBeta", "--force-wake").stdout)
    assert woken["to"] == ["BoldBeta"]


def test_owner_posts_quiet_announcements_decisions_again_and_handled_outside_mail(env, tmp_path):
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    mine = members(env, "--from", "CoolChief", "--to", "owner", "--subject", "report")
    assert mine["to"] == [] and mine["subject"] == "[demo] [owner] report" and mine["bcc"] == ["AceAlpha", "BoldBeta"]
    assert set(mine) == {"topic", "to", "bcc", "subject"}
    assert members(env, "--from", "CoolChief", "--to", "owner")["subject_prefix"] == "[demo] [owner]"  # for a subject of its own
    assert members(env, "--from", "CoolChief", "--to", "owner,AceAlpha")["to"] == ["AceAlpha"]

    board(env, "plan", "demo", "task", "b1", "--title", "beta work", "--owner", "BoldBeta", "--from", "CoolChief")
    spec = tmp_path / "v.json"
    spec.write_text(json.dumps({"tasks": [{"id": "a1", "title": "alpha work", "owner": "AceAlpha"}, {"id": "b1", "eta": "2030-01-01T09:00"}]}))
    out = board(env, "plan", "demo", "apply", str(spec), "--why", "add a1", "--from", "CoolChief", "--announce")
    assert json.loads(out.stdout)["to"] == ["AceAlpha"] and "change(s)" in out.stderr  # an ETA alone wakes nobody
    quiet = board(env, "plan", "demo", "task", "a1", "--title", "alpha work 2", "--why", "rename", "--from", "CoolChief",
                  "--announce", "--to", "")
    assert json.loads(quiet.stdout)["to"] == []

    dry = json.loads(board(env, "decide", "demo", "--quote", "go", "--from", "CoolChief", "--dry-run").stdout)
    assert not (folder / "decisions.jsonl").exists() and dry["subject"] == "[demo] [decision] owner: go"
    board(env, "decide", "demo", "--quote", "go", "--from", "CoolChief")
    again = json.loads(board(env, "decide", "demo", "--print", "D1", "--from", "CoolChief").stdout)
    assert again["subject"] == dry["subject"] and len((folder / "decisions.jsonl").read_text().splitlines()) == 1
    assert re.search(r"\d{4}-\d\d-\d\d \d\d:\d\d[+-]\d\d:\d\d", again["body_md"])  # the time with its zone

    fake.messages = (post_rows(9200, "AceAlpha", {"BoldBeta": "to"}, "side note", "b", 0, topic=None)
                     + post_rows(9201, "BoldBeta", {"AceAlpha": "to"}, "reply", "c", 0, topic=None))
    assert {item["id"] for item in json.loads(board(env, "status", "demo", "--json").stdout)["outside"]} == {9200, 9201}
    adopted = board(env, "adopt", "demo", "9200", "--from", "CoolChief")
    assert re.search(r"[+-]\d\d:\d\d", json.loads(adopted.stdout)["body_md"])
    board(env, "outside", "demo", "--ack", "9201", "--from", "CoolChief")
    assert json.loads(board(env, "status", "demo", "--json").stdout)["outside"] == []
    listed = board(env, "outside", "demo").stdout
    assert "[adopted]" in listed and "[seen]" in listed

    log = tmp_path / "run.log"
    log.write_text("x")
    old = time.time() - 40 * 60
    os.utime(log, (old, old))
    board(env, "set", "demo", "AceAlpha", "--running", "chain", "--log", str(log), "--log-every", "90m")
    on_since(work, "AceAlpha", 60)

    def flags():
        rows = json.loads(board(env, "status", "demo", "--json").stdout)["members"]
        return {row["agent"]: [flag["code"] for flag in row["flags"]] for row in rows}

    assert flags()["AceAlpha"] == []  # a log written every 90 min is fine at 40
    board(env, "set", "demo", "AceAlpha", "--log-every", "30")
    assert flags()["AceAlpha"] == ["log_quiet"]


def test_plan_keeps_the_roster_status_in_step(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    board(env, "add", "demo", "AceAlpha", "--role", "slides", "--no-annotate")
    board(env, "set", "demo", "AceAlpha", "--status", "done")
    folder = work / ".orrery-board" / "demo"
    roster = lambda: json.loads((folder / "members.json").read_text())["members"]
    chief = ("--from", "CoolChief")
    result = board(env, "plan", "demo", "task", "t1", "--title", "draft", "--owner", "AceAlpha", "--status", "working", *chief)
    assert roster()["AceAlpha"]["status"] == "working" and "AceAlpha status done -> working" in result.stderr
    board(env, "plan", "demo", "task", "t2", "--title", "check", "--owner", "AceAlpha", "--status", "blocked", *chief)
    assert roster()["AceAlpha"]["status"] == "blocked"
    board(env, "plan", "demo", "task", "t2", "--status", "done")
    assert roster()["AceAlpha"]["status"] == "working"
    board(env, "plan", "demo", "task", "t1", "--status", "done")
    assert roster()["AceAlpha"]["status"] == "done"
    board(env, "plan", "demo", "task", "t1", "--owner", "", *chief)  # its other task is done too
    assert roster()["AceAlpha"]["status"] == "done"
    assert "status_mismatch" not in board(env, "status", "demo", "--json").stdout
    board(env, "set", "demo", "AceAlpha", "--status", "working")  # busy with all its tasks done: work the plan does not show
    assert "! roster says working, but its plan tasks are done" in board(env, "status", "demo").stdout
    flags = lambda: {row["agent"]: row["flags"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}
    assert flags()["AceAlpha"] == [{"code": "unplanned_work", "status": "working"}]
    board(env, "plan", "demo", "task", "t2", "--status", "working")
    board(env, "set", "demo", "AceAlpha", "--status", "done")  # the roster alone drifts: a warning, not a fix
    assert flags()["AceAlpha"] == [{"code": "status_mismatch", "status": "done", "plan": "working"}]


def test_plan_history_versions_and_diff(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    board(env, "add", "demo", "AceAlpha", "--role", "slides", "--no-annotate")
    folder = work / ".orrery-board" / "demo"
    assert "members.json" in (folder / ".gitignore").read_text()
    refused = board(env, "plan", "demo", "task", "t1", "--title", "draft", "--from", "AceAlpha", check=False)
    assert refused.returncode != 0 and "coordinator" in refused.stderr  # members propose changes on the board
    result = board(env, "plan", "demo", "task", "t1", "--title", "draft", "--owner", "AceAlpha", "--from", "CoolChief",
                   "--post", "1300")
    assert "plan v2 saved" in result.stderr and "--to AceAlpha" in result.stderr and "[demo] [plan] v2" in result.stderr
    board(env, "plan", "demo", "task", "t1", "--status", "working", "--from", "AceAlpha")  # a member updates its task
    assert json.loads(board(env, "plan", "demo", "--json").stdout)["version"] == 2
    assert board(env, "plan", "demo", "task", "t1", "--status", "dropped", "--from", "CoolChief", check=False).returncode != 0
    board(env, "plan", "demo", "task", "t1", "--status", "dropped", "--why", "the deck moved to ch02", "--from", "CoolChief")
    board(env, "plan", "demo", "task", "t2", "--title", "draft ch02", "--owner", "AceAlpha", "--from", "owner")
    plan = json.loads(board(env, "plan", "demo", "--json").stdout)
    assert plan["version"] == 4 and plan["revised_by"] == "owner"
    assert next(task for task in plan["tasks"] if task["id"] == "t1")["dropped_why"] == "the deck moved to ch02"
    text = board(env, "plan", "demo").stdout
    assert "plan v4: 0/1 tasks done, 1 dropped" in text and "[dropped] t1 draft (AceAlpha) — the deck moved to ch02" in text
    history = board(env, "plan", "demo", "history").stdout.splitlines()
    assert history[0].startswith("v4") and "task t2 added" in history[0]
    assert any("task t1 dropped" in line and "why: the deck moved to ch02" in line for line in history)
    assert any(line.startswith(" ") and "task t1: status todo -> working" in line for line in history)
    assert history[-1].startswith("v1") and "board started" in history[-1]
    assert "(#1300)" in board(env, "plan", "demo", "history", "--task", "t1", "--revisions").stdout
    assert "t2" not in board(env, "plan", "demo", "show", "--version", "3").stdout
    diff = board(env, "plan", "demo", "diff", "2").stdout
    assert "+ task t2 draft ch02 (AceAlpha)" in diff and "status todo -> dropped" in diff
    assert sorted(p.name for p in (folder / "plan-versions").iterdir()) == ["v%04d.json.gz" % n for n in range(1, 5)]
    # a board from before versions were packed keeps plain copies: they still read
    (folder / "plan-versions" / "v0003.json").write_text(json.dumps(kept_version(folder, 3)))
    (folder / "plan-versions" / "v0003.json.gz").unlink()
    assert "t2" not in board(env, "plan", "demo", "show", "--version", "3").stdout
    assert "+ task t2 draft ch02 (AceAlpha)" in board(env, "plan", "demo", "diff", "3", "4").stdout
    assert json.loads((folder / "members.json").read_text())["members"]["AceAlpha"]["status"] == "todo"  # dropped work aside


def test_one_decision_makes_one_version(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    board(env, "add", "demo", "AceAlpha", "--role", "slides", "--no-annotate")
    folder = work / ".orrery-board" / "demo"

    def version():
        return json.loads((folder / "plan.json").read_text())["version"]

    first = board(env, "plan", "demo", "task", "t1", "--title", "outline", "--owner", "AceAlpha", "--why", "first plan",
                  "--from", "CoolChief")
    assert "plan v2 saved" in first.stderr
    board(env, "plan", "demo", "task", "t1", "--status", "working", "--from", "AceAlpha")  # a status update between
    more = board(env, "plan", "demo", "task", "t2", "--title", "slides", "--why", "first plan", "--from", "CoolChief")
    assert version() == 2 and "same decision" in more.stderr and "--to AceAlpha" in more.stderr
    assert len(kept_version(folder, 2)["tasks"]) == 2  # the version holds it all
    recent = [line for line in board(env, "brief", "demo", "AceAlpha").stdout.splitlines() if line.startswith("- v2 ")]
    assert len(recent) == 1 and "t1" in recent[0] and "t2" in recent[0]  # a brief tells one decision once
    board(env, "plan", "demo", "task", "t3", "--title", "review", "--why", "first plan", "--from", "owner")
    assert version() == 3  # another person decides another version
    board(env, "plan", "demo", "task", "t4", "--title", "print", "--from", "CoolChief")
    board(env, "plan", "demo", "task", "t5", "--title", "ship", "--from", "CoolChief")
    assert version() == 5  # with no reason given, every change is its own version
    board(env, "plan", "demo", "task", "t4", "--status", "dropped", "--why", "no printer", "--post", "9001", "--from", "CoolChief")
    board(env, "plan", "demo", "task", "t5", "--status", "dropped", "--why", "no printer", "--post", "9002", "--from", "CoolChief")
    assert version() == 7  # the same words decided in two posts are two decisions
    labels = [line.split()[0] for line in board(env, "plan", "demo", "history", "--revisions").stdout.splitlines()]
    assert labels == ["v7", "v6", "v5", "v4", "v3", "v2", "v2", "v1"]
    assert sorted(p.name for p in (folder / "plan-versions").iterdir())[-1] == "v0007.json.gz"


def test_plan_history_starts_from_an_older_plan(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    folder = work / ".orrery-board" / "demo"
    (folder / "plan.json").write_text(json.dumps({"goal": "old goal", "threads": [], "tasks": [
        {"id": "t0", "title": "old task", "status": "done"}]}))
    for name in ("plan-history.jsonl", ".gitignore"):
        (folder / name).unlink()
    shutil.rmtree(folder / "plan-versions")
    assert "no plan history yet" in board(env, "plan", "demo", "history").stdout
    board(env, "plan", "demo", "goal", "new goal", "--why", "the scope changed", "--from", "CoolChief")
    assert kept_version(folder, 1)["goal"] == "old goal"
    history = board(env, "plan", "demo", "history").stdout
    assert "history started" in history and "goal: old goal -> new goal" in history and "why: the scope changed" in history
    assert (folder / ".gitignore").exists() and json.loads((folder / "plan.json").read_text())["version"] == 2


def test_plan_files_reach_git_in_a_project_that_lists_what_it_keeps(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    (work / ".gitignore").write_text("*\n!*/\n!.gitignore\n")  # everything out unless listed, like a lab repo
    board(env, "init", "demo", "--dir", str(work), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    brief = tmp_path / "brief.md"
    brief.write_text("do the slides")
    board(env, "add", "demo", "AceAlpha", "--role", "slides", "--brief-file", str(brief), "--no-annotate")
    board(env, "plan", "demo", "task", "t1", "--title", "draft", "--owner", "AceAlpha", "--from", "CoolChief")
    status = subprocess.run(["git", "-C", str(work), "status", "--porcelain", "--untracked-files=all"],
                            capture_output=True, text=True, check=True).stdout
    kept = {line[3:] for line in status.splitlines()}
    folder = ".orrery-board/demo/"
    assert {folder + name for name in ("plan.json", "plan-history.jsonl", "plan-versions/v0002.json.gz", "briefs/AceAlpha.md",
                                       ".gitignore")} <= kept
    assert folder + "members.json" not in kept and folder + "board.json" not in kept  # board.json has the folder's full path


def test_both_watcher_guides_explain_evidence_and_the_quoted_reset():
    for lang, phrases in (("", ("新しい枠", "同じ復帰時刻", "早めの通知の回数", "90 秒", "15 分")),
                          (".en", ("new window", "same quoted reset", "earlier notices", "90 seconds", "15 minutes"))):
        guide = (ROOT / ("docs/boardwatcher%s.md" % lang)).read_text(encoding="utf-8")
        assert all(word in guide for word in (*phrases, "3%", "seven_day", "dsh", "value_status", "events", "--history"))


def test_report_and_watcher_guides_and_the_optional_antigravity_link(tmp_path):
    for suffix in ("", ".en"):
        readme = (ROOT / ("README%s.md" % suffix)).read_text(encoding="utf-8")
        assert all(key in readme for key in ("orrery-board report --guide", "orrery-board report grayscott --build",
                   "docs/report%s.md" % suffix, "skills/orrery-board/report.md", "Reports", "/report-card",
                   "/api/board?name=", "`reports`", "`drafts`", "~/.gemini/config/skills"))
        guide = (ROOT / "docs" / ("boardwatcher%s.md" % suffix)).read_text(encoding="utf-8")
        direct = next(line for line in guide.splitlines() if "担当者へ直接" in line or "To the member directly" in line)
        assert "limit_over" in direct
        active = next(line for line in guide.splitlines() if line.startswith("| active |"))
        assert active.count("--max-runs") == 2
        assert any("dsh" in line and "not_begun" in line and "idle_work" in line for line in guide.splitlines())
    home = tmp_path / "home"
    install = lambda: subprocess.run(["bash", str(ROOT / "install.sh")], env={"HOME": str(home), "PATH": os.defpath},
                                     capture_output=True, check=True, text=True)
    result = install()
    assert "Antigravity" in result.stdout and not (home / ".gemini").exists()
    folder = home / ".gemini" / "config" / "skills"
    folder.mkdir(parents=True)
    install()
    assert (folder / "orrery-board").resolve() == ROOT / "skills" / "orrery-board"


def test_install_in_a_clean_shell_explains_how_to_find_the_link(tmp_path):
    home = tmp_path / "first home"
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    export = 'export PATH="$HOME/.local/bin:$PATH"'
    def install(*args):
        return subprocess.run(["bash", str(ROOT / "install.sh"), *args], env=env,
                              capture_output=True, check=True, text=True).stdout
    assert export in install()
    for doc in ("README.md", "README.en.md"):
        guide = (ROOT / doc).read_text()
        assert guide.index(export) < guide.index('"$HOME/.local/bin/orrery-board" mail-wake on')
    result = subprocess.run(["bash", "-c", export + '\norrery-board --version'], env=env, capture_output=True, text=True)
    assert result.returncode == 0 and "orrery-board" in result.stdout
    env["PATH"] = str(home / ".local/bin") + ":" + env["PATH"]
    assert export not in install()
    env["PATH"] = "/usr/bin:/bin"
    assert export not in install("--uninstall")


def test_install_links_and_never_replaces_foreign_files(tmp_path):
    home = tmp_path / "home"
    env = {"PATH": os.defpath, "HOME": str(home)}
    run = lambda *a: subprocess.run(["bash", str(ROOT / "install.sh"), *a], env=env, capture_output=True, text=True)
    assert run().returncode == 0
    link = home / ".local" / "bin" / "orrery-board"
    assert link.is_symlink() and os.readlink(link) == str(CLI)
    assert (home / ".claude" / "skills" / "orrery-board").is_symlink()
    assert run().returncode == 0  # idempotent

    foreign = home / ".codex" / "skills" / "orrery-board"
    os.unlink(foreign)
    foreign.mkdir()
    (foreign / "SKILL.md").write_text("someone else's skill")
    assert run().returncode == 1
    assert (foreign / "SKILL.md").read_text() == "someone else's skill"

    gone = run("--uninstall")
    assert gone.returncode == 0 and "still there" not in gone.stderr
    assert not link.exists() and (foreign / "SKILL.md").exists()

    # What starts by itself does not go through the links: the last of the uninstall says what still runs.
    agents, copy = home / "Library" / "LaunchAgents", home / "Library" / "Application Support" / "orrery-board" / "autostart"
    agents.mkdir(parents=True)
    (copy / "bin").mkdir(parents=True)
    (copy / "bin" / "orrery-board").write_text("an older one")
    jobs = [agents / ("local.orrery-board.%s.plist" % name) for name in ("viewer", "watcher.demo.tick")]
    for job in jobs + [agents / "com.example.other.plist"]:
        job.write_text("x")
    for option in (("--uninstall", "--dry-run"), ("--uninstall",)):
        told = run(*option)
        assert told.returncode == 0 and all(str(path) in told.stderr for path in jobs + [copy]) and "com.example" not in told.stderr
        assert "serve --no-autostart" in told.stderr and "docs/boardwatcher.md" in told.stderr
        assert all(job.exists() for job in jobs)  # told, not touched
    shutil.rmtree(foreign)
    assert "serve --no-autostart" not in run().stderr and "is not this checkout" in run().stderr
    jobs[0].unlink()  # the viewer is started by hand; a watcher still runs from the copy
    assert "run orrery-board serve --no-autostart after it: the copy stays" in run().stderr


def test_run_end_by_process_or_log_and_the_coordinators_rounds(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"

    def flags():
        rows = json.loads(board(env, "status", "demo", "--json").stdout)["members"]
        return {row["agent"]: row["flags"] for row in rows}

    log = tmp_path / "run.log"
    log.write_text("step 1\nDONE all 39 inputs\n")
    old = time.time() - 11 * 60  # last written a while ago: a run that ended minutes after its log is only noted
    os.utime(log, (old, old))
    sleeper = subprocess.Popen(["sleep", "60"])
    try:
        board(env, "set", "demo", "AceAlpha", "--running", "batch", "--log", str(log), "--pid", str(sleeper.pid))
        assert flags()["AceAlpha"] == []  # its process lives: a DONE line alone is not its end
        sleeper.kill()
        sleeper.wait()
        ended = flags()["AceAlpha"]
        assert [flag["code"] for flag in ended] == ["run_ended"] and ended[0]["tail"] == "DONE all 39 inputs"
        assert 'log ends: "DONE all 39 inputs"' in board(env, "status", "demo").stdout
    finally:
        if sleeper.poll() is None:
            sleeper.kill()
    assert board(env, "set", "demo", "AceAlpha", "--pid", "999999999", check=False).returncode != 0

    board(env, "set", "demo", "BoldBeta", "--running", "chain", "--log", str(log))
    on_since(work, "BoldBeta", 30)
    assert [flag["code"] for flag in flags()["BoldBeta"]] == ["run_maybe_ended"]  # without --pid, from its last line
    board(env, "set", "demo", "BoldBeta", "--log-every", "90m")  # it writes rarely: a stage's DONE is not the end
    assert flags()["BoldBeta"] == []

    first = board(env, "rounds", "demo", "--from", "CoolChief").stdout
    assert "1 to look at" in first and "run has ended" in first
    assert "orrery-board members demo --from CoolChief --to AceAlpha --subject '@AceAlpha your run has ended" in first
    assert "[also last round]" in board(env, "rounds", "demo", "--from", "CoolChief").stdout
    board(env, "set", "demo", "AceAlpha", "--running", "")
    assert "pid" not in json.loads((folder / "members.json").read_text())["members"]["AceAlpha"]
    assert board(env, "rounds", "demo", "--from", "CoolChief").stdout.rstrip().endswith("nothing to look at")

    assert "*/20 * * * *" in board(env, "rounds", "demo", "--every", "20m", "--from", "CoolChief").stdout
    state = json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]
    assert state["every"] == 20 and not state["stopped"] and not state["overdue"] and state["last_by"] == "CoolChief"
    assert "CronDelete" in board(env, "rounds", "demo", "--stop", "--from", "owner").stdout
    assert "stopped" in board(env, "rounds", "demo", "--from", "CoolChief").stdout
    assert "rounds: stopped (by owner)" in board(env, "status", "demo").stdout
    board(env, "rounds", "demo", "--start", "--from", "CoolChief")
    data = json.loads((folder / "rounds.json").read_text())
    data["last"] = "2020-01-01T00:00:00+00:00"
    (folder / "rounds.json").write_text(json.dumps(data))
    assert "! rounds overdue" in board(env, "status", "demo").stdout
    assert "rounds.json" in (folder / ".gitignore").read_text()


def test_split_tasks_named_runs_post_marks_and_quieter_rounds(env, tmp_path):
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    chief = ("--from", "CoolChief")
    plan = lambda: json.loads(board(env, "plan", "demo", "--json").stdout)

    def flags(agent):
        rows = json.loads(board(env, "status", "demo", "--json").stdout)["members"]
        return next(row["flags"] for row in rows if row["agent"] == agent)

    # A member splits its own task: helpers make no new version, and the helper is not flagged as off the plan.
    board(env, "plan", "demo", "task", "t0", "--title", "pillar 1", "--owner", "BoldBeta", "--status", "done", *chief)
    board(env, "plan", "demo", "task", "t1", "--title", "review", "--owner", "AceAlpha", "--status", "working", *chief)
    board(env, "set", "demo", "BoldBeta", "--status", "working")
    assert [flag["code"] for flag in flags("BoldBeta")] == ["unplanned_work"]
    version = plan()["version"]
    board(env, "plan", "demo", "task", "t1", "--helpers", "BoldBeta", "--from", "AceAlpha")
    assert plan()["version"] == version and flags("BoldBeta") == []
    assert "t1 review (AceAlpha + BoldBeta)" in board(env, "plan", "demo").stdout
    assert board(env, "plan", "demo", "task", "t1", "--helpers", "no such!", "--from", "AceAlpha", check=False).returncode != 0
    board(env, "plan", "demo", "task", "t1", "--status", "done", "--from", "AceAlpha")
    roster = json.loads((folder / "members.json").read_text())["members"]
    assert roster["AceAlpha"]["status"] == "done" and roster["BoldBeta"]["status"] == "done"  # the helper follows

    # Updates that make no new version still announce, marked v<N>+; {{now}} is the time the post is made.
    request = tmp_path / "ask.md"
    request.write_text("CoolChief です（{{now}}）。結果を確かめてください")
    out = board(env, "plan", "demo", "task", "t1", "--verified-by", "CoolChief", "--announce", "--body-file", str(request), *chief)
    post = json.loads(out.stdout)
    assert post["subject"].startswith("[demo] [plan] v%d+: " % version) and post["to"] == ["AceAlpha"]
    assert "plan v%d+ (updates, no new version)" % version in post["body_md"] and "verified_by - -> CoolChief" in post["body_md"]
    assert re.search(r"（\d{2}:\d{2} ", post["body_md"]) and "nothing to link" in out.stderr

    # #POST stands for the post about to be sent: link checks the number and puts it in.
    out = board(env, "plan", "demo", "task", "t2", "--title", "figures", "--owner", "AceAlpha", "--note", "design in #POST",
                "--why", "add figures", "--announce", *chief)
    post, v2 = json.loads(out.stdout), plan()["version"]
    fake.messages = (post_rows(9000, "AceAlpha", {"CoolChief": "to"}, "[demo] @CoolChief half done", "x", 2)
                     + post_rows(9001, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, post["subject"], post["body_md"], 1))
    assert "no mail #9002 yet" in board(env, "plan", "demo", "task", "t0", "--note", "see #9002", *chief).stderr
    refused = board(env, "plan", "demo", "link", "--post", "9000", *chief, check=False)
    assert refused.returncode != 0 and "not the announcement of v%d" % v2 in refused.stderr
    assert "#POST in the notes of t2 is now #9001" in board(env, "plan", "demo", "link", "--post", "9001", *chief).stdout
    assert next(task for task in plan()["tasks"] if task["id"] == "t2")["note"] == "design in #9001"
    kept = kept_version(folder, v2)
    assert next(task for task in kept["tasks"] if task["id"] == "t2")["note"] == "design in #9001"
    board(env, "plan", "demo", "link", "--undo", "--post", "9001", *chief)
    assert "no longer tied to #9001" in board(env, "plan", "demo", "history").stdout
    assert board(env, "plan", "demo", "link", "--undo", "--post", "9001", *chief, check=False).returncode != 0
    board(env, "plan", "demo", "link", "--post", "9000", "--force", *chief)

    # members: the time for a body written by hand, and a note when a post wakes someone it never names.
    out = board(env, "members", "demo", "--from", "CoolChief", "--to", "AceAlpha,BoldBeta", "--subject", "@AceAlpha progress")
    assert "never named in the post: BoldBeta" in out.stderr
    assert "now " in board(env, "members", "demo", "--from", "CoolChief").stderr

    # An unanswered post's flag carries its subject, so a round can tell whether it asked anything.
    fake.messages = post_rows(9003, "CoolChief", {"BoldBeta": "to"}, "[demo] @BoldBeta please check t0", "x", 40)
    unanswered = [flag for flag in flags("BoldBeta") if flag["code"] == "unanswered"]
    assert unanswered and unanswered[0]["subject"] == "@BoldBeta please check t0"
    assert ': "@BoldBeta please check t0"' in board(env, "status", "demo").stdout

    # Several runs by name: each one ends on its own, and a round leaves a member in a turn be.
    build_log, swap_log = tmp_path / "build.log", tmp_path / "swap.log"
    build_log.write_text("stage 2 job 3866\n")
    swap_log.write_text("step 4206 of 4207\n")
    build, swap = subprocess.Popen(["sleep", "60"]), subprocess.Popen(["sleep", "60"])
    try:
        board(env, "set", "demo", "AceAlpha", "--run", "build", "--running", "c32 build", "--log", str(build_log),
              "--pid", str(build.pid))
        board(env, "set", "demo", "AceAlpha", "--run", "swap", "--log", str(swap_log), "--pid", str(swap.pid))
        row = next(row for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"] if row["agent"] == "AceAlpha")
        assert [run["name"] for run in row["runs"]] == ["build", "swap"] and row["runs"][1]["running"] == "swap"
        assert "running build: c32 build" in board(env, "status", "demo").stdout
        swap.kill()
        swap.wait()
        assert [flag["code"] for flag in flags("AceAlpha") if flag.get("run") == "swap"] == ["run_just_ended"]
        old = time.time() - 11 * 60  # and no word from it ten minutes on
        os.utime(swap_log, (old, old))
        ended = [flag for flag in flags("AceAlpha") if flag["code"] == "run_ended"]
        assert len(ended) == 1 and ended[0]["run"] == "swap" and ended[0]["tail"] == "step 4206 of 4207"
        assert "[swap] its run has ended (process %d is gone)" % swap.pid in board(env, "status", "demo").stdout
        fake.rows["AceAlpha"]["act_state"] = "work"  # it may be re-pointing its runs right now
        out = board(env, "rounds", "demo", *chief).stdout
        assert "it is in a turn now" in out and "--to AceAlpha" not in out
        fake.rows["AceAlpha"]["act_state"] = "wait"
        fake.messages += post_rows(9004, "AceAlpha", {"CoolChief": "to"}, "[demo] @CoolChief swap stopped, re-pointing", "x", 0)
        out = board(env, "rounds", "demo", *chief).stdout
        assert "it posted #9004 since the run began" in out and "--to AceAlpha" in out and "your run swap ended, and your post #9004 may have told how it went" in out
        board(env, "set", "demo", "AceAlpha", "--run", "swap", "--running", "")
        assert list(json.loads((folder / "members.json").read_text())["members"]["AceAlpha"]["runs"]) == ["build"]
        assert board(env, "set", "demo", "AceAlpha", "--run", "swap", "--running", "", check=False).returncode != 0

        # A late task shows the freshest log line, so a round can tell a run one step from its end.
        board(env, "plan", "demo", "task", "t3", "--title", "chain", "--owner", "AceAlpha", "--status", "working",
              "--eta", "2020-01-01T00:00", *chief)
        late = [flag for flag in flags("AceAlpha") if flag["code"] == "eta_passed"]
        assert late and late[0]["tail"] == "stage 2 job 3866" and late[0]["log_minutes"] == 0
        out = board(env, "rounds", "demo", *chief).stdout
        assert "its log's last line is above" in out and "plan task t3 --eta HH:MM" in out
    finally:
        for process in (build, swap):
            if process.poll() is None:
                process.kill()

    # A handover passes on a helper's place as well.
    board(env, "plan", "demo", "task", "t2", "--helpers", "BoldBeta", "--from", "AceAlpha")
    board(env, "handover", "demo", "BoldBeta", "CalmGamma", "--from", "CoolChief", "--no-annotate")
    assert next(task for task in plan()["tasks"] if task["id"] == "t2")["helpers"] == ["CalmGamma"]


def test_close_turns_the_board_into_a_record_and_reopen_opens_it_again(env, tmp_path):
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    chief = ("--from", "CoolChief")
    board(env, "plan", "demo", "task", "t1", "--title", "draft", "--owner", "AceAlpha", *chief)
    board(env, "rounds", "demo", "--every", "30m", *chief)
    fake.messages = post_rows(9100, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] @AceAlpha please draft t1", "x", 40)
    assert "unanswered" in json.dumps(json.loads(board(env, "status", "demo", "--json").stdout)["members"])
    assert board(env, "close", "demo", "--why", "x", "--from", "AceAlpha", check=False).returncode != 0  # members cannot
    assert board(env, "close", "demo", *chief, check=False).returncode != 0  # nor without a reason
    board(env, "close", "demo", "--why", "x", "--dry-run", *chief)
    assert "closed" not in json.loads((folder / "board.json").read_text())

    out = board(env, "close", "demo", "--why", "デモが仕上がった", *chief)
    post = json.loads(out.stdout)  # the last post: nobody woken, everyone gets a copy
    assert post["subject"] == "[demo] [closed] 掲示板を閉じます：デモが仕上がった" and post["to"] == []
    assert sorted(post["bcc"]) == ["AceAlpha", "BoldBeta"] and post["topic"] == "board-demo"
    assert "相手に直接 send_message" in post["body_md"] and "CoolChief に直接" in post["body_md"]
    assert post["body_md"].endswith("返事は要りません。") and "CronDelete" in out.stderr
    assert json.loads((folder / "board.json").read_text())["closed"]["by"] == "CoolChief"
    assert json.loads((folder / "rounds.json").read_text())["stopped"]

    # Closed, the board is a record: what posts to it, changes it or acts on its team stops, saying how to go on.
    for args in (("members", "demo", "--from", "AceAlpha", "--to", "CoolChief"), ("set", "demo", "AceAlpha", "--status", "done"),
                 ("plan", "demo", "task", "t1", "--status", "done"), ("decide", "demo", "--quote", "x", *chief),
                 ("rounds", "demo", "--start", *chief), ("pause", "demo", *chief)):
        refused = board(env, *args, check=False)
        assert refused.returncode != 0 and "board demo is closed" in refused.stderr and "directly" in refused.stderr
    assert "delete your rounds schedule" in board(env, "rounds", "demo", *chief).stdout  # a schedule left behind is told
    status = board(env, "status", "demo")
    assert "closed: " in status.stdout and "デモが仕上がった" in status.stdout and "!" not in status.stdout
    assert "t1 draft" in board(env, "plan", "demo").stdout
    assert "[closed " in board(env, "list").stdout
    assert json.loads(board(env, "close", "demo", "--print", *chief).stdout)["subject"] == post["subject"]
    assert board(env, "close", "demo", "--why", "again", *chief, check=False).returncode != 0

    # The viewer still shows a closed board: its members, plan and posts, with no warnings.
    fake.messages += post_rows(9101, "AceAlpha", {"CoolChief": "to"}, "draft done", "y", 0, topic=None)  # direct, as told
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0"], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True)
    try:
        url = server.stdout.readline().split()[-1].rstrip("/")
        get = lambda path: json.loads(urllib.request.urlopen(url + path, timeout=10).read().decode("utf-8"))
        assert [(item["name"], item["closed"]["why"]) for item in get("/api/boards")["boards"]] == [("demo", "デモが仕上がった")]
        shown = get("/api/board?name=demo")
        assert [m["agent"] for m in shown["members"]] == ["CoolChief", "AceAlpha", "BoldBeta"]
        assert all(m["flags"] == [] for m in shown["members"]) and shown["plan"]["tasks"][0]["id"] == "t1"
        found = get("/api/posts?name=demo")
        assert [post["id"] for post in found["posts"]] == [9100] and found["unanswered"] == {} and found["outside"] == []
    finally:
        server.terminate()
        server.wait(timeout=10)

    time.sleep(1.1)  # times are kept to the second: the direct mail above falls inside the closed time
    assert board(env, "reopen", "demo", "--from", "AceAlpha", check=False).returncode != 0
    out = board(env, "reopen", "demo", "--why", "次の山に戻る", *chief)
    post = json.loads(out.stdout)  # the rules hold again: one post tells everyone, waking nobody
    assert post["subject"] == "[demo] [reopened] 掲示板をまた使います：次の山に戻る" and post["to"] == []
    assert "orrery-board members demo --from <自分>" in post["body_md"] and "rounds demo --start" in out.stderr
    assert json.loads(board(env, "reopen", "demo", "--print", *chief).stdout)["subject"] == post["subject"]
    saved = json.loads((folder / "board.json").read_text())
    assert "closed" not in saved and saved["closings"][0]["why"] == "デモが仕上がった"
    assert members(env, "--from", "AceAlpha", "--to", "CoolChief")["to"] == ["CoolChief"]
    assert board(env, "reopen", "demo", *chief, check=False).returncode != 0  # it is open
    data = json.loads(board(env, "status", "demo", "--json").stdout)
    assert data["outside"] == []  # mail while it was closed is not mail outside the board
    assert all(flag["code"] != "unanswered" for row in data["members"] for flag in row["flags"])  # nor is a post from before


def test_runs_now_with_their_time_and_use_and_a_history_of_finished_runs(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    chief = ("--from", "CoolChief")
    board(env, "plan", "demo", "task", "t1", "--title", "draft", "--owner", "AceAlpha", *chief)
    history = lambda: [json.loads(line) for line in (folder / "runs.jsonl").read_text().splitlines()] if (folder / "runs.jsonl").exists() else []
    runs = lambda: json.loads(board(env, "runs", "demo", "--json").stdout)
    log = tmp_path / "batch.log"
    log.write_text("step 1\n")
    batch = subprocess.Popen(["sh", "-c", "sleep 60 & sleep 60; wait"])  # a script and what it started
    other = subprocess.Popen(["sleep", "60"])
    try:
        assert board(env, "set", "demo", "AceAlpha", "--running", "batch", "--for", "nosuch", check=False).returncode != 0
        board(env, "set", "demo", "AceAlpha", "--running", "batch", "--log", str(log), "--pid", str(batch.pid), "--for", "t1",
              "--job", "3782")
        time.sleep(0.5)
        row = runs()["now"][0]
        assert (row["agent"], row["what"], row["for"], row["job"], row["alive"]) == ("AceAlpha", "batch", "t1", "3782", True)
        assert row["minutes"] == 0 and row["processes"] >= 2 and "cpu_seconds" in row and "rss_mb" in row
        text = board(env, "runs", "demo").stdout
        assert "AceAlpha batch — 0m so far" in text and "for t1" in text and "job 3782" in text and "history: none yet" in text
        board(env, "set", "demo", "AceAlpha", "--running", "batch, stage 2")  # the same run goes on: no history, same start
        assert history() == [] and runs()["now"][0]["what"] == "batch, stage 2"

        # Its process ends: the round puts it in the history once, with the end from its log; clearing adds nothing.
        time.sleep(1.1)
        log.write_text("step 1\nstep 2\n")  # written while it ran, after its start: that is when it ended
        batch.kill()
        batch.wait()
        assert "run history: " in board(env, "rounds", "demo", *chief).stdout
        board(env, "rounds", "demo", *chief)
        board(env, "set", "demo", "AceAlpha", "--running", "")
        done = history()
        assert len(done) == 1 and done[0]["how"] == "gone" and done[0]["for"] == "t1" and done[0]["job"] == "3782"
        assert done[0]["ended_by"] == "log" and done[0]["tail"] == "step 2" and "minutes" in done[0]

        # Another process for a named run replaces it; a cleared run without a process ends now.
        board(env, "set", "demo", "BoldBeta", "--run", "swap", "--running", "2x2 swap", "--pid", str(other.pid))
        board(env, "set", "demo", "BoldBeta", "--run", "swap", "--pid", str(os.getpid()))
        board(env, "set", "demo", "BoldBeta", "--running", "chain")
        board(env, "set", "demo", "BoldBeta", "--running", "")
        done = history()
        assert [(entry["agent"], entry.get("run"), entry["how"]) for entry in done[1:]] == [
            ("BoldBeta", "swap", "replaced"), ("BoldBeta", None, "cleared")]
        assert done[1]["cpu_seconds"] >= 0 and "cpu_last_seen" not in done[1]  # measured as it ended
        assert done[2]["ended_by"] == "now" and done[2]["minutes"] == 0
        assert [row.get("run") for row in runs()["now"]] == ["swap"]  # the new process goes on under the same name
        text = board(env, "runs", "demo").stdout
        assert "history: 3 of 3, newest first" in text and "its process was gone" in text and "replaced" in text
        assert "!runs.jsonl" in (folder / ".gitignore").read_text()
    finally:
        for process in (batch, other):
            if process.poll() is None:
                process.kill()


def test_plan_file_additions_short_announcements_corrections_notices_and_run_defaults(env, tmp_path):
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    chief = ("--from", "CoolChief")
    plan = lambda: {task["id"]: task for task in json.loads(board(env, "plan", "demo", "--json").stdout)["tasks"]}
    flags = lambda agent: next(row["flags"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]
                               if row["agent"] == agent)
    board(env, "plan", "demo", "task", "t1", "--title", "read", "--owner", "AceAlpha", "--status", "working", "--note", "h_c = 12 nm", *chief)
    board(env, "plan", "demo", "task", "t6", "--title", "runs", "--owner", "AceAlpha", "--status", "working", *chief)
    board(env, "plan", "demo", "task", "t5", "--title", "read the runs", "--owner", "BoldBeta", "--after", "t6", *chief)

    # A plan file adds with "+" keys; a plain list or note replaces, and what that takes away is said, dry run too.
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"tasks": [{"id": "t5", "after": ["t1"]}]}))
    assert "! task t5: after loses t6" in board(env, "plan", "demo", "apply", str(spec), "--why", "x", "--dry-run", *chief).stdout
    spec.write_text(json.dumps({"tasks": [{"id": "t5", "+after": ["t1"], "+evidence": ["e1.md"]}, {"id": "t1", "+note": "MD agrees"}]}))
    assert "loses" not in board(env, "plan", "demo", "apply", str(spec), "--why", "add the read's inputs", *chief).stderr
    tasks = plan()
    assert tasks["t5"]["after"] == ["t6", "t1"] and tasks["t5"]["evidence"] == ["e1.md"]
    assert tasks["t1"]["note"] == "h_c = 12 nm / MD agrees"
    replaced = board(env, "plan", "demo", "task", "t1", "--note", "redo the fit", *chief)
    assert "its note is written over (it said: h_c = 12 nm / MD agrees)" in replaced.stderr
    board(env, "plan", "demo", "task", "t1", "--note-add", "h_c = 12 nm", *chief)
    assert plan()["t1"]["note"] == "redo the fit / h_c = 12 nm"

    # A member whose only task waits for others' unfinished work may be on standby or waiting meanwhile.
    board(env, "set", "demo", "BoldBeta", "--status", "standby")
    assert flags("BoldBeta") == []
    board(env, "set", "demo", "BoldBeta", "--status", "waiting")
    assert flags("BoldBeta") == []

    # A version's post says its own change in full, then other updates since the last version, a line each.
    board(env, "plan", "demo", "task", "t6", "--status", "done", "--evidence", "runs.md", "--artifact", "a/b/c.csv", *chief)
    request = tmp_path / "ask.md"
    request.write_text("t7 please")
    body = json.loads(board(env, "plan", "demo", "task", "t7", "--title", "fit", "--owner", "AceAlpha", "--why", "add the fit",
                            "--announce", "--body-file", str(request), *chief).stdout)["body_md"]
    assert body.index("+ task t7 fit (AceAlpha)") < body.index("updates since v")
    assert "· task t6: artifacts +1, evidence +1, status done" in body and "a/b/c.csv" not in body

    # A kept decision's note can be corrected: the record keeps both, and the numbering goes on.
    board(env, "decide", "demo", "--quote", "go ahead", "--note", "at 07:5x", *chief)
    fix = json.loads(board(env, "decide", "demo", "--amend", "D1", "--note", "the time is in the heading", *chief).stdout)
    assert fix["subject"].startswith("[demo] [decision] D1 訂正:") and "> go ahead" in fix["body_md"] and fix["to"] == []
    lines = (folder / "decisions.jsonl").read_text().splitlines()
    assert len(lines) == 2 and json.loads(lines[0])["note"] == "at 07:5x"
    board(env, "decide", "demo", "--quote", "second", *chief)
    assert json.loads((folder / "decisions.jsonl").read_text().splitlines()[-1])["id"] == "D2"
    assert "the time is in the heading" in board(env, "decide", "demo", "--print", "D1", *chief).stdout
    assert board(env, "decide", "demo", "--amend", "D9", "--note", "x", *chief, check=False).returncode != 0

    # ORRERY's own notices sent in a member's name are not mail between members.
    fake.messages = post_rows(9200, "AceAlpha", {"CoolChief": "to"}, "AceAlpha の Mail 通知が届いたか確かめられません",
                              "Mail の通知を端末へ送りましたが、届いたか確認できません。", 1, topic=None)
    assert json.loads(board(env, "status", "demo", "--json").stdout)["outside"] == []
    assert "[ORRERY notice]" in board(env, "posts", "demo", "--id", "9200").stdout

    # A new run takes the log interval its member's other runs agree on, jobs add up, and one open task is its --for.
    log = tmp_path / "chain.log"
    log.write_text("job 3890\n")
    board(env, "set", "demo", "AceAlpha", "--running", "chain", "--log", str(log), "--log-every", "90m")
    named = board(env, "set", "demo", "AceAlpha", "--run", "initab", "--running", "a and b", "--log", str(log), "--job", "3890-3905")
    assert "took --log-every 90m" in named.stderr
    board(env, "set", "demo", "AceAlpha", "--run", "initab", "--job", "+3906")
    run = json.loads((folder / "members.json").read_text())["members"]["AceAlpha"]["runs"]["initab"]
    assert run["log_every"] == 90 and run["job"] == "3890-3905,3906" and "for" not in run  # two open tasks: no guess
    alone = board(env, "set", "demo", "BoldBeta", "--running", "read", "--log", str(log))
    assert "took --for t5" in alone.stderr and "quiet after 30 min" in alone.stderr


def test_a_version_post_says_only_what_the_version_changed_from_the_values_just_before(env, tmp_path):
    team(env, tmp_path)
    chief = ("--from", "CoolChief")
    board(env, "plan", "demo", "task", "t9", "--title", "gpu check", "--owner", "AceAlpha", "--status", "working",
          "--eta", "2030-01-01T19:15", *chief)
    board(env, "plan", "demo", "task", "t9", "--eta", "2030-01-01T18:20", "--status", "review", "--from", "AceAlpha")  # its owner
    body = json.loads(board(env, "plan", "demo", "task", "t9", "--title", "gpu check, both nets", "--status", "done",
                            "--verified-by", "CoolChief", "--why", "checked", "--announce", *chief).stdout)["body_md"]
    own = next(line for line in body.splitlines() if line.startswith("~ task t9:"))
    assert "status review -> done" in own and "verified_by - -> CoolChief" in own and "eta" not in own
    assert "· task t9: eta 2030-01-01T18:20" in body  # its owner's change, among the other updates


def test_plan_post_subjects_say_what_happened_in_a_few_words(env, tmp_path):
    team(env, tmp_path)
    chief = ("--from", "CoolChief")
    subject = lambda *args: json.loads(board(env, "plan", "demo", "task", *args, "--announce", *chief).stdout)["subject"]
    assert subject("t9", "--title", "gpu check", "--owner", "AceAlpha").endswith(": t9 added")
    long_note = "#8697・audit/work/C_integration_collision/C32/gpu/" + "x" * 80
    assert re.search(r"\[plan\] v\d+\+: t9 verified, evidence$", subject("t9", "--verified-by", "CoolChief", "--evidence", long_note))
    assert subject("t9", "--status", "done", "--subject", "t9 checked, no condition left").endswith("+: t9 checked, no condition left")
    assert subject("t9", "--eta", "2030-01-01T18:20", "--why", "a new ETA").endswith("+: a new ETA")


def test_rounds_ack_takes_off_a_flag_for_a_post_that_asked_nothing(env, tmp_path):
    work, fake = team(env, tmp_path)
    chief = ("--from", "CoolChief")
    codes = lambda agent: [flag["code"] for flag in next(row["flags"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]
                                                       if row["agent"] == agent)]
    fake.messages = post_rows(9500, "CoolChief", {"BoldBeta": "to", "AceAlpha": "to"}, "[demo] @AceAlpha @BoldBeta starting", "x", 40)
    assert "unanswered" in codes("BoldBeta")
    assert "orrery-board rounds demo --ack BoldBeta 9500" in board(env, "rounds", "demo", *chief).stdout
    ack = board(env, "rounds", "demo", "--ack", "BoldBeta", "#9500", *chief).stdout
    assert "#9500 needs nothing more from BoldBeta" in ack and "flag for that post is off" in ack  # asked nothing, or answered
    assert "unanswered" not in codes("BoldBeta") and "unanswered" in codes("AceAlpha")
    fake.messages += post_rows(9501, "CoolChief", {"BoldBeta": "to"}, "[demo] @BoldBeta please check", "y", 35)
    assert "unanswered" in codes("BoldBeta")  # a later post can raise it again
    assert board(env, "rounds", "demo", "--ack", "Nobody", "9500", *chief, check=False).returncode != 0
    assert "acks.json" in (work / ".orrery-board" / "demo" / ".gitignore").read_text()


def test_a_complete_round_reports_post_and_plan_activity_for_the_actual_writer(env, tmp_path, monkeypatch):
    work, fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "BoldBeta", "--from", "CoolChief")
    fake.topic_api = True
    fake.messages = post_rows(9500, "AceAlpha", {"CoolChief": "to"}, "[demo] I am back", "ok", 0)
    cli = cli_module()

    def acted():
        folder, board_data, members, plan = cli.load("demo")
        rows, _, _, read = cli.member_rows("demo", folder, board_data, members, cli.normal_plan(plan), record=False, complete=True)
        assert read
        return {row["agent"]: row["acted_at"] for row in rows}
    assert acted()["AceAlpha"] > 0 and not acted()["BoldBeta"]
    board(env, "plan", "demo", "task", "a", "--status", "working", "--from", "BoldBeta")
    assert acted()["BoldBeta"] > 0


def test_a_member_that_answers_on_the_roster_is_not_taken_for_one_that_missed_the_post(env, tmp_path):
    _, fake = team(env, tmp_path)
    codes = lambda agent: [flag["code"] for flag in next(row["flags"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]
                                                       if row["agent"] == agent)]
    fake.messages = post_rows(9500, "CoolChief", {"BoldBeta": "to", "AceAlpha": "to"}, "[demo] @AceAlpha @BoldBeta build it, then the GPU runs", "x", 40)
    assert "unanswered" in codes("BoldBeta") and "unanswered" in codes("AceAlpha")
    task = ("set", "demo", "BoldBeta", "--task", "build, then the GPU runs (#9500)")
    board(dict(env, AGENT_NAME="CoolChief"), *task)  # the coordinator's change to its record is not its answer
    assert "unanswered" in codes("BoldBeta")
    board(dict(env, AGENT_NAME="BoldBeta"), *task)  # its own change is
    assert "unanswered" not in codes("BoldBeta")
    board(env, "set", "demo", "AceAlpha", "--run", "gpu", "--running", "GPU runs, after the build")  # and so is a run noted for it
    assert "unanswered" not in codes("AceAlpha")


def test_a_quiet_log_that_ends_like_an_end_past_its_interval_may_be_a_finished_run(env, tmp_path):
    work, _fake = team(env, tmp_path)
    codes = lambda: {row["agent"]: [flag["code"] for flag in row["flags"]]
                     for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}
    log = tmp_path / "maps.log"
    log.write_text('step 1\n{"elapsed_s": 459.8}\nALL_DONE\n')
    old = time.time() - 24 * 60
    os.utime(log, (old, old))
    board(env, "set", "demo", "BoldBeta", "--running", "maps", "--log", str(log), "--log-every", "10m")
    assert codes()["BoldBeta"] == []  # it has only just begun: what the log holds may be an earlier run's
    on_since(work, "BoldBeta", 20)
    assert codes()["BoldBeta"] == ["run_maybe_ended"]  # ALL_DONE is an end word, and the log is past its 10 min
    board(env, "set", "demo", "BoldBeta", "--log-every", "30m")
    assert codes()["BoldBeta"] == []  # within its interval, a stage may have ended, not the run
    log.write_text("ALL_DONE exit=0\n")
    os.utime(log, (old, old))
    board(env, "set", "demo", "BoldBeta", "--log-every", "10m")
    assert codes()["BoldBeta"] == ["run_maybe_ended"]  # written before the run went on the roster: not said to be its end
    on_since(work, "BoldBeta", 30)
    assert codes()["BoldBeta"] == ["run_exited"]


def test_skill_prints_the_rules_for_agents_without_skills(env):
    rules = board(env, "skill").stdout
    assert rules.startswith("# プロジェクト掲示板") and "一番大事な決まり" in rules and "name: orrery-board" not in rules
    both = board(env, "skill", "--coordinator").stdout
    assert both.index("# プロジェクト掲示板") < both.index("# 窓口役の決まり") and "orrery-board skill" in both


def test_coordinator_guide_asks_one_owner_question_and_names_broadcast_recipients(env):
    guide = board(env, "skill", "--coordinator").stdout
    decision = guide.split("## 決定とオーナーへの連絡", 1)[1].split("## レポート", 1)[0]
    shelf = re.search(r'fyTitle: "([^"]+)"', (ROOT / "viewer" / "index.html").read_text(encoding="utf-8")).group(1)
    assert "--to owner" in decision and "[owner]" in decision and "その Board のページの「%s」" % shelf in decision
    assert "1 通に問いを 1 つ" in decision
    order = ["件名：", "おすすめと、その理由", "何の話か", "返事の例", "2〜4 個", "期限を作って", "決定（D 番号）"]
    assert [decision.index(t) for t in order] == sorted(decision.index(t) for t in order)
    assert "--new --kind decision" in decision and "頼まれていなければ、投稿" in decision
    flags = guide.split("## 状況と注意の印", 1)[1]
    assert all(text in flags for text in ("--no-reply", "全員あて", "@名前", "B→名前:", "F→C:", "お知らせ"))
    assert "1 通に問いを 1 つ" not in board(env, "skill").stdout


def test_a_post_sent_to_oneself_is_named_in_the_mail_blocked_flag(env, tmp_path):
    _work, fake = team(env, tmp_path)
    assert "to is empty on purpose" in board(env, "members", "demo", "--from", "CoolChief", "--to", "owner", "--subject", "started").stderr
    fake.health["blocked_recipients"] = ["CoolChief"]  # its own post, sent to itself, holds its notices
    fake.messages = post_rows(9900, "CoolChief", {"CoolChief": "to", "AceAlpha": "bcc"}, "[demo] [owner] started", "x", 5)
    flags = next(row["flags"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"] if row["agent"] == "CoolChief")
    assert flags == [{"code": "mail_blocked", "self_post": 9900}]
    assert "its own post #9900 went to itself" in board(env, "status", "demo").stdout
    assert "you sent #9900 to yourself: mark it read" in board(env, "rounds", "demo", "--from", "CoolChief").stdout
    assert "CoolChief sent #9900 to itself" in board(env, "rounds", "demo", "--from", "AceAlpha").stdout


def test_a_tool_that_refuses_an_empty_to_gets_its_poster_there_and_a_reminder_to_read_it(env, tmp_path):
    _work, _fake = team(env, tmp_path, live("CoolChief", program="antigravity"), live("AceAlpha"), live("BoldBeta"))
    result = board(env, "members", "demo", "--from", "CoolChief", "--to", "owner", "--subject", "started")
    post = json.loads(result.stdout)
    assert post["to"] == ["CoolChief"] and post["bcc"] == ["AceAlpha", "BoldBeta"]
    assert set(post) == {"topic", "to", "bcc", "subject"}  # that tool refuses arguments it does not know
    assert "to is you alone" in result.stderr and "acknowledge_message" in result.stderr and "never named" not in result.stderr
    assert "once that notice has come" in result.stderr and "Not right after sending" in result.stderr
    result = board(env, "members", "demo", "--from", "AceAlpha", "--to", "owner", "--subject", "x")
    assert json.loads(result.stdout)["to"] == [] and "--self-to" in result.stderr
    assert json.loads(board(env, "members", "demo", "--from", "AceAlpha", "--self-to").stdout)["to"] == ["AceAlpha"]
    result = board(env, "members", "demo", "--from", "AceAlpha", "--to", "AceAlpha,BoldBeta")
    assert json.loads(result.stdout)["to"] == ["BoldBeta"] and "you are left out of to" in result.stderr
    closing = json.loads(board(env, "close", "demo", "--why", "done", "--from", "CoolChief", "--dry-run").stdout)
    assert closing["to"] == ["CoolChief"] and set(closing) == {"topic", "to", "bcc", "subject", "body_md"}


def test_done_posts_remind_of_the_plan_and_rounds_notice_a_plan_left_behind(env, tmp_path):
    work, fake = team(env, tmp_path)
    chief, folder = ("--from", "CoolChief"), work / ".orrery-board" / "demo"
    board(env, "plan", "demo", "task", "t1", "--title", "draft", "--owner", "AceAlpha", *chief)
    board(env, "plan", "demo", "task", "t2", "--title", "polish", "--owner", "AceAlpha", "--after", "t1", *chief)
    done = ("members", "demo", "--from", "AceAlpha", "--to", "CoolChief", "--subject", "@CoolChief [done] draft")
    note = board(env, *done).stderr
    assert "mark the finished task done: orrery-board plan demo task <ID> --status done --from AceAlpha (still open: t1 todo)" in note
    assert "off the roster" not in note
    board(env, "set", "demo", "AceAlpha", "--running", "batch")
    assert "orrery-board set demo AceAlpha --running ''" in board(env, *done).stderr
    board(env, "set", "demo", "AceAlpha", "--running", "")

    long_ago = (datetime.datetime.now().astimezone() - datetime.timedelta(hours=2)).isoformat(timespec="seconds")
    history = folder / "plan-history.jsonl"
    history.write_text("".join(json.dumps(dict(json.loads(line), at=long_ago)) + "\n" for line in history.read_text().splitlines()))
    fake.messages = post_rows(9600, "AceAlpha", {"CoolChief": "to", "BoldBeta": "bcc"}, "[demo] @CoolChief [done] draft", "x", 10)
    codes = lambda: {row["agent"]: row["flags"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}
    assert codes()["AceAlpha"] == [{"code": "done_unmarked", "id": 9600, "tasks": "t1 (todo)"}]
    rounds = board(env, "rounds", "demo", *chief).stdout
    assert "#9600 says [done], but the plan still shows t1 (todo) open" in rounds and "--to AceAlpha" in rounds
    board(env, "plan", "demo", "task", "t1", "--status", "done", "--from", "AceAlpha")
    assert codes()["AceAlpha"] == []


def test_a_run_just_over_and_a_log_not_made_yet_only_tell(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    flags = lambda: {row["agent"]: [flag["code"] for flag in row["flags"]]
                     for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}
    sleeper = subprocess.Popen(["sleep", "60"])
    try:  # a log given from the work folder, relative, is kept whole: rounds and the viewer run elsewhere
        subprocess.run([PYTHON, str(CLI), "set", "demo", "AceAlpha", "--running", "batch", "--log", "out/run.log",
                        "--pid", str(sleeper.pid)], env=env, cwd=work, check=True, capture_output=True, timeout=30)
        log = work / "out" / "run.log"
        assert json.loads((folder / "members.json").read_text())["members"]["AceAlpha"]["log"] == str(log)
        assert flags()["AceAlpha"] == ["log_pending"]  # its process lives: the log is not made (or flushed) yet
        assert "    · its run log" in board(env, "status", "demo").stdout
        assert board(env, "rounds", "demo", "--from", "CoolChief").stdout.rstrip().endswith("nothing to look at")
        log.parent.mkdir()
        log.write_text("step 1\nall done\n")
        sleeper.kill()
        sleeper.wait()
        assert flags()["AceAlpha"] == ["run_just_ended"]  # its member is likely checking the result
        assert board(env, "rounds", "demo", "--from", "CoolChief").stdout.rstrip().endswith("nothing to look at")
        old = time.time() - (11 * 60)
        os.utime(log, (old, old))
        assert flags()["AceAlpha"] == ["run_ended"]
    finally:
        if sleeper.poll() is None:
            sleeper.kill()
    saved = json.loads((folder / "members.json").read_text())
    saved["members"]["BoldBeta"].update(running="chain", log="out/run.log")  # kept as given before logs were made whole
    (folder / "members.json").write_text(json.dumps(saved))
    row = next(row for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"] if row["agent"] == "BoldBeta")
    assert row["log_minutes"] == 11 and row["log"] == str(work / "out" / "run.log")


def test_spawn_tasks_are_not_mail_outside_the_board_and_unsent_post_numbers_are_named(env, tmp_path):
    _work, fake = team(env, tmp_path)
    fake.messages = (post_rows(9700, "CoolChief", {"AceAlpha": "to"}, "タスク依頼: ## Role: worker",
                               "> [via dashboard +NEW AGENT]\n\n## 依頼内容\n\nbuild it", 0, topic=None)
                     + post_rows(9701, "AceAlpha", {"BoldBeta": "to"}, "lunch?", "x", 0, topic=None))
    outside = json.loads(board(env, "status", "demo", "--json").stdout)["outside"]
    assert [item["id"] for item in outside] == [9701]
    assert "[task sent at its start]" in board(env, "posts", "demo", "--id", "9700").stdout
    body = tmp_path / "body.md"
    body.write_text("as #9701 says, and #9750 will")
    note = board(env, "members", "demo", "--from", "BoldBeta", "--to", "CoolChief", "--body-file", str(body)).stderr
    assert "the body names #9750, but the newest mail is #9701" in note


def test_a_turn_the_dashboard_could_not_read_shows_from_its_activity(env, tmp_path):
    _work, _fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha", act_state=None, last_active=int(time.time()) - 5),
                        live("BoldBeta", act_state=None, last_active=int(time.time()) - 600, live="⠐ BoldBeta Inbox Task"))
    rows = {row["agent"]: row for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}
    assert rows["AceAlpha"]["live"] == "agent/work" and rows["AceAlpha"]["turn"]
    assert rows["BoldBeta"]["live"] == "agent/work" and rows["BoldBeta"]["turn"]
    assert rows["CoolChief"]["live"] == "agent/wait" and not rows["CoolChief"]["turn"]


def test_a_coordinators_round_after_a_post_counts_as_having_looked(env, tmp_path):
    work, fake = team(env, tmp_path)
    history = work / ".orrery-board" / "demo" / "plan-history.jsonl"  # the board began well before the post
    long_ago = (datetime.datetime.now().astimezone() - datetime.timedelta(hours=2)).isoformat(timespec="seconds")
    history.write_text("".join(json.dumps(dict(json.loads(line), at=long_ago)) + "\n" for line in history.read_text().splitlines()))
    fake.messages = post_rows(9800, "AceAlpha", {"CoolChief": "to", "BoldBeta": "bcc"}, "[demo] @CoolChief 3 tables fixed", "x", 40)
    codes = lambda agent: [flag["code"] for flag in next(row["flags"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]
                                                       if row["agent"] == agent)]
    assert "unanswered" in codes("CoolChief")  # woken by a report and idle since
    assert "read #9800" in board(env, "rounds", "demo", "--from", "CoolChief").stdout  # that round shows it once
    assert "unanswered" not in codes("CoolChief")  # and, having looked over the board, it is not asked again
    fake.messages += post_rows(9801, "CoolChief", {"BoldBeta": "to"}, "[demo] @BoldBeta please check", "y", 40)
    board(env, "rounds", "demo", "--from", "CoolChief")
    assert "unanswered" in codes("BoldBeta")  # a member's flag is not the coordinator's round's to take off


def test_a_round_that_could_not_read_the_posts_leaves_them_for_a_later_one(env, tmp_path):
    work, fake = team(env, tmp_path)
    history = work / ".orrery-board" / "demo" / "plan-history.jsonl"  # the board began well before the post
    long_ago = (datetime.datetime.now().astimezone() - datetime.timedelta(hours=2)).isoformat(timespec="seconds")
    history.write_text("".join(json.dumps(dict(json.loads(line), at=long_ago)) + "\n" for line in history.read_text().splitlines()))
    fake.messages = post_rows(9800, "AceAlpha", {"CoolChief": "to", "BoldBeta": "bcc"}, "[demo] @CoolChief which grid?", "x", 40)
    codes = lambda agent: [flag["code"] for flag in next(row["flags"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]
                                                       if row["agent"] == agent)]
    fake.edge_down = True  # the dashboard lists its agents but cannot give the posts
    text = board(env, "rounds", "demo", "--from", "CoolChief").stdout
    assert "the posts could not be read" in text and "unconfirmed" in text and "nothing to look at in what could be read" in text
    assert json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--json").stdout)["posts_read"] is False
    assert "the posts could not be read" in board(env, "status", "demo").stdout
    fake.edge_down = False
    assert "unanswered" in codes("CoolChief")  # the rounds that could not read the post did not look at it
    assert "read #9800" in board(env, "rounds", "demo", "--from", "CoolChief").stdout
    assert "unanswered" not in codes("CoolChief")  # this one did


def test_rounds_set_but_never_run_are_overdue_after_two_intervals(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    state = lambda: json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]
    board(env, "rounds", "demo", "--every", "30m", "--from", "CoolChief")
    assert not state()["overdue"] and "rounds: every 30 min, none yet" in board(env, "status", "demo").stdout
    rounds = json.loads((folder / "rounds.json").read_text())
    rounds["set_at"] = (datetime.datetime.now().astimezone() - datetime.timedelta(minutes=61)).isoformat(timespec="seconds")
    (folder / "rounds.json").write_text(json.dumps(rounds))
    assert state()["overdue"] and state()["never"]
    assert "! rounds never ran" in board(env, "status", "demo").stdout
    board(env, "rounds", "demo", "--from", "CoolChief")
    assert not state()["overdue"] and not state()["never"]


def test_rounds_stop_once_the_plan_is_finished_and_settled_rounds_are_never_overdue(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    chief = ("--from", "CoolChief")
    state = lambda: json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]
    board(env, "plan", "demo", "task", "t1", "--title", "solve", "--owner", "AceAlpha", *chief)
    board(env, "rounds", "demo", "--every", "30m", *chief)
    refused = board(env, "rounds", "demo", "--stop", *chief, check=False)
    assert refused.returncode != 0 and "not stopping the rounds" in refused.stderr and "t1" in refused.stderr
    assert not state()["stopped"]

    # The schedule ended an hour and a half ago: overdue while a task is open.
    rounds = json.loads((folder / "rounds.json").read_text())
    old = (datetime.datetime.now().astimezone() - datetime.timedelta(minutes=90)).isoformat(timespec="seconds")
    rounds.update(last=old, set_at=old)
    (folder / "rounds.json").write_text(json.dumps(rounds))
    assert state()["overdue"] and "! rounds overdue" in board(env, "status", "demo").stdout

    # Every task done and nothing left for the rounds: not overdue, and the owner can look it over.
    board(env, "plan", "demo", "task", "t1", "--status", "done", *chief)
    assert not state()["overdue"] and state()["settled"]
    out = board(env, "status", "demo").stdout
    assert "! rounds" not in out and "the plan is finished and nothing is left for them" in out
    assert "finished: every task is done, nothing is left for the rounds and nobody is working" in out
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stdout.readline().split()[-1].rstrip("/")
        with urllib.request.urlopen(url + "/api/boards", timeout=10) as response:
            listed = {row["name"]: row for row in json.loads(response.read())["boards"]}
        assert listed["demo"]["finished"] is True and listed["demo"]["tasks"] == {"done": 1, "total": 1}
        # The board's page says it too, on a refresh as well (its part "now"), and takes it back with the page of boards.
        page = lambda: json.loads(urllib.request.urlopen(url + "/api/board?name=demo&part=now", timeout=10).read())["finished"]
        boards = lambda: {row["name"]: row for row in json.loads(urllib.request.urlopen(url + "/api/boards", timeout=10).read())["boards"]}
        assert page() is True
        board(env, "set", "demo", "BoldBeta", "--status", "working")
        assert page() is False and not boards()["demo"].get("finished")  # (the page of boards leaves it out then)
        board(env, "set", "demo", "BoldBeta", "--status", "standby")
        assert page() is True and boards()["demo"]["finished"] is True
    finally:
        server.terminate()
        server.wait(timeout=10)
    assert "stopped" in board(env, "rounds", "demo", "--stop", *chief).stdout

    # A task added after the stop: start again; --force stops them with work open.
    board(env, "rounds", "demo", "--start", *chief)
    board(env, "plan", "demo", "task", "t2", "--title", "more", "--owner", "BoldBeta", *chief)
    assert board(env, "rounds", "demo", "--stop", *chief, check=False).returncode != 0
    assert "stopped" in board(env, "rounds", "demo", "--stop", "--force", *chief).stdout and state()["stopped"]


def test_handover_takes_the_runs_along_and_their_end_is_kept_once(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    chief = ("--from", "CoolChief")
    history = lambda: [json.loads(line) for line in (folder / "runs.jsonl").read_text().splitlines()] if (folder / "runs.jsonl").exists() else []
    runs = lambda: json.loads(board(env, "runs", "demo", "--json").stdout)["now"]
    board(env, "plan", "demo", "task", "t1", "--title", "solve", "--owner", "AceAlpha", *chief)
    log = tmp_path / "solve.log"
    log.write_text("step 1\n")
    solve = subprocess.Popen(["sleep", "60"])
    try:
        board(env, "set", "demo", "AceAlpha", "--running", "solve", "--log", str(log), "--pid", str(solve.pid), "--for", "t1",
              "--job", "3890")
        board(env, "set", "demo", "AceAlpha", "--run", "plots", "--running", "plots", "--log", str(tmp_path / "plots.log"))
        board(env, "set", "demo", "BoldBeta", "--running", "its own")
        before = {row.get("run", ""): row for row in runs() if row["agent"] == "AceAlpha"}
        assert set(before) == {"", "plots"}
        brief = board(env, "brief", "demo", "AceAlpha").stdout
        assert "前の担当が流している計算" in brief and "pid %d" % solve.pid in brief and "job 3890" in brief and "[plots] plots" in brief
        assert "runs (unnamed), plots" in board(env, "handover", "demo", "AceAlpha", "NewNova", "--no-annotate", *chief).stdout
        after = [row for row in runs() if row["agent"] != "BoldBeta"]
        assert len(after) == 2 and {row["agent"] for row in after} == {"NewNova"}  # the same runs, once each
        moved = next(row for row in after if not row.get("run"))
        assert [moved.get(key) for key in ("pid", "began", "log", "for", "job", "alive")] == [
            before[""].get(key) for key in ("pid", "began", "log", "for", "job", "alive")]
        saved = json.loads((folder / "members.json").read_text())["members"]
        assert "running" not in saved["AceAlpha"] and "runs" not in saved["AceAlpha"]

        # Its process ends: the history keeps it once, under the member it went to.
        solve.kill()
        solve.wait()
        assert "run history: " in board(env, "rounds", "demo", *chief).stdout
        board(env, "rounds", "demo", *chief)
        done = history()
        assert len(done) == 1 and (done[0]["agent"], done[0]["how"], done[0]["for"], done[0]["job"]) == ("NewNova", "gone", "t1", "3890")

        # Handed to a member with an unnamed run of its own, the unnamed run goes by the old member's name.
        board(env, "handover", "demo", "NewNova", "BoldBeta", "--no-annotate", *chief)
        saved = json.loads((folder / "members.json").read_text())["members"]
        assert saved["BoldBeta"]["running"] == "its own" and set(saved["BoldBeta"]["runs"]) == {"NewNova", "plots"}
        board(env, "rounds", "demo", *chief)
        assert len(history()) == 1  # its end was in the history already
    finally:
        if solve.poll() is None:
            solve.kill()


def test_rounds_ask_a_member_whose_conversation_was_summarized_to_re_read_the_rules(env, tmp_path):
    records = {name: tmp_path / ("%s.jsonl" % name) for name in ("CoolChief", "AceAlpha", "BoldBeta")}
    for path in records.values():
        path.write_text("")
    _work, fake = team(env, tmp_path, live("CoolChief", harness_kind="claude", transcript_path=str(records["CoolChief"])),
                       live("AceAlpha", harness_kind="claude", transcript_path=str(records["AceAlpha"])),
                       live("BoldBeta", harness_kind="dsh", transcript_path=str(records["BoldBeta"])))

    def claude_summary(name, at):  # Claude Code notes a summary as a compact_boundary line
        stamp = datetime.datetime.fromtimestamp(at, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
        with open(str(records[name]), "a") as handle:
            handle.write(json.dumps({"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted",
                                     "timestamp": stamp, "compactMetadata": {"trigger": "auto", "preTokens": 200000}}) + "\n")

    def dsh_summary(name, at):  # dsh notes start, summary and end (its records are zstd files; a plain one reads the same)
        with open(str(records[name]), "a") as handle:
            for kind in ("compaction/start", "compaction/summary", "compaction/end"):
                handle.write(json.dumps({"type": kind, "seq": 1, "time": int(at * 1000), "data": {"compactionId": "c1"}}) + "\n")

    flagged = lambda: {row["agent"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]
                       if any(flag["code"] == "compacted" for flag in row["flags"])}
    claude_summary("AceAlpha", time.time() - 86400)  # before the board began: not news
    assert flagged() == set()
    claude_summary("AceAlpha", time.time())
    dsh_summary("BoldBeta", time.time())
    assert flagged() == {"AceAlpha", "BoldBeta"}
    assert "! its conversation was summarized (compacted) at" in board(env, "status", "demo").stdout
    text = board(env, "rounds", "demo", "--from", "CoolChief").stdout
    assert "AceAlpha: its conversation was summarized (compacted) at" in text and "BoldBeta: its conversation" in text
    assert "orrery-board members demo --from CoolChief --to BoldBeta --subject" in text and "re-read `orrery-board skill`" in text
    assert flagged() == set()  # the round asked them: not asked again
    assert "nothing to look at" in board(env, "rounds", "demo", "--from", "CoolChief").stdout
    claude_summary("CoolChief", time.time())  # the coordinator's own summary: it re-reads its rules itself
    text = board(env, "rounds", "demo", "--from", "CoolChief").stdout
    assert "your own conversation was summarized: re-read `orrery-board skill --coordinator`" in text and "--to CoolChief" not in text
    assert flagged() == set()
    fake.rows["BoldBeta"]["act_state"] = "work"  # mid-turn: a post would only wait, so the round leaves it for the next
    dsh_summary("BoldBeta", time.time())
    assert "it is in a turn now" in board(env, "rounds", "demo", "--from", "CoolChief").stdout
    assert flagged() == {"BoldBeta"}
    fake.rows["BoldBeta"]["act_state"] = "wait"
    assert "--to BoldBeta" in board(env, "rounds", "demo", "--from", "CoolChief").stdout
    assert flagged() == set()
    claude_summary("AceAlpha", time.time())
    claude_summary("AceAlpha", time.time() + 1)
    assert "summarized (compacted) 2 times, the last at" in board(env, "status", "demo").stdout


def test_a_summary_asks_nothing_of_a_member_that_has_used_the_board_since(env, tmp_path):
    """In the third trial of the watcher (12-22) every member did so of itself after a summary, mostly within minutes: it has
    not forgotten the board, and being told to read its rules again only costs it a turn."""
    record = tmp_path / "AceAlpha.jsonl"
    record.write_text("")
    work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha", harness_kind="claude", transcript_path=str(record)), live("BoldBeta"))
    board(env, "plan", "demo", "task", "t1", "--title", "maps", "--owner", "AceAlpha", "--from", "CoolChief")
    folder = work / ".orrery-board" / "demo"
    began = json.loads((folder / "board.json").read_text())
    began["created_at"] = datetime.datetime.fromtimestamp(time.time() - 7200).astimezone().isoformat(timespec="seconds")
    (folder / "board.json").write_text(json.dumps(began))  # the board has been there for two hours

    def summary(minutes_ago):
        stamp = datetime.datetime.fromtimestamp(time.time() - minutes_ago * 60, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
        with open(str(record), "a") as handle:
            handle.write(json.dumps({"type": "system", "subtype": "compact_boundary", "timestamp": stamp}) + "\n")

    def marks():
        rows = json.loads(board(env, "status", "demo", "--json").stdout)["members"]
        return [flag["when"] for row in rows if row["agent"] == "AceAlpha" for flag in row["flags"] if flag["code"] == "compacted"]
    ace = dict(env, AGENT_NAME="AceAlpha")
    summary(60)
    assert len(marks()) == 1
    board(env, "set", "demo", "AceAlpha", "--task", "maps")  # somebody else's hand does not tell that it remembers
    board(env, "plan", "demo", "task", "t1", "--note", "soon", "--from", "CoolChief")
    assert len(marks()) == 1
    fake.messages = post_rows(9000, "AceAlpha", {"CoolChief": "to", "BoldBeta": "bcc"}, "[demo] @CoolChief maps at 40 %", "x", 50)
    assert marks() == []  # it posted ten minutes later
    summary(40)
    summary(30)
    assert [when.split(",")[0] for when in marks()] == ["2 times"]  # the one it has dealt with is not counted
    board(ace, "plan", "demo", "task", "t1", "--status", "working", "--from", "AceAlpha")
    assert marks() == []
    summary(0)
    assert len(marks()) == 1
    time.sleep(1.1)  # the roster's times are kept to the second
    board(ace, "set", "demo", "AceAlpha", "--status", "working")
    assert marks() == [] and "summarized" not in board(env, "rounds", "demo", "--from", "CoolChief").stdout


def test_a_member_hears_of_its_runs_ends_in_the_answer_to_its_own_command(env, tmp_path):
    """In the third trial of the watcher (12-22) three members were woken for runs that they had long gone on from, and that
    were on their lines still. Each had posted since the end, or begun the next run for the same task."""
    work, fake = team(env, tmp_path)
    folder, ace, chief = work / ".orrery-board" / "demo", dict(env, AGENT_NAME="AceAlpha"), ("--from", "CoolChief")
    for task in ("t1", "t2"):
        board(env, "plan", "demo", "task", task, "--title", task, "--owner", "AceAlpha", *chief)
    lines = lambda: json.loads((folder / "members.json").read_text())["members"]
    runs = lambda: sorted(lines()["AceAlpha"].get("runs") or {})
    history = lambda: [json.loads(line) for line in (folder / "runs.jsonl").read_text().splitlines()]
    flags = lambda: sorted((flag["code"], flag.get("run")) for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]
                           if row["agent"] == "AceAlpha" for flag in row["flags"] if flag["code"].startswith("run_"))
    post = ("members", "demo", "--from", "AceAlpha", "--to", "CoolChief", "--subject", "@CoolChief here it is")

    def ended(name, last, *more):
        log, process = tmp_path / (name + ".log"), subprocess.Popen(["sleep", "60"])
        log.write_text("step 1\n")
        board(env, "set", "demo", "AceAlpha", "--run", name, "--log", str(log), "--pid", str(process.pid), *more)
        process.kill()
        process.wait()
        with open(log, "a") as out:
            out.write(last)
        return log
    ended("fit", "ALL_DONE exit=0\n", "--for", "t1")
    # Nobody else's command tells it, nor one whose answer it does not read.
    others = board(dict(env, AGENT_NAME="CoolChief"), "posts", "demo").stderr
    others += board(env, *post).stderr  # it is not known whose shell this is
    others += board(ace, "status", "demo", "--json").stderr  # an answer in JSON is for a program
    others += subprocess.run([PYTHON, str(CLI), *post], env=ace, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30).stdout
    assert "your run" not in others  # (the last one: 2>&1 | tail, say)
    claude, own = dict(ace, CLAUDE_CODE_SESSION_ID="abc-1"), tmp_path / "abc-1" / "tasks" / "x.output"
    own.parent.mkdir(parents=True)
    kept = tmp_path / "abc-1" / "posts.txt"
    for unread in (os.devnull, str(kept)):
        with open(unread, "a") as out:
            subprocess.run([PYTHON, str(CLI), *post], env=claude, stdout=subprocess.DEVNULL, stderr=out, timeout=30, check=True)
    assert runs() == ["fit"] and "your run" not in kept.read_text()
    with open(own, "a") as out:  # where Claude Code's shell puts what a command says, of one in the background too
        subprocess.run([PYTHON, str(CLI), "posts", "demo"], env=claude, stdout=out, stderr=out, timeout=30, check=True)
    assert re.match(r"note: your run fit ended at \d\d-\d\d \d\d:\d\d \(exit 0, ok\)\. Check the result\. It stays until the post is seen in Mail, or clear it "
                    r"with: orrery-board set demo AceAlpha --run fit --running \'\'\n", own.read_text())  # first: a long answer may be cut
    assert "your run" not in board(ace, "plan", "demo").stderr and flags() == [("run_just_ended", "fit")]  # said once, and it stays

    # Only the post seen in Mail takes the run off the line. The JSON can be thrown away.
    assert board(ace, *post[:4]).returncode == 0 and runs() == ["fit"]
    told = board(ace, *post)
    assert "It stays until the post is seen in Mail" in told.stderr and runs() == ["fit"]
    assert json.loads(told.stdout)["to"] == ["CoolChief"]  # the post itself is as it was
    fake.messages = post_rows(201, "AceAlpha", {"CoolChief": "to"}, json.loads(told.stdout)["subject"], "good", 0)
    board(ace, "plan", "demo")
    assert runs() == [] and flags() == [] and [(run["run"], run["exit"]) for run in history()] == [("fit", 0)]
    assert "your run" not in board(ace, *post).stderr
    cleared = board(ace, "set", "demo", "AceAlpha", "--status", "standby", "--run", "fit", "--running", "")  # as the rules say: no error
    assert "run fit was off the line already" in cleared.stderr and lines()["AceAlpha"]["status"] == "standby"
    assert "taken_off" not in lines()["AceAlpha"] and len(history()) == 1
    assert board(ace, "set", "demo", "AceAlpha", "--run", "fit", "--running", "", check=False).returncode != 0

    # One that failed, or went without a word, stays until its member clears it, whatever begins after it.
    ended("bad", "ALL_DONE exit=1\n", "--for", "t1")
    ended("scan", "still at step 2\n", "--for", "t1")
    board(env, "rounds", "demo", *chief)  # the history has them from here on
    told = board(ace, "status", "demo").stderr
    assert re.search(r"your run bad ended at .* \(exit 1, FAILED\)\. See what failed and post it with what comes next, then clear it: "
                     r"orrery-board set demo AceAlpha --run bad --running \'\'", told)
    assert "your run scan is over: its process is gone, and its log does not say how it ended. Check the result, then clear it" in told
    again = board(ace, *post).stderr  # and once more when it is about to post
    assert "your run bad ended" in again and "your run scan is over" in again and "your run" not in board(ace, *post).stderr
    ended("killed", "ALL_DONE exit=143\n", "--for", "t1")
    ended("first", "ALL_DONE exit=0\n", "--for", "t1")
    time.sleep(1.1)  # when a run began is kept to the second
    launch = ("launch", "demo", "AceAlpha", "--for", "t1", "--log", str(tmp_path / "next.log"), "--run")
    with open(own, "a") as out:  # a loop in the background goes on with the next one: nobody reads what this says
        subprocess.run([PYTHON, str(CLI), *launch, "second", "--", "sleep", "30"], env=claude, stdout=out, stderr=out, timeout=30, check=True)
    assert runs() == ["bad", "killed", "scan", "second"]  # the end of the second is told in its turn
    assert flags() == [("run_just_ended", "bad"), ("run_just_ended", "killed"), ("run_just_ended", "scan")]
    assert "your run killed ended" not in board(ace, "posts", "demo").stderr and "killed" in runs()
    # (third on a log of its own: launch starts no run on a log that another run, here second, follows)
    third = board(ace, *launch[:6], str(tmp_path / "third.log"), "--run", "third", "--", "sleep", "30").stderr  # its member
    # stopped it, and starts another itself
    assert re.search(r"your run killed ended at .* \(exit 143, FAILED\)\. It is off your line now, as third is for the same task; its", third)
    assert runs() == ["bad", "scan", "second", "third"]
    assert sorted(run["run"] for run in history()) == ["bad", "first", "fit", "killed", "scan"]  # each once
    for name in ("second", "third"):
        subprocess.run(["kill", "-TERM", "-%d" % lines()["AceAlpha"]["runs"][name]["pid"]], check=True)

    # One that ended well while another for its task went on beside it: that other is no answer to it.
    for name in ("bad", "scan", "second", "third"):
        board(env, "set", "demo", "AceAlpha", "--run", name, "--running", "")
    beside = subprocess.Popen(["sleep", "60"])
    board(env, "set", "demo", "AceAlpha", "--run", "beside", "--log", str(kept), "--pid", str(beside.pid), "--for", "t2")
    ended("well", "ALL_DONE exit=0\n", "--for", "t2")
    assert "your run well ended" in board(ace, "plan", "demo").stderr and runs() == ["beside", "well"]
    time.sleep(1.1)
    started = board(ace, "launch", "demo", "AceAlpha", "--run", "then", "--for", "t2", "--log", str(tmp_path / "then.log"), "--", "true").stderr
    assert "your run well ended" in started and "as then is for the same task" in started and "well" not in runs() and "beside" in runs()
    beside.kill()
    beside.wait()

    # A log without a process that only gives a stage's exit code may go on: its run stays, and its failure shows later.
    queue, old = tmp_path / "queue.log", time.time() - 360
    queue.write_text("[queue] job-2 end 2026-12-14T12:25:29Z exit=0\n")
    os.utime(queue, (old, old))
    board(env, "set", "demo", "BoldBeta", "--running", "jobs", "--log", str(queue), "--log-every", "60m")
    on_since(work, "BoldBeta", 20)
    beta = dict(env, AGENT_NAME="BoldBeta")
    beta_post = ("members", "demo", "--from", "BoldBeta", "--to", "CoolChief", "--subject", "@CoolChief the jobs")
    assert "your run seems to have ended at" in board(beta, *beta_post).stderr
    assert lines()["BoldBeta"]["running"] == "jobs"
    queue.write_text("[queue] job-2 end 2026-12-14T12:25:29Z exit=0\n[queue] job-3 end 2026-12-14T12:35:29Z exit=1\n")
    os.utime(queue, (old, old))
    beta_flags = [row["flags"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"] if row["agent"] == "BoldBeta"][0]
    assert [(flag["code"], flag["exit"]) for flag in beta_flags if flag["code"].startswith("run_")] == [("run_exited", 1)]
    queue.write_text("ALL_DONE exit=0\n")
    assert "note: your run ended at" in board(beta, *beta_post).stderr
    assert lines()["BoldBeta"]["running"] == "jobs"
    fake.messages = post_rows(202, "BoldBeta", {"CoolChief": "to"}, "[demo] @CoolChief the jobs", "done", 0)
    board(beta, "plan", "demo")
    assert "running" not in lines()["BoldBeta"] and (history()[-1]["what"], history()[-1]["how"]) == ("jobs", "cleared")

    # A run handed on is said to whoever has it now; and a closed board is a record: nothing on it changes.
    ended("late", "ALL_DONE exit=1\n")
    assert "your run late ended" in board(ace, "plan", "demo").stderr and lines()["AceAlpha"]["runs"]["late"]["end_told"] == "said"
    board(env, "handover", "demo", "AceAlpha", "CleanCrow", "--from", "CoolChief", "--no-annotate")
    assert "end_told" not in lines()["CleanCrow"]["runs"]["late"]
    board(env, "close", "demo", "--why", "done", *chief)
    before = (folder / "members.json").read_bytes()
    assert "note: your run" not in board(dict(env, AGENT_NAME="CleanCrow"), "status", "demo").stderr
    assert (folder / "members.json").read_bytes() == before


def test_version_posts_beyond_the_limit_and_a_refused_ps(env, tmp_path):
    assert board(env, "--version").stdout.strip() == "orrery-board 0.3.0"
    work, fake = team(env, tmp_path)
    for number, minutes in ((9901, 30), (9902, 20), (9903, 10)):
        fake.messages += post_rows(number, "AceAlpha", {"BoldBeta": "to", "CoolChief": "bcc"}, "[demo] @BoldBeta n%d" % number, "x", minutes)
    result = board(env, "posts", "demo", "--json", "--limit", "2")
    assert [post["id"] for post in json.loads(result.stdout)] == [9903, 9902]  # the JSON itself stays whole
    assert "showing the newest 2 of 3 posts (--limit 3 shows them all)" in result.stderr
    assert "showing" not in board(env, "posts", "demo", "--json", "--limit", "3").stderr
    # A sandbox that refuses ps: --pid says why it cannot be checked, and a run noted with ps at hand is not called ended.
    refused = tmp_path / "refused"
    refused.mkdir()
    (refused / "ps").write_text("#!/bin/sh\necho 'ps: Operation not permitted' >&2\nexit 1\n")
    (refused / "ps").chmod(0o755)
    sandboxed = dict(env, PATH="%s:%s" % (refused, env["PATH"]))
    log = tmp_path / "solve.log"
    log.write_text("step 1\n")
    result = board(sandboxed, "set", "demo", "AceAlpha", "--running", "solve", "--log", str(log), "--pid", "4242", check=False)
    assert result.returncode != 0 and "ps could not run here" in result.stderr and "ALL_DONE" in result.stderr
    solve = subprocess.Popen(["sleep", "60"])
    try:
        board(env, "set", "demo", "AceAlpha", "--running", "solve", "--log", str(log), "--pid", str(solve.pid))
        codes = [flag["code"] for row in json.loads(board(sandboxed, "status", "demo", "--json").stdout)["members"]
                 if row["agent"] == "AceAlpha" for flag in row["flags"]]
        assert "run_ended" not in codes and "run_just_ended" not in codes
    finally:
        solve.kill()


def test_helpers_stay_at_work_and_a_handover_adds_to_a_member_already_on_the_board(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    chief = ("--from", "CoolChief")
    saved = lambda: json.loads((folder / "members.json").read_text())["members"]
    codes = lambda agent: [flag["code"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]
                           if row["agent"] == agent for flag in row["flags"]]
    board(env, "add", "demo", "AceAlpha", "--role", "slides", "--owns", "decks/ch01", "--task", "第1章を直す", "--no-annotate")
    board(env, "add", "demo", "BoldBeta", "--role", "review", "--owns", "notes/review", "--task", "見直し", "--no-annotate")
    # A helper at work on another's task keeps working when a task of its own, waiting for that one, is added.
    board(env, "plan", "demo", "task", "t1", "--title", "draft ch01", "--owner", "AceAlpha", "--status", "working", *chief)
    board(env, "plan", "demo", "task", "t1", "--helpers", "BoldBeta", "--from", "AceAlpha")
    board(env, "set", "demo", "BoldBeta", "--status", "working")
    result = board(env, "plan", "demo", "task", "t2", "--title", "check ch01", "--owner", "BoldBeta", "--after", "t1", *chief)
    assert "BoldBeta status working" not in result.stderr and saved()["BoldBeta"]["status"] == "working"
    assert "status_mismatch" not in codes("BoldBeta")
    result = board(env, "plan", "demo", "task", "t1", "--status", "todo", *chief)  # the task it helps with stops
    assert "roster: BoldBeta status working -> todo" in result.stderr  # then its own tasks say what it does
    # Handed to a member already on the board: its role and files are added to, not written over.
    result = board(env, "handover", "demo", "AceAlpha", "BoldBeta", "--no-annotate", *chief)
    assert "kept its own role, files and status, and added AceAlpha's" in result.stdout
    bold = saved()["BoldBeta"]
    assert bold["role"] == "review + slides" and bold["owns"] == ["notes/review", "decks/ch01"]
    assert bold["task"] == "見直し；AceAlpha の引き継ぎ：第1章を直す"
    board(env, "add", "demo", "CalmGamma", "--role", "review + slides", "--owns", "notes/index", "--no-annotate")
    board(env, "handover", "demo", "BoldBeta", "CalmGamma", "--no-annotate", *chief)
    calm = saved()["CalmGamma"]
    assert calm["role"] == "review + slides" and calm["owns"] == ["notes/index", "notes/review", "decks/ch01"]
    result = board(env, "handover", "demo", "CalmGamma", "NewNova", "--role", "lead", "--no-annotate", *chief)
    assert saved()["NewNova"]["role"] == "lead" and saved()["NewNova"]["owns"] == ["notes/index", "notes/review", "decks/ch01"]
    assert "kept its own" not in result.stdout


def test_init_leaves_nothing_when_the_registry_cannot_be_written_and_registers_an_orphan(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    registry = Path(env["ORRERY_BOARD_HOME"])
    registry.mkdir(parents=True)
    registry.chmod(0o500)  # as a sandbox that writes only inside the work folder would refuse
    try:
        failed = board(env, "init", "demo", "--dir", str(work), "--goal", "g", "--coordinator", "CoolChief", "--no-annotate",
                       check=False)
        assert failed.returncode != 0 and "board demo was not made" in failed.stderr and "sandbox" in failed.stderr
        assert not (work / ".orrery-board" / "demo").exists()
    finally:
        registry.chmod(0o700)
    # An orphan an older init left (files there, registry without it) is registered again, its files as they were.
    board(env, "init", "demo", "--dir", str(work), "--goal", "g", "--coordinator", "CoolChief", "--no-annotate")
    (registry / "boards.json").write_text("{}")
    again = board(env, "init", "demo", "--dir", str(work), "--goal", "other", "--coordinator", "CoolChief", "--no-annotate")
    assert "registered it" in again.stdout
    assert json.loads(board(env, "status", "demo", "--json").stdout)["goal"] == "g"
    assert board(env, "init", "demo", "--dir", str(work), "--goal", "g", "--no-annotate", check=False).returncode != 0


def test_a_dsh_poster_gets_itself_in_to_when_nobody_is_woken(env, tmp_path):
    work, _fake = team(env, tmp_path, live("CoolChief", program="dsh", harness_kind="dsh"), live("AceAlpha"), live("BoldBeta"))
    result = board(env, "members", "demo", "--from", "CoolChief", "--to", "owner", "--subject", "started")
    message = json.loads(result.stdout)
    assert message["to"] == ["CoolChief"] and sorted(message["bcc"]) == ["AceAlpha", "BoldBeta"]
    assert "[owner]" in message["subject"] and "once that notice has come" in result.stderr


def test_launch_starts_a_run_that_ends_its_log_and_goes_on_the_roster(env, tmp_path):
    work, _fake = team(env, tmp_path)
    log = tmp_path / "out" / "solve.log"
    started = board(env, "launch", "demo", "AceAlpha", "--log", str(log), "--running", "solve", "--",
                    "sh", "-c", "echo step 1; exit 3")
    assert "started process" in started.stdout and "ALL_DONE" in started.stdout
    record = json.loads((work / ".orrery-board" / "demo" / "members.json").read_text())["members"]["AceAlpha"]
    assert record["running"] == "solve" and record["log"] == str(log) and str(record["pid"]).isdigit()
    for _ in range(50):
        if log.exists() and "ALL_DONE" in log.read_text():
            break
        time.sleep(0.1)
    assert log.read_text().splitlines() == ["step 1", "ALL_DONE exit=3"]
    assert board(env, "launch", "demo", "AceAlpha", "--log", str(log), check=False).returncode != 0  # no command after --


def test_rounds_ask_the_poster_of_a_post_that_missed_a_member(env, tmp_path):
    work, fake = team(env, tmp_path)
    time.sleep(1)  # the post comes after the board's start
    fake.messages = post_rows(1500, "AceAlpha", {"CoolChief": "to"}, "[demo] @CoolChief H600 added", "added", 0)
    time.sleep(1.1)  # a round's time is kept to the second: the next round then starts after the post
    out = board(env, "rounds", "demo", "--from", "CoolChief").stdout
    assert "post #1500 did not reach BoldBeta" in out and "orrery-board members demo --from CoolChief --to AceAlpha" in out
    assert "#1500 did not reach BoldBeta" not in board(env, "rounds", "demo", "--from", "CoolChief").stdout  # once


def test_body_out_keeps_a_long_body_out_of_the_json_and_subjects_lose_doubled_prefixes(env, tmp_path):
    work, _fake = team(env, tmp_path, live("CoolChief", program="dsh", harness_kind="dsh"), live("AceAlpha"), live("BoldBeta"))
    body = tmp_path / "body.md"
    body.write_text('line "one"\nline two\n')
    out = tmp_path / "out" / "post.md"
    result = board(env, "members", "demo", "--from", "CoolChief", "--to", "owner", "--subject", "[owner] started",
                   "--body-file", str(body), "--body-out", str(out))
    message = json.loads(result.stdout)
    assert "body_md" not in message and out.read_text() == 'line "one"\nline two\n' and "body_md is in" in result.stderr
    assert message["subject"] == "[demo] [owner] started"
    again = json.loads(board(env, "members", "demo", "--from", "CoolChief", "--to", "AceAlpha",
                             "--subject", "[demo] @AceAlpha go").stdout)
    assert again["subject"] == "[demo] @AceAlpha go"
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"tasks": [{"id": "t1", "title": "solve", "owner": "AceAlpha"}]}))
    announced = board(env, "plan", "demo", "apply", str(plan), "--why", "first", "--from", "CoolChief", "--announce",
                      "--body-file", str(body), "--body-out", str(out))
    assert "body_md" not in json.loads(announced.stdout) and "plan v2 (first):" in out.read_text()
    board(env, "plan", "demo", "task", "t1", "--status", "done", "--from", "AceAlpha")
    assert "plan v2: 1/1 tasks done (0 verified)" in board(env, "status", "demo").stdout
    board(env, "plan", "demo", "task", "t1", "--verified-by", "CoolChief", "--from", "CoolChief")
    assert "plan v2: 1/1 tasks done (1 verified)" in board(env, "status", "demo").stdout


def test_the_last_task_done_says_what_keeps_the_board_from_finished(env, tmp_path):
    """A coordinator closed the plan's last task after its [done] post (12-24): what kept the board from finished stayed till
    a watcher's look. The change that finishes the plan says it at once; one that leaves a task open says nothing."""
    work, fake = team(env, tmp_path)
    chief = ("--from", "CoolChief")
    for task in ("t1", "t2"):
        board(env, "plan", "demo", "task", task, "--title", task, "--owner", "AceAlpha", *chief)
    board(env, "set", "demo", "BoldBeta", "--status", "working")
    first = board(env, "plan", "demo", "task", "t1", "--status", "done", "--from", "AceAlpha").stderr
    assert "every task is done" not in first
    last = board(env, "plan", "demo", "task", "t2", "--status", "done", "--from", "AceAlpha").stderr
    assert "note: every task is done; the board shows finished once nothing keeps it:" in last
    assert "the roster still says busy for BoldBeta (working)" in last
    shown = [row["agent"] + " " + flag["code"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]
             for flag in row["flags"] if flag["code"] not in ("run_just_ended", "log_pending", "folder_elsewhere")]
    assert all(flag in last for flag in shown), (shown, last)  # the flags status shows, the note names too
    # The one who asks is at work because it asks: not named as what keeps the board (it could do nothing about it).
    fake.rows["AceAlpha"]["act_state"] = "work"
    board(env, "plan", "demo", "task", "t2", "--status", "working", "--from", "AceAlpha")
    again = board(dict(env, AGENT_NAME="AceAlpha"), "plan", "demo", "task", "t2", "--status", "done", "--from", "AceAlpha").stderr
    assert "still at work" not in again and "every task is done" in again


def test_finished_plan_flags_a_roster_still_busy(env, tmp_path):
    """A member's last status change can come after the final round: with every task done, a busy roster entry keeps
    the board from showing finished, so setting it and the coordinator's [done] both say so."""
    team(env, tmp_path)
    chief = ("--from", "CoolChief")
    board(env, "plan", "demo", "task", "t1", "--title", "check", "--owner", "AceAlpha", *chief)
    board(env, "plan", "demo", "task", "t1", "--status", "done", "--from", "AceAlpha")
    note = board(env, "set", "demo", "AceAlpha", "--status", "review").stderr
    assert "every task in the plan is done, so AceAlpha=review keeps a warning" in note
    report = ("members", "demo", "--from", "CoolChief", "--to", "all", "--subject", "[owner] [done] round finished")
    note = board(env, *report).stderr
    assert "roster still says busy for AceAlpha (review)" in note and "orrery-board set demo AceAlpha --status done" in note
    assert "roster still says busy" not in board(env, "members", "demo", "--from", "AceAlpha", "--to", "CoolChief",
                                                 "--subject", "@CoolChief [done] check").stderr  # only the coordinator's report
    board(env, "set", "demo", "AceAlpha", "--status", "done")
    assert "roster still says busy" not in board(env, *report).stderr
    board(env, "plan", "demo", "task", "t2", "--title", "more", "--owner", "AceAlpha", *chief)
    assert "keeps a warning" not in board(env, "set", "demo", "AceAlpha", "--status", "working").stderr


def test_mail_wake_puts_wake_to_on_every_printed_post(env, tmp_path):
    """ORRERY Mail from 2026-12-08 wakes bcc recipients unless a post says wake "to": once turned on, every post the
    board prints carries it (whole posts and the bare roster alike); off by default for an older Mail."""
    team(env, tmp_path)
    post = ("members", "demo", "--from", "CoolChief", "--to", "AceAlpha", "--subject", "@AceAlpha hello")
    assert "wake" not in json.loads(board(env, *post).stdout)
    assert "mail-wake off" in board(env, "mail-wake").stdout
    turned = board(env, "mail-wake", "on")
    assert "mail-wake on" in turned.stdout and "refuses the wake argument" in turned.stderr
    printed = json.loads(board(env, *post).stdout)
    assert printed["wake"] == "to" and printed["to"] == ["AceAlpha"] and "BoldBeta" in printed["bcc"]
    assert json.loads(board(env, "members", "demo", "--from", "CoolChief", "--to", "AceAlpha").stdout)["wake"] == "to"
    board(env, "mail-wake", "off")
    assert "wake" not in json.loads(board(env, *post).stdout)


def test_a_member_working_while_its_roster_says_it_waits_is_flagged(env, tmp_path):
    """The roster is each member's own report. Seen working for a while (in an unbroken run of the board's looks)
    while its roster still says it waits: a flag asks it to say what it works on. A short look at a notice does not."""
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    board(env, "set", "demo", "AceAlpha", "--status", "waiting", "--task", "次の指示待ち")
    codes = lambda: {row["agent"]: [flag["code"] for flag in row["flags"]]
                     for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}
    fake.rows["AceAlpha"]["act_state"] = "work"
    assert "status_stale" not in codes()["AceAlpha"]  # just seen working: it may only be reading a notice
    assert "AceAlpha" in json.loads((folder / "seen.json").read_text())["work_since"]
    assert "seen.json" in (folder / ".gitignore").read_text()
    started = time.time() - 30 * 60  # seen working for half an hour, and its roster set before that
    (folder / "seen.json").write_text(json.dumps({"work_since": {"AceAlpha": started}}))
    roster = json.loads((folder / "members.json").read_text())
    roster["members"]["AceAlpha"]["updated_at"] = datetime.datetime.fromtimestamp(started - 60, datetime.timezone.utc).isoformat()
    (folder / "members.json").write_text(json.dumps(roster))
    assert re.search(r"! roster says waiting, but it has been working for 3\d min", board(env, "status", "demo").stdout)
    rounds = board(env, "rounds", "demo", "--from", "CoolChief").stdout
    assert "AceAlpha" in rounds and "set demo AceAlpha --status working" in rounds
    board(env, "set", "demo", "AceAlpha", "--status", "working", "--task", "図を直す")  # saying so clears it
    assert "status_stale" not in codes()["AceAlpha"]
    fake.rows["AceAlpha"]["act_state"] = "wait"  # a look that finds it waiting ends the run
    codes()
    assert "AceAlpha" not in json.loads((folder / "seen.json").read_text())["work_since"]
    # The one running the command works because it runs it: its own run is not counted.
    fake.rows["CoolChief"]["act_state"] = "work"
    board(dict(env, AGENT_NAME="CoolChief"), "status", "demo")
    assert "CoolChief" not in json.loads((folder / "seen.json").read_text())["work_since"]


def test_both_guides_cover_launch_limits_and_the_quiet_rules_notice():
    for suffix in ("", ".en"):
        start = (ROOT / ("README%s.md" % suffix)).read_text(encoding="utf-8")
        for cap in (2, 0):
            assert "orrery-board rounds grayscott --max-runs %d --from MerryCopernicus" % cap in start
        assert any(all(word in line for word in ("`set`", "`launch`", "`--put-by`")) for line in start.splitlines())
        guide = (ROOT / "docs" / ("boardwatcher%s.md" % suffix)).read_text(encoding="utf-8")
        lines = [line for line in guide.splitlines() if "`status_mismatch`" in line and "`compacted`" in line]
        assert len(lines) >= 2 and all("`rules_changed`" in line for line in lines[:2])
        assert "orrery-board skill --coordinator" in guide and cli_module().RULES_READ_LINE in guide


def dated_rule(folder, name, stamp):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(name, encoding="utf-8")
    os.utime(path, (stamp, stamp))


def test_a_coordinator_from_before_a_rules_change_is_asked_to_read_them_again(env, tmp_path, monkeypatch, capsys):
    """The review plan (12-25): a coordinator that has run since before a Board update knows nothing of what came with it
    till it reads the rules again (one board's wrote its report by hand). Once the rules changed while
    its board went on, it is flagged until it posts that it read them; a board begun after the change is not."""
    work, fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli, folder = cli_module(), work / ".orrery-board" / "demo"

    def codes():
        cli.main(["status", "demo", "--json"])
        return {row["agent"]: [flag["code"] for flag in row["flags"]] for row in json.loads(capsys.readouterr().out)["members"]}
    record = json.loads((folder / "board.json").read_text())
    begun = time.time() - 7200  # a board that has gone on for two hours
    (folder / "board.json").write_text(json.dumps(dict(record, created_at=cli.iso_time(begun))))
    monkeypatch.setattr(cli, "SKILL_DIR", tmp_path / "rules")
    dated_rule(cli.SKILL_DIR, "SKILL.md", begun - 600)
    dated_rule(cli.SKILL_DIR, "coordinator.md", time.time() + 3600)  # a change still to come: nothing yet
    assert "rules_changed" not in codes()["CoolChief"]
    dated_rule(cli.SKILL_DIR, "coordinator.md", begun - 60)  # before the board began: read as they are
    assert "rules_changed" not in codes()["CoolChief"]
    dated_rule(cli.SKILL_DIR, "coordinator.md", time.time() - 1200)  # while the board went on
    found = codes()
    assert "rules_changed" in found["CoolChief"] and "rules_changed" not in found["AceAlpha"]
    cli.main(["rounds", "demo", "--from", "CoolChief"])
    said = capsys.readouterr().out
    assert "the board's rules changed" in said and "orrery-board skill --coordinator" in said and "窓口役の決まりを読みました" in said
    fake.messages = post_rows(2001, "CoolChief", {"AceAlpha": "to"}, "[demo] 読みました", "窓口役の決まりを読みました。", 30)
    assert "rules_changed" in codes()["CoolChief"]  # posted before the change: not about these rules
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--status", "done", "--from", "CoolChief")
    assert "rules_changed" not in codes()["CoolChief"]  # nothing is left to coordinate: it would only keep the board from showing finished
    board(env, "plan", "demo", "task", "b", "--title", "B", "--owner", "AceAlpha", "--from", "CoolChief")
    assert "rules_changed" in codes()["CoolChief"]  # there is work again
    fake.messages = post_rows(2002, "CoolChief", {"AceAlpha": "to"}, "[demo] 読みました", "窓口役の決まりを読みました。", 1)
    assert "rules_changed" not in codes()["CoolChief"]


@pytest.mark.parametrize("part", ["coordinator.md", "SKILL.md"])
def test_rules_changed_returns_only_after_a_newer_coordinator_rule(part, tmp_path, monkeypatch):
    cli, start = cli_module(), int(time.time()) - 7200
    monkeypatch.setattr(cli, "SKILL_DIR", tmp_path / "rules")
    monkeypatch.setattr(cli, "dashboard_instance", lambda: (True, None))
    header = dict(name="demo", coordinator="CoolChief", created_at=cli.iso_time(start))
    chief = dict(desired="active", added_at=header["created_at"])
    post = dict(id=1, sender="CoolChief", ts_unix=start + 600, body=cli.RULES_READ_LINE, recipients={})

    def flags():
        rows, _, _, read = cli.member_rows("demo", tmp_path, header, {"members": {"CoolChief": chief}}, cli.normal_plan({}),
                                          live={"CoolChief": live("CoolChief")}, record=False, health={},
                                          mail=lambda: {"posts": [post], "outside": []})
        assert read
        return {f["code"]: f["since"] for f in rows[0]["flags"] if f["code"].startswith("rules_")}

    for name in ("coordinator.md", "SKILL.md"):
        dated_rule(cli.SKILL_DIR, name, start + 300)
    assert flags() == {}  # already read both
    dated_rule(cli.SKILL_DIR, "report.md", start + 2400)
    assert flags() == {}  # the guide is read separately, even when it is the newest file
    dated_rule(cli.SKILL_DIR, part, start + 1200)
    assert flags() == {"rules_changed": cli.shown_time(start + 1200)}
    chief["rules_due"] = cli.iso_time(start + 1500)  # a later hand-over already asks for the rules
    assert flags() == {"rules_unread": cli.shown_time(start + 1500)}
    post.update(id=2, ts_unix=start + 1800)
    assert flags() == {}
    dated_rule(cli.SKILL_DIR, part, start + 3000)
    assert flags() == {"rules_changed": cli.shown_time(start + 3000)}
    post.update(id=3, ts_unix=start + 3600)
    assert flags() == {}


def test_rules_changed_needs_both_files_and_a_change_during_the_board(tmp_path, monkeypatch):
    cli, start = cli_module(), int(time.time()) - 7200
    monkeypatch.setattr(cli, "SKILL_DIR", tmp_path / "missing")
    header = {"created_at": cli.iso_time(start)}
    assert cli.rules_changed_on(header) is None
    dated_rule(cli.SKILL_DIR, "SKILL.md", start + 60)
    assert cli.rules_changed_on(header) is None
    (cli.SKILL_DIR / "coordinator.md").mkdir()  # a directory has a timestamp but is not a readable rule
    assert cli.rules_changed_on(header) is None
    (cli.SKILL_DIR / "coordinator.md").rmdir()
    dated_rule(cli.SKILL_DIR, "coordinator.md", start + 10800)
    assert cli.rules_changed_on(header) is None  # the newer one is in the future
    dated_rule(cli.SKILL_DIR, "coordinator.md", start - 60)
    assert cli.rules_changed_on(header) == start + 60
    dated_rule(cli.SKILL_DIR, "SKILL.md", start)
    assert cli.rules_changed_on(header) is None  # begun at the change, not before
    (cli.SKILL_DIR / "SKILL.md").write_bytes(b"\xff")
    os.utime(cli.SKILL_DIR / "SKILL.md", (start + 120, start + 120))
    assert cli.rules_changed_on(header) is None  # metadata alone cannot tell whether skill can read the text
    with pytest.raises(SystemExit, match="cannot read"):
        cli.cmd_skill(SimpleNamespace(coordinator=True))
    (cli.SKILL_DIR / "SKILL.md").unlink()
    dated_rule(cli.SKILL_DIR, "coordinator.md", start + 600)
    assert cli.rules_changed_on(header) is None


def test_autostart_keeps_both_rule_mtimes_for_the_watcher(tmp_path, monkeypatch):
    """Use the actual autostart copier with a test checkout, a private HOME and no launchd."""
    cli, checkout = cli_module(), tmp_path / "checkout"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cli, "__file__", str(checkout / "bin" / "orrery-board"))
    monkeypatch.setattr(cli, "sys", SimpleNamespace(platform="darwin", executable=sys.executable))
    monkeypatch.setattr(cli, "subprocess", SimpleNamespace(run=Mock(return_value=SimpleNamespace(returncode=0))))
    monkeypatch.setattr(cli, "port_in_use", lambda port: False)
    source = checkout / "skills" / "orrery-board"
    for part, stamp in (("coordinator.md", 1600000000), ("SKILL.md", 1600010000)):
        dated_rule(source, part, stamp)
    cli.set_autostart(SimpleNamespace(no_autostart=False, port=8123, extra=None, tailnet_host=None, tailnet_user=None))
    copied = cli.autostart_copy() / "skills" / "orrery-board"
    for part in ("coordinator.md", "SKILL.md"):
        assert (copied / part).stat().st_mtime == (source / part).stat().st_mtime
    for rules in (source, copied):
        monkeypatch.setattr(cli, "SKILL_DIR", rules)
        assert cli.rules_changed_on({"created_at": cli.iso_time(1599990000)}) == 1600010000


def test_a_new_coordinator_is_flagged_until_it_says_it_read_the_rules(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha"), live("BoldBeta"), live("NewChief"))
    board(env, "handover", "demo", "CoolChief", "NewChief", "--from", "owner", "--no-annotate")
    codes = lambda: {row["agent"]: [flag["code"] for flag in row["flags"]]
                     for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}
    assert "rules_unread" in codes()["NewChief"]
    assert "read the coordinator rules" in board(env, "status", "demo").stdout
    rounds = board(env, "rounds", "demo", "--from", "NewChief").stdout
    assert "orrery-board skill --coordinator" in rounds and "窓口役の決まりを読みました" in rounds
    fake.messages = post_rows(2001, "NewChief", {"AceAlpha": "to", "BoldBeta": "to"}, "[demo] 引き継ぎました",
                              "窓口役の決まりを読みました。\n計画を見直します。", -1)
    assert "rules_unread" not in codes()["NewChief"]
    # A member handed over (not the coordinator) gets no such flag.
    board(env, "handover", "demo", "AceAlpha", "BoldBeta", "--from", "NewChief", "--no-annotate")
    assert "rules_unread" not in codes()["BoldBeta"]


def test_add_warns_when_the_name_has_no_portrait(env, tmp_path):
    """ORRERY names agents after scientists it has pictures of: a name without one was most likely chosen by hand."""
    team(env, tmp_path, live("CoolChief"), live("AceAlpha"), live("BoldBeta"), live("PreciseAstra"), live("DeftGalileo"))
    assert "no portrait for PreciseAstra" in board(env, "add", "demo", "PreciseAstra", "--role", "worker").stderr
    assert "portrait" not in board(env, "add", "demo", "DeftGalileo", "--role", "worker").stderr
    assert "portrait" not in board(env, "add", "demo", "AceAlpha", "--role", "worker", "--no-annotate").stderr


def test_exit_codes_tell_a_failed_run_from_a_finished_one(env, tmp_path):
    """A run log's last line can give an exit code: launch writes ALL_DONE exit=<code>, a job queue a line such as
    "[queue] <job> end <time> exit=<code>". The run then counts as over, a code other than 0 as a failure, and a failed
    run taken off the roster without a word is flagged until its member posts or starts another run."""
    work, fake = team(env, tmp_path)
    folder, chief = work / ".orrery-board" / "demo", ("--from", "CoolChief")
    flags = lambda: {row["agent"]: row["flags"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}
    six_minutes_ago = time.time() - 6 * 60

    log = tmp_path / "job-7.out"  # a job on a queue: no process here, so its log alone tells its end
    log.write_text("step 1\n[queue] job-7 end 2026-12-14T12:25:29Z exit=1\n")
    os.utime(log, (six_minutes_ago, six_minutes_ago))
    board(env, "set", "demo", "BoldBeta", "--running", "job 7", "--log", str(log), "--job", "job-7", "--log-every", "90m")
    on_since(work, "BoldBeta", 20)
    ended = flags()["BoldBeta"]
    assert [flag["code"] for flag in ended] == ["run_exited"] and ended[0]["exit"] == 1  # its interval does not matter
    assert "its run log says the run ended with exit 1, 6 min ago" in board(env, "status", "demo").stdout
    rounds = board(env, "rounds", "demo", *chief).stdout
    assert "your run ended with exit 1: check what failed" in rounds and "--to BoldBeta" in rounds
    now = json.loads(board(env, "runs", "demo", "--json").stdout)["now"]
    assert now[0]["exit"] == 1 and "its log says it ended: exit 1, FAILED" in board(env, "runs", "demo").stdout

    # Taken off the roster: the history keeps the code, and the member is flagged until it says something.
    on_since(work, "BoldBeta", 0)  # (not one from before the board was there)
    os.utime(log)
    board(env, "set", "demo", "BoldBeta", "--running", "")
    entry = [json.loads(line) for line in (folder / "runs.jsonl").read_text().splitlines()][-1]
    assert entry["exit"] == 1 and entry["job"] == "job-7"
    text = board(env, "runs", "demo").stdout
    assert "1 of them failed" in text and "exit 1, FAILED" in text
    failed = [flag for flag in flags()["BoldBeta"] if flag["code"] == "run_failed"]
    assert failed and failed[0]["exit"] == 1
    rounds = board(env, "rounds", "demo", *chief).stdout
    assert "post what failed and what comes next" in rounds and "--to BoldBeta" in rounds
    fake.messages = post_rows(9700, "BoldBeta", {"CoolChief": "to", "AceAlpha": "bcc"}, "[demo] @CoolChief job 7 failed",
                              "out of memory; a smaller batch next", -1)
    assert flags()["BoldBeta"] == []  # it posted after the run ended
    first = tmp_path / "job-9.out"
    first.write_text("Traceback ...\nexit code 2\n")
    board(env, "set", "demo", "AceAlpha", "--running", "job 9", "--log", str(first))
    board(env, "set", "demo", "AceAlpha", "--running", "")
    assert [flag["code"] for flag in flags()["AceAlpha"]] == ["run_failed"]
    retry = tmp_path / "job-10.out"
    retry.write_text("step 1\n")
    board(env, "set", "demo", "AceAlpha", "--running", "job 10", "--log", str(retry))
    assert flags()["AceAlpha"] == []  # a new run is its answer
    board(env, "set", "demo", "AceAlpha", "--running", "")
    assert flags()["AceAlpha"] == []  # and its newest run gave no failing code

    # The coordinator's own failed run is for it to see to, not to wake itself for; exit 0 is a plain end.
    own = tmp_path / "own.out"
    own.write_text("ALL_DONE exit=2\n")
    board(env, "set", "demo", "CoolChief", "--running", "check", "--log", str(own))
    board(env, "set", "demo", "CoolChief", "--running", "")
    rounds = board(env, "rounds", "demo", *chief).stdout
    assert "CoolChief: [" not in rounds and "CoolChief: its run ended with exit 2" in rounds and "--to CoolChief" not in rounds
    fine = tmp_path / "fine.out"
    fine.write_text("ALL_DONE exit=0\n")
    os.utime(fine, (six_minutes_ago, six_minutes_ago))
    board(env, "set", "demo", "AceAlpha", "--running", "maps", "--log", str(fine))
    on_since(work, "AceAlpha", 20)
    assert [(flag["code"], flag["exit"]) for flag in flags()["AceAlpha"]] == [("run_exited", 0)]
    assert "your run has ended (exit 0): check the result, post [done]" in board(env, "rounds", "demo", *chief).stdout

    # A run kept before the history held the code: it is read off the kept last line.
    with open(folder / "runs.jsonl", "a") as handle:
        handle.write(json.dumps({"agent": "AceAlpha", "what": "old", "ended": "2026-12-01T10:00:00+09:00",
                                 "tail": "[queue] job-1 end 2026-12-01T01:00:00Z exit=3", "how": "cleared"}) + "\n")
    history = json.loads(board(env, "runs", "demo", "--json", "--all").stdout)["history"]
    assert next(entry for entry in history if entry["what"] == "old")["exit"] == 3


def test_a_job_queues_own_end_line_ends_its_run_at_once(env, tmp_path):
    """A job queue ends the job's own log (named after the job) with "[queue] <job> end <time> exit=<code>". That line speaks
    for the whole job, as launch's ALL_DONE does: its member hears of the end at once, and the run leaves the roster when the
    member posts. (In a log of another name the same line may end a stage only: see the test of hearing of ends.)"""
    work, fake = team(env, tmp_path)
    folder, beta = work / ".orrery-board" / "demo", dict(env, AGENT_NAME="BoldBeta")
    lines = lambda: json.loads((folder / "members.json").read_text())["members"]
    log = tmp_path / "jobs" / "logs" / "x-001.out"
    log.parent.mkdir(parents=True)
    log.write_text("[queue] x-001 start 2026-12-24T05:00:00Z cpus=8 gpu=none\nstep 1\n")
    # As a queue puts it on for its member: not the member's own use of the board.
    board(env, "set", "demo", "BoldBeta", "--run", "x-001", "--running", "x-001 on the node (put on by the queue)", "--log", str(log),
          "--put-by", "node1-queue")
    assert "self_updated_at" not in lines()["BoldBeta"] and lines()["BoldBeta"]["runs"]["x-001"]["put_by"] == "node1-queue"
    assert "ended" not in board(beta, "plan", "demo").stderr
    log.write_text(log.read_text() + "[queue] x-001 end 2026-12-24T05:10:00Z exit=0\n")  # written just now
    heard = board(beta, "plan", "demo").stderr
    assert "your run x-001 ended at" in heard and "exit 0" in heard and "seems to have ended" not in heard
    assert json.loads(board(env, "runs", "demo", "--json").stdout)["now"][0]["exit"] == 0
    posted = board(beta, "members", "demo", "--from", "BoldBeta", "--to", "CoolChief", "--subject", "@CoolChief x-001 is done").stderr
    assert "your run x-001 ended at" in posted
    assert "x-001" in lines()["BoldBeta"]["runs"]
    fake.messages = post_rows(203, "BoldBeta", {"CoolChief": "to"}, "[demo] @CoolChief x-001 is done", "done", 0)
    board(beta, "plan", "demo")
    fake.messages = []  # the next case starts without any post that might answer its failure
    assert "runs" not in lines()["BoldBeta"]  # off the roster, as the post is its answer
    entry = [json.loads(line) for line in (folder / "runs.jsonl").read_text().splitlines()][-1]
    assert (entry["run"], entry["exit"], entry["what"], entry["put_by"]) == ("x-001", 0, "x-001 on the node (put on by the queue)", "node1-queue")
    assert "put on by node1-queue" in board(env, "runs", "demo").stdout

    # Stopped by the node (a time limit): the queue writes the end line itself, with a code that is no success.
    log2 = log.with_name("x-002.out")
    log2.write_text("step 1\n")
    board(env, "set", "demo", "BoldBeta", "--run", "x-002", "--running", "x-002 on the node", "--log", str(log2))
    log2.write_text("step 1\n[queue] x-002 end 2026-12-24T06:00:00Z exit=1 (TIMEOUT)\n")
    heard = board(beta, "plan", "demo").stderr
    assert "your run x-002 ended at" in heard and "exit 1, FAILED" in heard
    # Taken off without a word: flagged. A job the queue puts on is its member's answer only if asked for after the end.
    board(env, "set", "demo", "BoldBeta", "--run", "x-002", "--running", "")
    failed = lambda: [f["code"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]
                      if row["agent"] == "BoldBeta" for f in row["flags"] if f["code"].startswith("run_")]
    assert failed() == ["run_failed"]
    iso = lambda seconds: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))
    for name, asked, flagged in (("x-003", time.time() - 3600, ["run_failed"]), ("x-004", time.time() + 1, [])):
        other = log.with_name(name + ".out")
        other.write_text("step 1\n")
        board(env, "set", "demo", "BoldBeta", "--run", name, "--running", name, "--log", str(other), "--put-by", "node1-queue",
              "--asked-at", iso(asked))
        assert failed() == flagged, name


def test_one_log_follows_one_run(env, tmp_path):
    """A run cannot go on the roster on a log that a run a tool put on follows and that is not over, nor the other way round:
    each would be told of the one end (a job queue puts a job on for its member, who may put it on again). The refusal
    names the run to change instead and changes nothing; that run itself can still change; once it is over, the log can
    serve the next run. A member's own runs may share a log as before (a chain under new names, a batch)."""
    work, fake = team(env, tmp_path)
    folder, ace = work / ".orrery-board" / "demo", dict(env, AGENT_NAME="AceAlpha")
    board(env, "plan", "demo", "task", "t1", "--title", "t1", "--owner", "AceAlpha", "--from", "CoolChief")
    log = tmp_path / "jobs" / "logs" / "x-002.out"
    log.parent.mkdir(parents=True)
    log.write_text("step 1\n")
    board(env, "set", "demo", "AceAlpha", "--run", "x-002", "--running", "x-002 on the node (put on by the queue)", "--log", str(log),
          "--put-by", "node1-queue")
    before = (folder / "members.json").read_bytes()
    again = board(ace, "set", "demo", "AceAlpha", "--running", "my job", "--log", str(log), check=False)
    assert again.returncode != 0 and "AceAlpha's run x-002 (x-002 on the node (put on by the queue)) follows" in again.stderr
    assert "orrery-board set demo AceAlpha --run x-002 --for <task>" in again.stderr and "Nothing was changed." in again.stderr
    other = board(env, "set", "demo", "BoldBeta", "--run", "mine", "--running", "the same job", "--log", str(log), check=False)
    assert other.returncode != 0 and "follows" in other.stderr
    started = board(ace, "launch", "demo", "AceAlpha", "--run", "y", "--log", str(log), "--", "true", check=False)
    assert started.returncode != 0 and "Nothing was started." in started.stderr and "started process" not in started.stdout
    assert (folder / "members.json").read_bytes() == before and log.read_text() == "step 1\n"
    board(ace, "set", "demo", "AceAlpha", "--run", "x-002", "--for", "t1", "--log", str(log))  # the run itself changes
    assert json.loads((folder / "members.json").read_text())["members"]["AceAlpha"]["runs"]["x-002"]["for"] == "t1"
    own = tmp_path / "chain.log"  # the member's own runs on one log: as before
    own.write_text("stage 1\n")
    board(ace, "set", "demo", "AceAlpha", "--run", "s1", "--running", "stage 1", "--log", str(own))
    board(ace, "set", "demo", "AceAlpha", "--run", "s2", "--running", "stage 2", "--log", str(own))
    queued = board(env, "set", "demo", "AceAlpha", "--run", "q-1", "--running", "q-1", "--log", str(own), "--put-by", "node1-queue",
                   check=False)
    assert queued.returncode != 0 and "follows" in queued.stderr  # nor does a tool's run go on a log the member follows
    board(ace, "set", "demo", "AceAlpha", "--run", "s1", "--running", "")
    board(ace, "set", "demo", "AceAlpha", "--run", "s2", "--running", "")
    log.write_text("step 1\n[queue] x-002 end 2026-12-24T05:10:00Z exit=0\n")
    next_run = board(ace, "set", "demo", "AceAlpha", "--run", "x-003", "--running", "the next on the same log", "--log", str(log))
    assert sorted(json.loads((folder / "members.json").read_text())["members"]["AceAlpha"]["runs"]) == ["x-003"]
    assert "as x-003 is for the same task" in next_run.stderr  # x-002 ended well: its line went with the next run for t1
    entry = [json.loads(line) for line in (folder / "runs.jsonl").read_text().splitlines()][-1]
    assert (entry["run"], entry["exit"]) == ("x-002", 0)


def test_a_run_a_tool_puts_on_is_not_the_members_own_doing(env, tmp_path):
    """A job queue puts a job that began on the node on its member's line (set --put-by). That is no answer to a post that
    asked the member something, and no report of the member's: the line keeps its time, so a status that lags still shows.
    --put-by goes with a run's options alone. The member's own change to that run afterwards is its own doing again."""
    work, fake = team(env, tmp_path)
    folder, ace = work / ".orrery-board" / "demo", dict(env, AGENT_NAME="AceAlpha")
    lines = lambda: json.loads((folder / "members.json").read_text())["members"]
    flags = lambda: {row["agent"]: [flag["code"] for flag in row["flags"]] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}
    fake.messages = post_rows(1500, "CoolChief", {"AceAlpha": "to"}, "[demo] @AceAlpha which grid?", "which grid did you use?", 40)
    assert flags()["AceAlpha"] == ["unanswered"]
    before = lines()["AceAlpha"]["updated_at"]
    log = tmp_path / "jobs" / "logs" / "x-009.out"
    log.parent.mkdir(parents=True)
    log.write_text("step 1\n")
    time.sleep(1.1)  # a time kept to the second would move
    put = ("set", "demo", "AceAlpha", "--run", "x-009", "--running", "x-009 (the queue put it on)", "--log", str(log), "--put-by", "node1-queue")
    board(ace, *put)  # even run where the member's own name is about: --put-by says whose doing it is
    assert lines()["AceAlpha"]["updated_at"] == before and "self_updated_at" not in lines()["AceAlpha"]
    assert flags()["AceAlpha"] == ["unanswered"]  # a job that began is no answer
    assert json.loads(board(env, "runs", "demo", "--json").stdout)["now"][0]["put_by"] == "node1-queue"
    for more in (("--status", "working"), ("--task", "x")):
        mixed = board(env, "set", "demo", "AceAlpha", "--run", "x-010", "--running", "x", "--log", str(log.with_name("x-010.out")),
                      "--put-by", "node1-queue", *more, check=False)
        assert mixed.returncode != 0 and "--put-by goes with a named run's options alone" in mixed.stderr
    alone = board(env, "set", "demo", "AceAlpha", "--put-by", "node1-queue", check=False)
    assert alone.returncode != 0 and "--put-by goes with" in alone.stderr
    unnamed = board(env, "set", "demo", "AceAlpha", "--running", "x", "--log", str(log.with_name("x-013.out")), "--put-by", "q",
                    check=False)
    assert unnamed.returncode != 0 and "named run" in unnamed.stderr  # a tool's run has a name: none is left behind unnamed
    for wrong in (("--asked-at", "2026-12-24T05:00:00Z"), ("--asked-at", "soon", "--put-by", "q")):
        bad = board(env, "set", "demo", "AceAlpha", "--run", "x-014", "--running", "x", "--log", str(log.with_name("x-014.out")),
                    *wrong, check=False)
        assert bad.returncode != 0 and "--asked-at goes with --put-by" in bad.stderr
    # When the member asked for the job counts as its own doing: before the question, no answer; after it, its answer.
    iso = lambda seconds: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))
    for run, asked, answered in (("x-011", iso(time.time() - 3600), ["unanswered"]), ("x-012", iso(time.time() - 60), [])):
        log.with_name(run + ".out").write_text("step 1\n")
        board(env, "set", "demo", "AceAlpha", "--run", run, "--running", run, "--log", str(log.with_name(run + ".out")),
              "--put-by", "node1-queue", "--asked-at", asked)
        assert flags()["AceAlpha"] == answered and lines()["AceAlpha"]["runs"][run]["asked_at"] == asked, run
    board(ace, "set", "demo", "AceAlpha", "--run", "x-009", "--running", "x-009, the 30 kV map")  # its own words now
    assert lines()["AceAlpha"]["runs"]["x-009"]["put_by"] == "node1-queue" and "self_updated_at" in lines()["AceAlpha"]
    assert flags()["AceAlpha"] == []  # its own change answers


def test_a_handover_moves_a_tools_run_but_not_when_its_member_asked_for_it(env, tmp_path):
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    log = tmp_path / "jobs" / "logs" / "x-020.out"
    log.parent.mkdir(parents=True)
    log.write_text("step 1\n")
    board(env, "set", "demo", "AceAlpha", "--run", "x-020", "--running", "x-020", "--log", str(log), "--put-by", "node1-queue",
          "--asked-at", "2026-12-24T05:00:00Z")
    board(env, "handover", "demo", "AceAlpha", "CleanCrow", "--from", "CoolChief", "--no-annotate")
    run = json.loads((folder / "members.json").read_text())["members"]["CleanCrow"]["runs"]["x-020"]
    assert run["put_by"] == "node1-queue" and "asked_at" not in run  # the old member's asking is no answer of the new one's


def test_pause_and_restart_go_by_stillness_only_for_who_marked_itself_paused(env, tmp_path):
    """A dsh member whose state the dashboard cannot read, still for 5 minutes, counts as at rest for notices and flags, but
    pause stops it only if it marked itself paused, and restart never: the dashboard does not refuse an exit in a turn."""
    still = time.time() - 600
    rows = [live("CoolChief"), live("AceAlpha", harness="dsh", act_state=None, last_active=still),
            live("BoldBeta", harness="dsh", act_state=None, last_active=still)]
    work, fake = team(env, tmp_path, *rows)
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    result = board(env, "pause", "demo", "--from", "CoolChief", "--force", check=False)
    assert fake.posted("/api/exit") == ["AceAlpha"]  # it said it is done
    assert "unread     BoldBeta: the dashboard cannot read its state (still for 10 min), so it is not stopped" in result.stdout
    again = board(env, "restart", "demo", "BoldBeta", "--from", "CoolChief", "--standalone-ok", check=False)
    assert again.returncode != 0 and "so it is not restarted" in again.stderr and fake.posted("/api/exit") == ["AceAlpha"]


def test_archive_is_explicitly_owner_only_and_only_changes_the_registry(env, tmp_path):
    work, fake = team(env, tmp_path)
    env["AGENT_NAME"] = "owner"  # even that is not explicit confirmation
    root, path = work / ".orrery-board" / "demo", Path(env["ORRERY_BOARD_HOME"]) / "boards.json"
    files = lambda: {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}
    before, registry = files(), json.loads(path.read_text())
    calls = []
    fake.on_get = calls.append
    owner = ("--from", "owner")
    for command in ("archive", "unarchive"):
        for who in ((), ("--from", "CoolChief"), ("--from", "AceAlpha")):
            result = board(env, command, "demo", *who, check=False)
            assert result.returncode and "--from" in result.stderr
        result = board(env, command, "unknown", *owner, check=False)
        assert result.returncode and "no board named" in result.stderr
    result = board(env, "archive", "demo", *owner, check=False)
    assert result.returncode and "--open" in result.stderr and json.loads(path.read_text()) == registry
    message = board(env, "archive", "demo", *owner, "--open").stdout
    assert all(word in message.lower() for word in ("members", "watcher", "stickers", "unarchive"))
    stamp = json.loads(path.read_text())["demo"]["archived"]
    assert stamp["by"] == "owner" and datetime.datetime.fromisoformat(stamp["at"]).tzinfo
    # The second command must not reset the date, even when both commands finish in the same second.
    old = json.loads(path.read_text())
    old["demo"]["archived"]["at"] = "2026-01-02T03:04:05+09:00"
    path.write_text(json.dumps(old))
    board(env, "archive", "demo", *owner, "--open")
    assert json.loads(path.read_text()) == old
    assert "[archived]" in board(env, "list").stdout
    row, = json.loads(board(env, "list", "--json").stdout)["boards"]
    assert row == dict(name="demo", dir=str(work.resolve()), closed=None,
                       archived=dict(by="owner", at="2026-01-02T03:04:05+09:00"))
    assert board(env, "unarchive", "demo", "--from", "CoolChief", check=False).returncode
    assert json.loads(path.read_text()) == old
    board(env, "unarchive", "demo", *owner)
    assert json.loads(path.read_text()) == registry and "[archived]" not in board(env, "list").stdout
    assert files() == before and not calls


def test_archive_rereads_the_registry_under_lock_and_init_preserves_other_keys(env, tmp_path, monkeypatch):
    work, _ = team(env, tmp_path)
    cli = cli_module()
    monkeypatch.setenv("ORRERY_BOARD_HOME", env["ORRERY_BOARD_HOME"])
    path, lock = cli.registry_path(), cli.registry_locked
    stale = json.loads(path.read_text())
    board(env, "close", "demo", "--why", "done", "--from", "owner")

    @contextlib.contextmanager
    def init_first():
        # Deterministically put a second init between the command starting and acquiring its lock.
        board(env, "init", "other", "--dir", str(work), "--goal", "another", "--no-annotate")
        with lock():
            latest = json.loads(path.read_text())
            latest["demo"]["future"] = {"keep": True}
            latest["other"]["extra"] = 11
            cli.write_json(path, latest)
            yield

    with monkeypatch.context() as patch:
        patch.setattr(cli, "registry_locked", init_first)
        cli.main(["archive", "demo", "--from", "owner"])
    after = json.loads(path.read_text())
    assert after["demo"]["future"] == {"keep": True} and after["demo"]["archived"]["by"] == "owner"
    assert after["other"] == {"dir": str(work.resolve()), "extra": 11}
    assert not cli.register(stale, "demo", work.resolve(), "failed")
    assert json.loads(path.read_text()) == after
    board(env, "unarchive", "demo", "--from", "owner")
    del after["demo"]["archived"]
    assert json.loads(path.read_text()) == after


def test_archive_of_a_closing_expires_on_reopen_but_explicit_open_archive_stays(env, tmp_path):
    team(env, tmp_path)
    chief, owner = ("--from", "CoolChief"), ("--from", "owner")
    path = Path(env["ORRERY_BOARD_HOME"]) / "boards.json"
    row = lambda: json.loads(board(env, "list", "--json").stdout)["boards"][0]
    board(env, "close", "demo", "--why", "done", *chief)
    board(env, "archive", "demo", *owner)
    closed = row()
    assert closed["archived"]["by"] == "owner" and closed["closed"]["why"] == "done"
    assert "[archived]" in board(env, "list").stdout and "[closed" in board(env, "list").stdout
    saved = path.read_bytes()
    board(env, "reopen", "demo", *chief)
    assert "archived" not in json.loads(path.read_text())["demo"] and row()["archived"] is None
    # Reopening in a sandbox that cannot write to this machine's registry has the same effect.
    path.write_bytes(saved)
    assert row()["archived"] is None
    board(env, "close", "demo", "--why", "again", *chief)
    assert row()["archived"] is None
    header = tmp_path / "work" / ".orrery-board" / "demo" / "board.json"
    again = json.loads(header.read_text())
    again["closed"]["at"] = closed["closed"]["at"]  # both closings in one second: only their number tells them apart
    header.write_text(json.dumps(again))
    assert row()["archived"] is None
    board(env, "reopen", "demo", *chief)
    board(env, "archive", "demo", *owner, "--open")
    active = row()["archived"]
    board(env, "close", "demo", "--why", "again", *chief)
    board(env, "reopen", "demo", *chief)
    assert active and row()["archived"] == active
    board(env, "unarchive", "demo", *owner)
    assert row()["archived"] is None


def test_archive_mark_covers_neither_a_later_closing_nor_a_new_board_of_that_name(env, tmp_path):
    work, _ = team(env, tmp_path)
    owner = ("--from", "owner")
    folder, path = work / ".orrery-board" / "demo", Path(env["ORRERY_BOARD_HOME"]) / "boards.json"
    header = folder / "board.json"
    row = lambda: json.loads(board(env, "list", "--json").stdout)["boards"][0]
    active = header.read_bytes()
    header.unlink()  # unreadable when it is put away, so nobody knows that it is open
    board(env, "archive", "demo", *owner)
    registry = json.loads(path.read_text())
    registry["demo"]["archived"]["at"] = "2026-01-02T03:04:05+09:00"
    path.write_text(json.dumps(registry))
    header.write_bytes(active)
    assert row()["archived"] is None
    board(env, "close", "demo", "--why", "done", "--from", "CoolChief")
    assert row()["closed"]["why"] == "done" and row()["archived"] is None  # it did not go back by itself
    # Closed already when it was put away unread: it stays away.
    closed = header.read_bytes()
    header.write_text("{")
    board(env, "unarchive", "demo", *owner)
    board(env, "archive", "demo", *owner)
    header.write_bytes(closed)
    assert row()["archived"]
    lock = path.parent / ".lock"
    lock.chmod(0o444)  # its coordinator may write only in the work folder
    try:
        said = board(env, "reopen", "demo", "--from", "CoolChief").stderr
    finally:
        lock.chmod(0o644)
    assert "orrery-board unarchive demo --from owner" in said and row()["archived"] is None
    # Put away again with --open while it cannot be read: it stays away even when it turns out open.
    header.unlink()
    board(env, "archive", "demo", "--open", *owner)
    header.write_bytes(active)
    assert row()["archived"]
    mark = json.loads(path.read_text())
    board(env, "archive", "demo", *owner)  # away already: nothing to confirm, and nothing changes
    assert json.loads(path.read_text()) == mark
    # Its folder is gone, and init makes another board under the name: that one is on the page.
    shutil.rmtree(folder)
    assert row()["archived"]
    board(env, "init", "demo", "--dir", str(work), "--goal", "another project", "--no-annotate")
    assert row()["archived"] is None and json.loads(path.read_text())["demo"] == {"dir": str(work.resolve())}


def test_list_gives_each_board_as_json_for_a_program(env, tmp_path):
    work, fake = team(env, tmp_path)
    rows = json.loads(board(env, "list", "--json").stdout)["boards"]
    assert [row["name"] for row in rows] == ["demo"] and Path(rows[0]["dir"]).resolve() == work.resolve()
    assert rows[0]["closed"] is None and "error" not in rows[0]
    board(env, "close", "demo", "--why", "done", "--from", "CoolChief")
    closed = json.loads(board(env, "list", "--json").stdout)["boards"][0]["closed"]
    assert closed["why"] == "done" and "[closed" in board(env, "list").stdout


def test_decisions_reach_a_new_member_through_the_brief_status_and_a_list(env, tmp_path):
    """A new member's inbox holds none of the board's decisions, and teams name them by number (D19): the hand-over
    brief gives the ones its record and tasks name and the newest, status counts them, and decide --list lists them."""
    team(env, tmp_path)
    chief = ("--from", "CoolChief")
    for number in range(1, 8):
        board(env, "decide", "demo", "--quote", "rule %d" % number, "--note", "context %d" % number, *chief)
    board(env, "decide", "demo", "--quote", "first line\nsecond line", "--by", "CoolChief", *chief)
    board(env, "decide", "demo", "--amend", "D2", "--note", "context 2, corrected", *chief)
    board(env, "set", "demo", "AceAlpha", "--task", "D2 に沿って格子を作る（D2 の範囲で、#1271 と #1271 を見て）")
    board(env, "plan", "demo", "task", "t1", "--title", "mesh", "--owner", "AceAlpha", "--note", "D1 の条件で", *chief)

    text = board(env, "brief", "demo", "AceAlpha").stdout
    section = text[text.index("## 決定事項"):]
    assert "全 8 件" in section and "orrery-board decide demo --list" in section
    assert "- D2（" in section and "［前の担当の記録が指す］：rule 2" in section and "補足：context 2, corrected" in section
    assert section.index("- D2（") < section.index("- D1（") < section.index("- D8（") < section.index("- D4（")
    assert "first line / second line" in section and "- D3（" not in section  # the newest five, and those it names
    assert section.count("- D2（") == 1 and text.count("### #1271") <= 1  # named twice, given once

    listed = board(env, "decide", "demo", "--list").stdout
    assert listed.startswith("decisions on demo: 8") and listed.count("\n- D") == 8
    assert "- D8 " in listed and "by CoolChief (posted by CoolChief): first line / second line" in listed
    assert "note: context 2, corrected (corrected " in listed
    newest = board(env, "decide", "demo", "--list", "--limit", "3").stdout
    assert "the newest 3 of them" in newest and "- D6 " in newest and "- D5 " not in newest

    assert "decisions: 8, the newest D8" in board(env, "status", "demo").stdout
    state = json.loads(board(env, "status", "demo", "--json").stdout)["decisions"]
    assert state["count"] == 8 and state["newest"]["id"] == "D8"

    board(env, "close", "demo", "--why", "done", *chief)
    assert "decisions on demo: 8" in board(env, "decide", "demo", "--list").stdout  # a record still reads
    assert board(env, "decide", "demo", "--quote", "late", *chief, check=False).returncode != 0


def test_usage_limits_are_read_only_when_asked(env, tmp_path):
    """Each reading of the usage limits makes the dashboard ask every provider, so nothing reads them unless asked:
    status --quota once, or every round after rounds --quota on (until --quota off)."""
    later = time.time() + 3600
    _work, fake = team(env, tmp_path, live("CoolChief", program="claude-code"),
                       live("AceAlpha", harness_kind="dsh", provider="opencode-go"), live("BoldBeta", harness_kind="dsh", provider="strata"))
    fake.quotas = {"providers": [
        {"provider": "claude", "buckets": [{"id": "five_hour", "label": "5h", "used_percent": 20.0, "remaining_percent": 80.0,
                                            "resets_at": later}]},
        {"provider": "opencode-go", "buckets": [{"id": "rolling", "label": "5h", "used_percent": 0.0, "remaining_percent": 100.0},
                                                {"id": "weekly", "label": "Weekly", "used_percent": 90.0, "remaining_percent": 10.0,
                                                 "resets_at": later}]},
        {"provider": "codex", "buckets": [{"id": "codex-10080m", "label": "7d", "used_percent": 99.0}]}]}
    chief = ("--from", "CoolChief")
    assert "usage left" not in board(env, "status", "demo").stdout
    assert "usage left" not in board(env, "rounds", "demo", *chief).stdout
    assert fake.quota_calls == 0  # by default nothing reads them

    text = board(env, "status", "demo", "--quota").stdout
    assert fake.quota_calls == 1 and "usage left (read now, as --quota asked):" in text
    assert text.index("OpenCode Go (AceAlpha): Weekly 10% left (resets ") < text.index("Claude (CoolChief): 5h 80% left")
    assert "Codex" not in text  # nobody on the board draws on it; BoldBeta runs a local model
    quota = json.loads(board(env, "status", "demo", "--quota", "--json").stdout)["quota"]
    assert [row["provider"] for row in quota] == ["opencode-go", "claude"] and quota[0]["users"] == ["AceAlpha"]
    assert "quota" not in json.loads(board(env, "status", "demo", "--json").stdout)

    assert "read the usage limits each round" in board(env, "rounds", "demo", "--quota", "on", *chief).stdout
    assert "reading the usage limits each round" in board(env, "status", "demo").stdout
    calls = fake.quota_calls
    rounds = board(env, "rounds", "demo", *chief).stdout
    assert fake.quota_calls == calls + 1
    assert "- OpenCode Go: Weekly 10% left" in rounds and "on it: AceAlpha" in rounds and "finish their step" in rounds
    assert "usage left: OpenCode Go (AceAlpha): 5h 100% left; Weekly 10% left" not in rounds  # least left first
    assert "usage left: OpenCode Go (AceAlpha): Weekly 10% left" in rounds
    assert "[also last round]" in board(env, "rounds", "demo", *chief).stdout
    assert "no longer read" in board(env, "rounds", "demo", "--quota", "off", *chief).stdout
    calls = fake.quota_calls
    assert "usage left" not in board(env, "rounds", "demo", *chief).stdout and fake.quota_calls == calls

    board(env, "close", "demo", "--why", "done", *chief)
    assert board(env, "rounds", "demo", "--quota", "on", *chief, check=False).returncode != 0


def test_status_and_resume_tell_about_a_folder_outside_and_a_question_on_screen(env, tmp_path):
    work, elsewhere = tmp_path / "work", tmp_path / "elsewhere"
    elsewhere.mkdir()
    _, fake = team(env, tmp_path,
                   live("CoolChief", harness="claude-code", cwd=str(elsewhere)),  # Claude writes anywhere: no note
                   live("AceAlpha", harness="codex", cwd=str(elsewhere)),
                   live("BoldBeta", program="codex-cli", cwd=str(work)))

    def notes():
        rows = json.loads(board(env, "status", "demo", "--json").stdout)["members"]
        return {row["agent"]: [flag for flag in row["flags"] if flag["code"] == "folder_elsewhere"] for row in rows}

    found = notes()
    assert [flag["cwd"] for flag in found["AceAlpha"]] == [str(elsewhere)]
    assert found["CoolChief"] == [] and found["BoldBeta"] == []
    text = board(env, "status", "demo").stdout
    assert "· works in %s, outside the board folder" % elsewhere in text and "AGENTSTACK_CODEX_ADD_DIRS" in text

    # A folder ORRERY adds for its Codex children counts as writable, from the environment or from env.sh.
    env["AGENTSTACK_CODEX_ADD_DIRS"] = "%s:%s" % (tmp_path / "nothing-here", work)
    assert notes()["AceAlpha"] == []
    del env["AGENTSTACK_CODEX_ADD_DIRS"]
    settings = Path(env["HOME"]) / ".agentstack" / "env.sh"
    settings.parent.mkdir(parents=True)
    settings.write_text("export AGENTSTACK_PROJECT_KEY='%s'\nexport AGENTSTACK_CODEX_ADD_DIRS='%s'\n" % (tmp_path / "p", work))
    env["AGENTSTACK_CODEX_ADD_DIRS"] = ""  # a shell started before env.sh changed keeps the old value: env.sh wins
    assert notes()["AceAlpha"] == []
    fake.rows["AceAlpha"]["harness"] = "dsh"  # dsh's shell writes only its own folder: added folders do not help
    assert [flag["harness"] for flag in notes()["AceAlpha"]] == ["dsh"]
    settings.unlink()
    fake.rows["AceAlpha"]["harness"] = "codex"

    # After a reboot: resume names the member waiting at a question and the Codex members that may stop at one.
    for agent in ("CoolChief", "AceAlpha", "BoldBeta"):
        fake.rows[agent].update(running=False, category="gone", act_state=None, resume_capability="ready")
    fake.after_resume["AceAlpha"] = {"act_state": "ask"}
    result = board(env, "resume", "demo")
    assert "question   AceAlpha: waits at a question on its screen" in result.stdout
    assert "note: BoldBeta may still stop at Codex's folder-trust question" in result.stdout
    assert "note       AceAlpha: works in %s" % elsewhere in result.stdout
    assert "CoolChief may" not in result.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="serve --autostart writes a macOS LaunchAgent")
def test_serve_autostart_writes_and_removes_a_launch_agent(env, tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    calls = tmp_path / "launchctl.log"
    launchctl = tools / "launchctl"
    launchctl.write_text("#!/bin/sh\necho \"$@\" >> '%s'\n" % calls)
    launchctl.chmod(0o755)
    env["PATH"] = "%s:%s" % (tools, env["PATH"])
    import socket
    with socket.socket() as spare:
        spare.bind(("127.0.0.1", 0))
        port = spare.getsockname()[1]
    agent = Path(env["HOME"]) / "Library" / "LaunchAgents" / "local.orrery-board.viewer.plist"

    result = board(env, "serve", "--port", str(port), "--with", "DeftGalileo", "--autostart")
    assert "autostart set" in result.stdout and "orrery-board serve --no-autostart" in result.stdout
    import plistlib
    data = plistlib.loads(agent.read_bytes())
    assert data["Label"] == "local.orrery-board.viewer" and data["RunAtLoad"] and data["KeepAlive"]
    copy = Path(env["HOME"]) / "Library" / "Application Support" / "orrery-board" / "autostart"
    # The LaunchAgent runs its own copy: macOS keeps a LaunchAgent from reading a checkout under ~/Documents.
    assert data["ProgramArguments"][1:] == [str(copy / "bin" / "orrery-board"), "serve", "--port", str(port),
                                            "--with", "DeftGalileo"]
    assert (copy / "viewer" / "index.html").read_bytes() == (ROOT / "viewer" / "index.html").read_bytes()
    assert "run this command again" in result.stdout
    lines = calls.read_text().splitlines()
    assert lines[0] == "bootout gui/%d/local.orrery-board.viewer" % os.getuid()
    assert lines[1] == "bootstrap gui/%d %s" % (os.getuid(), agent)

    result = board(env, "serve", "--no-autostart")
    assert "autostart removed" in result.stdout and not agent.exists() and not copy.exists()
    assert "was not set" in board(env, "serve", "--no-autostart").stdout

    with socket.socket() as busy:  # another viewer holds the port: nothing is written
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        result = board(env, "serve", "--port", str(busy.getsockname()[1]), "--autostart", check=False)
    assert result.returncode != 0 and "is in use" in result.stderr and not agent.exists()
    assert board(env, "serve", "--autostart", "--no-autostart", check=False).returncode != 0


def test_viewer_board_list_keeps_going_past_a_board_it_cannot_read(env, tmp_path):
    readable, hidden = tmp_path / "work", tmp_path / "hidden"
    for folder, name in ((readable, "demo"), (hidden, "locked")):
        folder.mkdir()
        board(env, "init", name, "--dir", str(folder), "--goal", "ship it", "--coordinator", "CoolChief", "--no-annotate")
    (hidden / ".orrery-board").chmod(0)  # as a LaunchAgent finds a board under ~/Documents
    try:
        script = ("import importlib.machinery as m, importlib.util as u, json\n"
                  "l = m.SourceFileLoader('board', %r); s = u.spec_from_loader('board', l); b = u.module_from_spec(s)\n"
                  "l.exec_module(b); print(json.dumps(b.board_list()))" % str(CLI))
        found = json.loads(subprocess.run([PYTHON, "-c", script], env=env, capture_output=True, text=True,
                                          check=True, timeout=30).stdout)
    finally:
        (hidden / ".orrery-board").chmod(0o755)
    by_name = {entry["name"]: entry for entry in found}
    assert by_name["demo"]["goal"] == "ship it"
    assert by_name["locked"]["error"].startswith("cannot read its files")


# ── 2026-12-21 review, round 1 (HeartyMendel and SandyFeynman): what each fix keeps from coming back ──

def status_rows(env):
    return {row["agent"]: row for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}


def codes(row):
    return [flag["code"] for flag in row["flags"]]


def on_since(work, agent, minutes):
    """Put back when the member's unnamed run went on the roster, as a test puts back when its log was written."""
    path = work / ".orrery-board" / "demo" / "members.json"
    members = json.loads(path.read_text())
    members["members"][agent]["running_since"] = datetime.datetime.fromtimestamp(time.time() - minutes * 60).astimezone().isoformat(timespec="seconds")
    path.write_text(json.dumps(members))


def test_a_damaged_board_file_stops_with_its_name_and_the_other_boards_stay_listed(env, tmp_path):
    work, _fake = team(env, tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    board(env, "init", "other", "--dir", str(other), "--goal", "g", "--no-annotate")
    (work / ".orrery-board" / "demo" / "board.json").write_text('{"name": "demo",', encoding="utf-8")
    listed = board(env, "list").stdout
    assert "other" in listed and "cannot read" in listed
    result = board(env, "status", "demo", check=False)
    assert result.returncode != 0 and "not valid JSON" in result.stderr and "Traceback" not in result.stderr


def test_inits_at_the_same_time_keep_every_board_in_the_registry(env, tmp_path):
    folders = []
    for number in range(6):
        folder = tmp_path / ("w%d" % number)
        folder.mkdir()
        folders.append(folder)
    started = [subprocess.Popen([PYTHON, str(CLI), "init", "b%d" % number, "--dir", str(folder), "--goal", "g", "--no-annotate"],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for number, folder in enumerate(folders)]
    assert all(process.wait(timeout=60) == 0 for process in started)
    registry = json.loads((Path(env["ORRERY_BOARD_HOME"]) / "boards.json").read_text())
    assert sorted(registry) == ["b%d" % number for number in range(6)]


def test_init_takes_over_a_plan_kept_in_git_instead_of_starting_a_new_one(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    folder = work / ".orrery-board" / "demo"
    plan, history = json.loads((folder / "plan.json").read_text()), (folder / "plan-history.jsonl").read_text()
    for name in ("board.json", "members.json"):  # what the project's git does not keep
        (folder / name).unlink()
    (Path(env["ORRERY_BOARD_HOME"]) / "boards.json").unlink()
    result = board(env, "init", "demo", "--dir", str(work), "--goal", "another", "--coordinator", "CoolChief", "--no-annotate")
    assert "took over the plan kept in the folder: v%d" % plan["version"] in result.stdout
    kept = json.loads((folder / "plan.json").read_text())
    assert kept["version"] == plan["version"] and [task["id"] for task in kept["tasks"]] == ["a"]
    assert (folder / "plan-history.jsonl").read_text() == history and "goal stays" in result.stderr


def test_a_board_folder_this_process_may_only_read_still_reads(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.messages = post_rows(801, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] hello", "hi", 5)
    folder = work / ".orrery-board" / "demo"
    board(env, "status", "demo")  # its caches are written once, while it can
    (folder / ".lock").unlink()
    files = [path for path in folder.rglob("*") if path.is_file()]
    folders = [path for path in folder.rglob("*") if path.is_dir()] + [folder]
    for path in files:
        path.chmod(0o444)
    for path in folders:
        path.chmod(0o555)
    try:
        assert board(env, "status", "demo", check=False).returncode == 0
        result = board(env, "posts", "demo", check=False)
        assert result.returncode == 0 and "#801" in result.stdout
    finally:
        for path in folders:
            path.chmod(0o755)
        for path in files:
            path.chmod(0o644)


def test_a_member_mail_retired_while_it_runs_is_left_out_and_flagged(env, tmp_path):
    team(env, tmp_path, live("CoolChief"), live("AceAlpha"), live("BoldBeta", retired_but_alive=True))
    message = members(env, "--from", "CoolChief", "--to", "all")
    assert "BoldBeta" not in message["to"] + message["bcc"]
    assert codes(status_rows(env)["BoldBeta"]) == ["retired_alive"]


def test_a_post_that_leaves_out_a_retired_member_is_not_reported_as_missed(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha"),
                       live("BoldBeta", running=False, category="retired", retired=True, act_state=None))
    fake.messages = post_rows(901, "AceAlpha", {"CoolChief": "to"}, "[demo] note", "x", -1)  # after the board began
    rows = status_rows(env)
    assert "post_missed" not in codes(rows["AceAlpha"]) and codes(rows["BoldBeta"]) == ["retired"]


def test_pause_without_from_takes_the_agent_running_it_from_its_environment(env, tmp_path):
    _work, fake = team(env, tmp_path)
    for agent in ("AceAlpha", "BoldBeta", "CoolChief"):
        board(env, "set", "demo", agent, "--desired", "paused")
    result = board(dict(env, AGENT_NAME="CoolChief"), "pause", "demo")
    assert "kept       CoolChief" in result.stdout and sorted(fake.posted("/api/exit")) == ["AceAlpha", "BoldBeta"]


def test_members_without_from_leaves_the_poster_out_and_names_each_member_once(env, tmp_path):
    team(env, tmp_path)
    message = json.loads(board(dict(env, AGENT_NAME="CoolChief"), "members", "demo", "--to", "AceAlpha,AceAlpha,CoolChief").stdout)
    assert message["to"] == ["AceAlpha"] and message["bcc"] == ["BoldBeta"]


@pytest.mark.parametrize("text, at", [
    ("2026-12-23 07:30 JST", 1797978600), ("2026-12-22 22:30 UTC", 1797978600), ("2026-12-23T07:30:00+09:00", 1797978600), ("2026-12-22 22:30Z", 1797978600),
    ("Dec 23rd, 2026 7:30 AM", "local 7:30"), ("December 23, 2026, 7:30 pm", "local 19:30"), ("Dec 23rd 2026 12:05 AM", "local 0:05"),
    ("Mon 09:00", None), ("7:30 AM", None), ("2026-13-45 07:30 JST", None), ("Foo 3rd, 2026 7:30 AM", None), ("", None), (None, None)])
def test_when_a_usage_limit_is_reset_is_read_as_the_dashboard_quotes_it(text, at):
    b = cli_module()
    row = {"act_state": "stalled", "stall_reason_code": "usage_limit", "stall_reset": text, "stall_at": 1797900000}
    if isinstance(at, str):
        hour, minute = map(int, at.split()[1].split(":"))
        at = time.mktime((2026, 12, 23, hour, minute, 0, 0, 0, -1))
    assert b.limit_reset(row) == at
    if at is not None:
        assert b.limit_over(row, at + b.LIMIT_SETTLE - 1) is None and b.limit_over(row, at + b.LIMIT_SETTLE) == at
        assert b.limit_over(dict(row, stall_at=at + 60), at + 9999) is None  # it stopped after that: another limit
    assert b.limit_reset(dict(row, act_state="wait")) is None and b.limit_reset(dict(row, stall_reason_code="api_error")) is None and b.limit_reset(None) is None


def limits(seen, five=100, week=100, fable=50, whole=None, **more):
    bucket = lambda name, left: dict({"id": name, "label": name, "value_status": "current", "observed_at": seen, "remaining_percent": left, "used_percent": 100 - left}, **more)
    return {"providers": [{"provider": "claude", "observed_at": whole, "buckets": [bucket("five_hour", five), bucket("seven_day", week), bucket("model-fable", fable)]}]}


@pytest.mark.parametrize("model, data, gone", [
    ("Opus 5.5", limits(2000), True), ("Opus 5.5", limits(2000, fable=0), True), ("Fable 5.2", limits(2000, fable=0), False), ("Fable 5.2", limits(2000), True),
    ("Opus 5.5", limits(2000, week=0), False), ("Opus 5.5", limits(2000, five=2), False), ("Opus 5.5", limits(1050), False), ("Opus 5.5", limits(None), False),
    ("Opus 5.5", limits(2000, value_status="stale"), False), ("Opus 5.5", limits(2000, remaining_percent=None, used_percent=None), False),
    ("", limits(2000, fable=0), False), ("", limits(2000), True), ("claude-opus-5-5", limits(2000, fable=0), True), ("claude-fable-5-2", limits(2000, fable=0), False),
    ("Opus 5.5", limits(None, whole=2000), True), ("Opus 5.5", limits(None, whole=1010), False), ("Opus 5.5", {"providers": []}, False), ("Opus 5.5", None, False), ("Opus 5.5", {"providers": [None, {"provider": "claude", "buckets": [None]}]}, False)])
def test_a_limit_reset_before_its_time_shows_in_what_is_left_of_it(model, data, gone):
    row = {"act_state": "stalled", "stall_reason_code": "usage_limit", "stall_at": 1000, "program": "claude-code", "model": model}
    assert cli_module().limit_gone(row, data) is gone


def test_old_quota_cannot_end_or_extend_a_stop():
    b = cli_module()
    item = dict(program="codex", act_state="stalled", stall_reason_code="usage_limit", stall_at=1000)
    for answer, provider, reading in [(True, "ok", "current"), (False, "stale", "current"),
                                      (False, "unavailable", "current"), (False, "ok", "previous"),
                                      (False, "ok", "unknown"), (False, "ok", "stale"), (False, "ok", "current")]:
        fresh = not answer and provider == "ok" and reading == "current"
        bucket = dict(id="weekly", remaining_percent=90, resets_at=9000, value_status=reading)
        data = dict(stale=answer, providers=[dict(provider="codex", observed_at=1200, status=provider, buckets=[bucket])])
        assert b.limit_gone(item, data) is fresh
        bucket["remaining_percent"] = 0
        assert b.limit_until(item, data, now=1500) == (9000 if fresh else None)
        quota, = b.board_quotas({"members": {"Ace": {"desired": "active"}}}, {"Ace": item}, data)
        assert quota["unknown"] == ([] if fresh else ["weekly"])


def test_early_return_needs_a_new_window_for_the_limit_that_stopped_the_member():
    b = cli_module()
    row = dict(program="claude-code", model="Opus 5.5", act_state="stalled", stall_reason_code="usage_limit",
               stall_reset="2026-12-27 14:00 JST")
    reset = b.limit_reset(row)
    row["stall_at"] = reset - 12 * 3600 - 420  # 01:53, too far from the reset for a five-hour stop
    data = limits(row["stall_at"] + 3000, five=98, week=4)
    five, week, _ = data["providers"][0]["buckets"]
    five["resets_at"] = reset + 3600  # even a different, later short window cannot release a weekly stop
    for old in (reset, reset - 600, None, reset + 27):
        week["resets_at"] = old
        assert not b.limit_gone(row, data)
    # A week begun anew, four days early. The short window ends sooner.
    row["stall_at"] = reset - 4 * 86400
    five["resets_at"] = row["stall_at"] + 18000
    week.update(resets_at=row["stall_at"] + 7 * 86400, remaining_percent=99, used_percent=1)
    assert b.limit_gone(row, data)
    five.update(remaining_percent=2, used_percent=98)
    assert not b.limit_gone(row, data)


def test_a_ticket_empties_the_quoted_week_and_leaves_its_reset():
    """As the dashboard read it on 12-23 at 13:50 (review 26). The team had stopped at 13:22 till 12-27 14:00. After the ticket
    the week had 100 % left, and its reset was still 12-27 14:00, till that day came."""
    b = cli_module()
    row = dict(program="claude-code", model="Opus 5.5", act_state="stalled", stall_reason_code="usage_limit", stall_reset="2026-12-27 14:00 JST")
    reset = b.limit_reset(row)
    row["stall_at"] = first = reset - 4 * 86400 - 2280
    data = limits(first + 1680, resets_at=reset)
    week = data["providers"][0]["buckets"][1]
    for left, gone in ((100, True), (94, True), (10, False), (4, False)):
        week.update(remaining_percent=left, used_percent=100 - left)
        assert b.limit_gone(row, data) is gone, left
    for ends, gone in ((None, True), (reset - 86400, False)):  # no window runs, nothing used since; or another limit's window
        week.update(remaining_percent=100, used_percent=0, resets_at=ends)
        assert b.limit_gone(row, data) is gone, ends
    # The same week, used up again on the 27th: the word of the 23rd had been right, and a second ticket is one as well.
    row["stall_at"] = reset - 43620
    data = limits(reset - 40000, resets_at=reset)
    for at, gone in ((first + 1980, True), (row["stall_at"] - 60, False), (None, False)):
        row["limit_notice"] = dict(provider="claude", reset=reset, stamp=first, at=at, windows={"seven_day": reset})
        assert b.limit_gone(row, data) is gone, at


def test_a_short_limit_goes_by_its_length_and_a_reset_read_a_second_late_is_the_same_window():
    b = cli_module()
    item = dict(program="codex", act_state="stalled", stall_reason_code="usage_limit", stall_reset="Dec 27th, 2026 7:46 AM")
    reset = b.limit_reset(item)
    item["stall_at"] = reset - 3 * 86400
    short = dict(id="codex-300m", window_seconds=18000, used_percent=10, value_status="current", resets_at=item["stall_at"] + 18000)
    week = dict(id="codex-10080m", window_seconds=604800, used_percent=1, value_status="current", resets_at=reset + 4 * 86400)
    data = dict(providers=[dict(provider="codex", observed_at=item["stall_at"] + 7200, buckets=[short, week])])
    assert b.limit_gone(item, data)
    week.update(used_percent=96, resets_at=reset + 61)
    assert not b.limit_gone(item, data)


def test_a_stop_just_after_the_minute_it_quotes_goes_by_what_is_left(monkeypatch):
    b = cli_module()
    row = dict(program="claude-code", model="Opus", act_state="stalled", stall_reason_code="usage_limit", stall_reset="2026-12-27 07:46 JST")
    reset = b.limit_reset(row)
    row["stall_at"] = reset + 20  # the limit was reset at 07:46:35
    data = {}
    monkeypatch.setattr(b, "read_quotas", lambda: data)
    monkeypatch.setattr(b.time, "time", lambda: reset + 700)
    for given, over in ((limits(reset + 600, week=2, resets_at=reset + 35), None), (limits(reset + 600, resets_at=reset + 604835), reset + 20)):
        data.clear()
        data.update(given)
        b.QUOTAS_KEPT.update(at=None)
        b.limits_back({"Ace": row}, {"members": {"Ace": {"desired": "active"}}})
        assert b.limit_over(row) == over


def test_the_quoted_reset_keeps_its_grace_even_with_room_in_the_new_window(monkeypatch):
    b = cli_module()
    row = dict(program="claude-code", model="Opus", act_state="stalled", stall_reason_code="usage_limit",
               stall_reset="2026-12-27 14:00 JST")
    reset = b.limit_reset(row)
    row["stall_at"] = reset - 600
    data = limits(reset, resets_at=reset + 3600)
    members = {"members": {"Ace": {"desired": "active"}}}
    monkeypatch.setattr(b, "read_quotas", lambda: data)
    monkeypatch.setattr(b.time, "time", lambda: reset + 12)
    b.limits_back({"Ace": row}, members)
    assert b.limit_over(row) is None
    assert b.limit_over(row, reset + b.LIMIT_SETTLE) == reset


def test_codex_needs_an_advanced_reset_but_an_undated_dsh_stop_can_use_fresh_room():
    b = cli_module()
    item = dict(program="codex", act_state="stalled", stall_reason_code="usage_limit", stall_reset="Dec 27th, 2026 7:46 AM")
    reset = b.limit_reset(item)
    assert reset == time.mktime((2026, 12, 27, 7, 46, 0, 0, 0, -1))
    item["stall_at"] = reset - 3000
    bucket = dict(id="weekly", resets_at=reset, used_percent=96, value_status="current")
    short = dict(bucket, id="5h", resets_at=reset + 3600)
    row = dict(provider="codex", observed_at=reset - 2000, buckets=[bucket, short])
    data = dict(providers=[row])
    assert not b.limit_gone(item, data)
    bucket["resets_at"] = reset + 604800
    assert b.limit_gone(item, data)
    short["resets_at"] = reset
    assert not b.limit_gone(item, data)
    item.update(program="dsh", provider="opencode-go", stall_reset=None)
    row.update(provider="opencode-go")
    assert b.limit_gone(item, data)
    row["observed_at"] = item["stall_at"] + 60
    assert not b.limit_gone(item, data)


def test_a_member_whose_limit_was_reset_by_hand_is_woken(env, tmp_path):
    """12-23, 13:50: the owner used a reset ticket; the reset quoted when the team stopped was four days away."""
    stopped = dict(act_state="stalled", stall_reason_code="usage_limit", stall_reason="the last turn stopped at the usage limit", stall_at=time.time() - 1700,
                   stall_reset="2099-12-27 14:00 JST", program="claude-code", model="Opus 5.5")
    _work, fake = team(env, tmp_path, live("CoolChief"), live("BoldBeta", act_state="ask", program="claude-code", last_active=time.time() - 1500), live("AceAlpha", **stopped))
    assert codes(status_rows(env)["AceAlpha"]) == ["stalled"]  # nothing is known of the limits
    fake.quotas = limits(time.time() - 60, week=0)
    assert codes(status_rows(env)["AceAlpha"]) == ["stalled"]
    fake.quotas = limits(time.time() - 60)
    assert codes(status_rows(env)["AceAlpha"]) == ["limit_over"]
    shown = board(env, "status", "demo").stdout
    assert "stopped at a usage limit that has room again" in shown and "likely the question about its usage limit" in shown
    items = {item["agent"]: item for item in json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--json").stdout)["items"]}
    assert items["AceAlpha"]["kind"] == "wake" and "has room again: go on" in items["AceAlpha"]["action"] and "press Enter there" in items["BoldBeta"]["action"]
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    assert codes(status_rows(env)["AceAlpha"]) == ["stalled"]
    fake.rows["AceAlpha"] = live("AceAlpha")  # nobody stands at a limit: the question is another one, and the limits are not asked for
    assert "usage limit" not in board(env, "status", "demo").stdout


def test_a_member_whose_limit_is_over_is_woken_and_no_longer_the_owners(env, tmp_path):
    """On 12-23 two coordinators stood still after their limit was reset, until somebody sent them a word."""
    row = lambda ago: live("AceAlpha", act_state="stalled", stall_reason_code="usage_limit", stall_reason="the last turn stopped at the usage limit", stall_at=time.time() - 9000,
                           stall_reset=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(time.time() - ago)))
    _work, fake = team(env, tmp_path, live("CoolChief"), live("BoldBeta"), row(600))
    assert codes(status_rows(env)["AceAlpha"]) == ["limit_over"]
    assert "stopped at a usage limit that was reset at" in board(env, "status", "demo").stdout
    [item] = [item for item in json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--json").stdout)["items"] if item["agent"] == "AceAlpha"]
    assert (item["code"], item["kind"]) == ("limit_over", "wake") and "go on where you stopped" in item["action"] and item["key"].startswith("AceAlpha:limit_over:")
    fake.rows["AceAlpha"] = row(-3600)
    assert codes(status_rows(env)["AceAlpha"]) == ["stalled"]
    fake.rows["AceAlpha"] = row(600)
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")  # put to rest: nobody asks it to go on
    assert codes(status_rows(env)["AceAlpha"]) == ["stalled"]


def test_a_stalled_member_is_flagged_and_counts_as_idle_for_pause(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("BoldBeta"),
                       live("AceAlpha", act_state="stalled", stall_reason_code="usage_limit",
                            stall_reason="The weekly limit was reached.", stall_reset="Mon 09:00",
                            provider_stall={"kind": "model_capacity", "error": "busy"}))
    assert codes(status_rows(env)["AceAlpha"]) == ["stalled", "provider_stall"]
    shown = board(env, "status", "demo").stdout
    assert "stalled: The weekly limit was reached. (the limit resets Mon 09:00)" in shown and "model capacity: busy" in shown
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    board(env, "pause", "demo", "--from", "CoolChief", check=False)  # BoldBeta has not marked itself paused
    assert fake.posted("/api/exit") == ["AceAlpha"]


def test_a_row_whose_running_is_unknown_is_neither_running_nor_stopped(env, tmp_path):
    team(env, tmp_path, live("CoolChief"), live("AceAlpha", running=None), live("BoldBeta"))
    assert codes(status_rows(env)["AceAlpha"]) == ["state_unknown"]


def test_launch_checks_what_set_would_refuse_before_it_starts_anything(env, tmp_path):
    team(env, tmp_path)
    log, marker = tmp_path / "run.log", tmp_path / "ran"
    for wrong in (("--for", "nosuch"), ("--log-every", "90s")):
        result = board(env, "launch", "demo", "AceAlpha", "--log", str(log), *wrong, "--", "/usr/bin/touch", str(marker),
                       check=False)
        assert result.returncode != 0 and ("nothing was started" in result.stderr or "takes minutes" in result.stderr)
    time.sleep(0.5)
    assert not marker.exists() and not log.exists()


def test_a_closed_board_refuses_launch_and_acks(env, tmp_path):
    team(env, tmp_path)
    board(env, "close", "demo", "--why", "done", "--from", "CoolChief")
    marker = tmp_path / "ran"
    assert board(env, "launch", "demo", "AceAlpha", "--log", str(tmp_path / "x.log"), "--", "/usr/bin/touch", str(marker),
                 check=False).returncode != 0
    assert board(env, "rounds", "demo", "--ack", "AceAlpha", "812", "--from", "CoolChief", check=False).returncode != 0
    time.sleep(0.5)
    assert not marker.exists()


def test_resume_with_an_empty_only_resumes_nobody_and_a_name_twice_once(env, tmp_path):
    stopped = dict(running=False, category="retired", act_state=None, resume_capability="ready")
    _work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha", **stopped), live("BoldBeta", **stopped))
    result = board(env, "resume", "demo", "--only", " , ", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and fake.posted("/api/jump") == []
    board(env, "resume", "demo", "--only", "AceAlpha,AceAlpha", "--from", "CoolChief")
    assert fake.posted("/api/jump") == ["AceAlpha"]


def test_the_rounds_do_not_stop_while_what_is_left_cannot_be_seen(env, tmp_path):
    _work, fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    board(env, "plan", "demo", "task", "a", "--status", "done", "--from", "AceAlpha")
    fake.edge_down = True  # the board's posts cannot be read
    result = board(env, "rounds", "demo", "--stop", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "cannot be checked" in result.stderr
    assert board(env, "rounds", "demo", "--stop", "--force", "--from", "CoolChief").returncode == 0


def test_members_and_restart_say_when_the_dashboard_could_not_be_asked(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    board(env, "init", "demo", "--dir", str(work), "--goal", "g", "--coordinator", "CoolChief", "--no-annotate")
    board(env, "add", "demo", "AceAlpha", "--role", "worker", "--no-annotate")  # port 9: nothing answers
    assert "warning: dashboard unreachable" in board(env, "members", "demo", "--from", "CoolChief", "--to", "AceAlpha").stderr
    result = board(env, "restart", "demo", "AceAlpha", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "dashboard unreachable" in result.stderr and "not running" not in result.stderr


def test_a_board_keeps_to_the_mail_instance_it_is_on(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    board(env, "members", "demo", "--from", "CoolChief", "--to", "AceAlpha")
    folder = work / ".orrery-board" / "demo"
    assert json.loads((folder / "board.json").read_text())["mail_instance_id"] == "instance-a"
    fake.instance = "instance-b"
    result = board(env, "members", "demo", "--from", "CoolChief", "--to", "AceAlpha", check=False)
    assert result.returncode != 0 and "belongs to ORRERY Mail instance instance-a" in result.stderr
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    assert board(env, "pause", "demo", "--from", "CoolChief", check=False).returncode != 0 and fake.posted("/api/exit") == []
    assert board(env, "rebind", "demo", "--from", "AceAlpha", check=False).returncode != 0  # coordinator or owner only
    board(env, "rebind", "demo", "--from", "CoolChief")
    assert json.loads((folder / "board.json").read_text())["mail_instance_id"] == "instance-b"
    assert board(env, "members", "demo", "--from", "CoolChief", "--to", "AceAlpha").returncode == 0


def viewer(env):
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    url = server.stdout.readline().split()[-1].rstrip("/")

    def fetch(path):
        try:
            with urllib.request.urlopen(url + path, timeout=20) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")
    return server, fetch


def test_the_viewer_shows_the_flags_status_shows_each_with_its_words(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.messages = post_rows(951, "AceAlpha", {"CoolChief": "to"}, "[demo] note", "x", -1)  # BoldBeta left out
    server, fetch = viewer(env)
    try:
        status, data = fetch("/api/board?name=demo")
        flags = {member["agent"]: member["flags"] for member in data["members"]}
        assert status == 200 and "post_missed" in [flag["code"] for flag in flags["AceAlpha"]]
        assert all(flag.get("text") for found in flags.values() for flag in found)
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_the_viewer_opens_a_board_with_its_kept_posts_while_the_dashboard_is_down(env, tmp_path):
    _work, fake = team(env, tmp_path)
    fake.messages = post_rows(961, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] hello", "hi", 1)
    board(env, "posts", "demo")  # the board keeps what it saw in posts.json
    server, fetch = viewer(dict(env, ORRERY_BOARD_DASHBOARD="http://127.0.0.1:9"))
    try:
        status, data = fetch("/api/posts?name=demo")
        assert status == 200 and data["stale"] and [post["id"] for post in data["posts"]] == [961]
        assert fetch("/api/board?name=demo")[0] == 200
    finally:
        server.terminate()
        server.wait(timeout=10)


# ── round 1, second look (HeartyMendel's REVIEW-r1 and SandyFeynman's): what each fix of a fix keeps ──

class SilentDashboard:
    """A dashboard that never answers: each connection is held a moment and closed (the viewer's fetches overlap)."""

    def __init__(self, delay=1.0):
        import socket
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.url = "http://127.0.0.1:%d" % self.sock.getsockname()[1]

        def serve():
            while True:
                try:
                    connection, _ = self.sock.accept()
                except OSError:
                    return
                threading.Timer(delay, connection.close).start()
        threading.Thread(target=serve, daemon=True).start()


def test_a_bound_board_stops_on_a_project_scope_dashboard_and_acts_only_when_the_dashboard_says_which(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    board(env, "rounds", "demo", "--from", "CoolChief")  # records the instance, and a round
    fake.instance = None  # a project-scope Mail names no instance
    result = board(env, "members", "demo", "--from", "CoolChief", "--to", "AceAlpha", check=False)
    assert result.returncode != 0 and "names no instance" in result.stderr
    fake.instance, fake.version_down = "instance-a", True  # /api/version fails while /api/agents answers
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    result = board(env, "pause", "demo", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "did not say which ORRERY Mail" in result.stderr and fake.posted("/api/exit") == []
    fake.instance, fake.version_down = "instance-b", False
    board(env, "rebind", "demo", "--from", "CoolChief")
    rounds = json.loads((work / ".orrery-board" / "demo" / "rounds.json").read_text())
    assert "last" not in rounds and "seen" not in rounds and "every" in rounds  # what it saw of the old Mail goes


def test_the_viewer_keeps_another_mails_posts_out_of_a_board(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    fake.messages = post_rows(501, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] a", "x", 1)
    server, fetch = viewer(env)
    try:
        assert fetch("/api/posts?name=demo")[0] == 200
        fake.instance = "instance-b"
        fake.messages += post_rows(999, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] b", "y", 0)
        status, data = fetch("/api/posts?name=demo")
        assert status != 200 and "belongs to ORRERY Mail instance instance-a" in data.get("error", "")
        assert fetch("/api/board?name=demo")[0] != 200
        kept = json.loads((work / ".orrery-board" / "demo" / "posts.json").read_text())["posts"]
        assert "999" not in kept
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_the_viewer_gives_kept_posts_to_requests_that_wait_on_one_failing_fetch(env, tmp_path):
    _work, fake = team(env, tmp_path)
    fake.messages = post_rows(971, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] hello", "hi", 1)
    board(env, "posts", "demo")  # kept in posts.json
    silent = SilentDashboard(1.0)
    server, fetch = viewer(dict(env, ORRERY_BOARD_DASHBOARD=silent.url))
    try:
        results = []
        threads = [threading.Thread(target=lambda: results.append(fetch("/api/posts?name=demo"))) for _ in range(2)]
        threads[0].start()
        time.sleep(0.2)
        threads[1].start()
        for thread in threads:
            thread.join()
        assert [status for status, _ in results] == [200, 200]
        assert all(data and data["stale"] and [post["id"] for post in data["posts"]] == [971] for _, data in results)
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_members_the_dashboard_cannot_tell_about_keep_the_board_from_finished(env, tmp_path):
    team(env, tmp_path, live("CoolChief", running=None), live("AceAlpha", running=None), live("BoldBeta", running=None))
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    board(env, "plan", "demo", "task", "a", "--status", "done", "--from", "AceAlpha")
    for agent in ("CoolChief", "AceAlpha", "BoldBeta"):
        board(env, "set", "demo", agent, "--status", "standby")
    assert "finished:" not in board(env, "status", "demo").stdout
    assert board(env, "rounds", "demo", "--stop", "--from", "CoolChief", check=False).returncode != 0


def test_pause_does_not_take_a_member_missing_from_the_dashboard_for_stopped(env, tmp_path):
    team(env, tmp_path, live("CoolChief"), live("BoldBeta"))  # AceAlpha is not listed
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    for extra in ((), ("--dry-run",)):
        result = board(env, "pause", "demo", "--from", "CoolChief", *extra, check=False)
        assert result.returncode != 0 and "missing    AceAlpha" in result.stdout


def test_restart_brings_back_a_member_that_stopped_by_itself_while_it_waited(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha", act_state="work", parent_agent="CoolChief"),
                       live("BoldBeta"))
    process = subprocess.Popen([PYTHON, str(CLI), "restart", "demo", "AceAlpha", "--from", "CoolChief", "--when-idle",
                                "--timeout", "30"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.0)
    fake.rows["AceAlpha"].update(running=False, category="retired", act_state=None, resume_capability="ready")
    out, err = process.communicate(timeout=60)
    assert process.returncode == 0, err
    assert "stopped by itself" in out and fake.posted("/api/exit") == [] and fake.posted("/api/jump") == ["AceAlpha"]


def test_a_post_that_could_not_reach_a_retired_member_lists_it_apart(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha"),
                       live("BoldBeta", running=False, category="retired", retired=True, act_state=None))
    fake.messages = post_rows(902, "AceAlpha", {"CoolChief": "to"}, "[demo] note", "x", -1)
    post = json.loads(board(env, "posts", "demo", "--json").stdout)[0]
    assert post["missing"] == [] and post["retired"] == ["BoldBeta"]


def test_a_damaged_rounds_file_starts_again_and_a_board_file_that_is_no_object_is_reported(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    (folder / "rounds.json").write_text("{broken", encoding="utf-8")
    result = board(env, "rounds", "demo", "--stop", "--force", "--from", "CoolChief")
    assert "starts again" in result.stderr and json.loads((folder / "rounds.json").read_text())["stopped"] is True
    (folder / "board.json").write_text("[]", encoding="utf-8")
    listed = board(env, "list")
    assert "cannot read" in listed.stdout and "Traceback" not in listed.stderr


def test_outside_names_the_file_it_cannot_read(env, tmp_path):
    work, _fake = team(env, tmp_path)
    path = work / ".orrery-board" / "demo" / "outside.json"
    path.write_text("{}", encoding="utf-8")
    path.chmod(0)
    try:
        result = board(env, "outside", "demo", check=False)
        assert result.returncode != 0 and "cannot use the board's files" in result.stderr and "Traceback" not in result.stderr
    finally:
        path.chmod(0o644)


def test_resume_from_the_owner_does_not_tell_it_to_post_as_owner(env, tmp_path):
    stopped = dict(running=False, category="retired", act_state=None, resume_capability="ready")
    team(env, tmp_path, live("CoolChief"), live("AceAlpha", **stopped), live("BoldBeta"))
    shown = board(env, "resume", "demo", "--only", "AceAlpha", "--from", "owner").stdout
    assert "--from owner" not in shown and "--from <you>" in shown


def test_launch_starts_nothing_when_the_roster_cannot_be_written(env, tmp_path):
    work, _fake = team(env, tmp_path)
    lock, marker = work / ".orrery-board" / "demo" / ".lock", tmp_path / "ran"
    lock.touch()
    lock.chmod(0o444)
    try:
        result = board(env, "launch", "demo", "AceAlpha", "--log", str(tmp_path / "x.log"), "--", "/usr/bin/touch",
                       str(marker), check=False)
        assert result.returncode != 0 and "nothing was started" in result.stderr
        time.sleep(0.5)
        assert not marker.exists()
    finally:
        lock.chmod(0o644)


# ── round 1, SandyFeynman's REVIEW-r1: what each fix keeps ──

def roster_of(work):
    return json.loads((work / ".orrery-board" / "demo" / "members.json").read_text())["members"]


def test_pause_leaves_a_member_that_took_its_pause_back_meanwhile(env, tmp_path):
    work, fake = team(env, tmp_path)
    for agent in ("AceAlpha", "BoldBeta"):
        board(env, "set", "demo", agent, "--desired", "paused")

    def took_back(session):  # while AceAlpha is exited, BoldBeta takes its pause back
        if session == "AceAlpha":
            board(env, "set", "demo", "BoldBeta", "--desired", "active")
    fake.on_exit = took_back
    result = board(env, "pause", "demo", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "changed    BoldBeta" in result.stdout
    assert fake.posted("/api/exit") == ["AceAlpha"] and roster_of(work)["BoldBeta"]["desired"] == "active"


def test_pause_does_not_take_a_row_gone_after_the_exit_for_stopped(env, tmp_path):
    work, fake = team(env, tmp_path)
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    fake.on_exit = lambda session: fake.rows.pop(session)  # the row goes instead of turning stopped
    result = board(env, "pause", "demo", "--from", "CoolChief", "--timeout", "3", check=False)
    assert result.returncode != 0 and "not seen stopped" in result.stdout and "paused_at" not in roster_of(work)["AceAlpha"]


def test_init_does_not_rebuild_a_plan_from_its_history_or_versions_alone(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    folder = work / ".orrery-board" / "demo"
    for name in ("board.json", "members.json", "plan.json"):
        (folder / name).unlink()
    (Path(env["ORRERY_BOARD_HOME"]) / "boards.json").unlink()
    result = board(env, "init", "demo", "--dir", str(work), "--goal", "g", "--no-annotate", check=False)
    assert result.returncode != 0 and "Restore plan.json from git" in result.stderr and not (folder / "board.json").exists()
    (folder / "plan-history.jsonl").unlink()  # the kept versions alone
    result = board(env, "init", "demo", "--dir", str(work), "--goal", "g", "--no-annotate", check=False)
    assert result.returncode != 0 and kept_version(folder, 2)["tasks"][0]["id"] == "a"


def test_two_inits_of_the_same_board_at_once_make_it_once(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    started = [subprocess.Popen([PYTHON, str(CLI), "init", "demo", "--dir", str(work), "--goal", "g", "--no-annotate"],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
    codes = sorted(process.wait(timeout=60) for process in started)
    history = (work / ".orrery-board" / "demo" / "plan-history.jsonl").read_text().splitlines()
    assert codes == [0, 1] and len(history) == 1


def test_posts_kept_from_one_mail_are_not_served_for_another(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    fake.messages = post_rows(511, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] a", "x", 1)
    assert "#511" in board(env, "posts", "demo").stdout
    folder = work / ".orrery-board" / "demo"
    assert json.loads((folder / "posts.json").read_text())["instance"] == "instance-a"
    bound = json.loads((folder / "board.json").read_text())
    bound["mail_instance_id"] = "instance-b"  # moved by hand, its posts.json left behind
    (folder / "board.json").write_text(json.dumps(bound), encoding="utf-8")
    fake.instance, fake.messages = "instance-b", []
    assert "#511" not in board(env, "posts", "demo", check=False).stdout


def test_the_first_annotation_records_the_boards_mail(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    fake = FakeDashboard([live("CoolChief"), live("AceAlpha")])
    fake.instance = "instance-a"
    env["ORRERY_BOARD_DASHBOARD"] = fake.url
    board(env, "init", "demo", "--dir", str(work), "--goal", "g", "--coordinator", "CoolChief")  # annotates CoolChief
    assert json.loads((work / ".orrery-board" / "demo" / "board.json").read_text())["mail_instance_id"] == "instance-a"
    fake.instance = "instance-b"
    assert board(env, "add", "demo", "AceAlpha", "--role", "worker", check=False).returncode != 0
    assert fake.posted("/api/annotate") == ["CoolChief"]


def test_restart_does_not_exit_a_launch_that_replaced_the_one_it_chose(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("BoldBeta"),
                       live("AceAlpha", act_state="work", parent_agent="CoolChief", session_action_revision="A1"))
    process = subprocess.Popen([PYTHON, str(CLI), "restart", "demo", "AceAlpha", "--from", "CoolChief", "--when-idle",
                                "--timeout", "30"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.0)
    fake.rows["AceAlpha"].update(act_state="wait", session_action_revision="A2")
    _out, err = process.communicate(timeout=60)
    assert process.returncode != 0 and "another launch" in err and fake.posted("/api/exit") == []


def test_a_board_on_another_mail_refuses_before_it_records_anything(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    board(env, "status", "demo")
    fake.instance = "instance-b"
    result = board(env, "decide", "demo", "--quote", "go on", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and not (work / ".orrery-board" / "demo" / "decisions.jsonl").exists()
    assert board(env, "rounds", "demo", "--ack", "AceAlpha", "812", "--from", "CoolChief", check=False).returncode != 0
    assert not (work / ".orrery-board" / "demo" / "acks.json").exists()


def test_resume_leaves_a_member_whose_state_is_unknown(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha", running=None, resume_capability="ready"),
                       live("BoldBeta"))
    result = board(env, "resume", "demo", "--only", "AceAlpha", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "unknown    AceAlpha" in result.stdout and fake.posted("/api/jump") == []


def test_the_list_shows_a_board_finished_only_with_no_mail_outside_left(env, tmp_path):
    _work, fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    board(env, "plan", "demo", "task", "a", "--status", "done", "--from", "AceAlpha")
    for agent in ("CoolChief", "AceAlpha", "BoldBeta"):
        board(env, "set", "demo", agent, "--status", "standby")
    fake.messages = post_rows(931, "AceAlpha", {"BoldBeta": "to"}, "between us", "x", -1, topic=None)  # outside the board
    server, fetch = viewer(env)
    try:
        status, data = fetch("/api/boards")
        assert status == 200 and data["boards"][0]["finished"] is False
        board(env, "outside", "demo", "--ack", "931", "--from", "CoolChief")
        time.sleep(0.2)
        assert fetch("/api/boards")[1]["boards"][0]["finished"] is True
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_a_board_whose_files_have_the_wrong_shape_is_its_own_error_in_the_list(env, tmp_path):
    work, _fake = team(env, tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    board(env, "init", "other", "--dir", str(other), "--goal", "g", "--no-annotate")
    (work / ".orrery-board" / "demo" / "members.json").write_text("{}", encoding="utf-8")
    server, fetch = viewer(env)
    try:
        status, data = fetch("/api/boards")
        by_name = {item["name"]: item for item in data["boards"]}
        assert status == 200 and "error" in by_name["demo"] and "error" not in by_name["other"]
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_posts_fails_alike_with_and_without_json_when_one_number_is_not_found(env, tmp_path):
    _work, fake = team(env, tmp_path)
    fake.messages = post_rows(623, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] hi", "x", 1)
    for extra in ((), ("--json",)):
        result = board(env, "posts", "demo", "--id", "623", "899", *extra, check=False)
        assert result.returncode == 1 and "899" in result.stderr


# ── round 1, HeartyMendel's REVIEW-r1b: the last ends ──

def test_pause_looks_again_after_its_wait_before_it_exits(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief"), live("BoldBeta"),
                      live("AceAlpha", act_state="work", session_action_revision="rev1"))
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    process = subprocess.Popen([PYTHON, str(CLI), "pause", "demo", "--from", "CoolChief", "--wait", "20"], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.0)
    board(env, "set", "demo", "AceAlpha", "--desired", "active")  # it takes its pause back while pause waits
    fake.rows["AceAlpha"].update(act_state="wait")
    out, _err = process.communicate(timeout=60)
    assert "changed    AceAlpha" in out and fake.posted("/api/exit") == []
    assert roster_of(work)["AceAlpha"]["desired"] == "active"


def test_an_init_that_makes_nothing_leaves_no_registration(env, tmp_path):
    work = tmp_path / "work"
    folder = work / ".orrery-board" / "demo"
    folder.mkdir(parents=True)
    (folder / "plan-history.jsonl").write_text('{"kind": "init", "version": 1}\n', encoding="utf-8")
    result = board(env, "init", "demo", "--dir", str(work), "--goal", "g", "--no-annotate", check=False)
    assert result.returncode != 0
    registry = Path(env["ORRERY_BOARD_HOME"]) / "boards.json"
    assert "demo" not in (json.loads(registry.read_text()) if registry.exists() else {})


def test_a_closed_board_on_another_mail_still_reads_as_a_record(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    fake.messages = post_rows(541, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] last", "x", 1)
    board(env, "decide", "demo", "--quote", "we stop here", "--from", "CoolChief")
    board(env, "posts", "demo")
    board(env, "close", "demo", "--why", "done", "--from", "CoolChief")
    folder = work / ".orrery-board" / "demo"
    before = (folder / "board.json").read_text()
    fake.instance = "instance-b"
    assert board(env, "status", "demo").returncode == 0
    assert "we stop here" in board(env, "decide", "demo", "--list").stdout
    assert "#541" in board(env, "posts", "demo").stdout  # the posts it kept, not gathered on the other Mail
    assert (folder / "board.json").read_text() == before


def test_the_viewer_does_not_show_another_mails_kept_posts_while_the_dashboard_is_down(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    fake.messages = post_rows(551, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] a", "x", 1)
    board(env, "posts", "demo")
    folder = work / ".orrery-board" / "demo"
    bound = json.loads((folder / "board.json").read_text())
    bound["mail_instance_id"] = "instance-b"  # restored from a backup of another Mail's board
    (folder / "board.json").write_text(json.dumps(bound), encoding="utf-8")
    server, fetch = viewer(dict(env, ORRERY_BOARD_DASHBOARD="http://127.0.0.1:9"))
    try:
        status, data = fetch("/api/posts?name=demo")
        assert status == 200 and data["stale"] and data["posts"] == []
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_the_viewer_opens_a_closed_board_on_another_mail_from_what_it_kept(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    fake.messages = post_rows(561, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] last", "x", 1)
    board(env, "posts", "demo")
    board(env, "close", "demo", "--why", "done", "--from", "CoolChief")
    fake.instance = "instance-b"  # the same names on the other Mail are other agents
    fake.rows["AceAlpha"].update(act_state="work", model="other-agents-model")
    server, fetch = viewer(env)
    try:
        status, data = fetch("/api/posts?name=demo")
        assert status == 200 and data["stale"] and [post["id"] for post in data["posts"]] == [561]
        status, data = fetch("/api/board?name=demo")
        assert status == 200 and all(member["live"] is None for member in data["members"])
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_decide_list_reads_the_decisions_without_asking_the_mail(env, tmp_path):
    work, fake = team(env, tmp_path)
    board(env, "decide", "demo", "--quote", "keep going", "--from", "CoolChief")
    folder = work / ".orrery-board" / "demo"
    bound = json.loads((folder / "board.json").read_text())
    bound.pop("mail_instance_id", None)  # a board from before the record
    (folder / "board.json").write_text(json.dumps(bound), encoding="utf-8")
    fake.instance = "instance-b"
    assert "keep going" in board(env, "decide", "demo", "--list").stdout
    assert "mail_instance_id" not in json.loads((folder / "board.json").read_text())


# ── round 1, SandyFeynman's REVIEW-r1b: the board's Mail, its waits and its files ──

def stopped(name, **extra):
    return live(name, running=False, category="retired", act_state=None, resume_capability="ready", **extra)


def test_a_board_whose_plan_json_is_missing_beside_its_history_is_neither_made_nor_changed(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    folder = work / ".orrery-board" / "demo"
    (folder / "plan.json").unlink()  # the history and the versions came back from git, plan.json did not
    result = board(env, "plan", "demo", "goal", "changed", "--why", "recovered", "--from", "owner", check=False)
    assert result.returncode != 0 and "Restore plan.json from git" in result.stderr
    assert kept_version(folder, 2)["tasks"][0]["id"] == "a" and not (folder / "plan.json").exists()
    (folder / "board.json").unlink()  # as an init that stopped leaves it
    assert board(env, "status", "demo", check=False).returncode != 0
    assert not (folder / "board.json").exists()  # the Mail check makes no board.json of its own


def test_restart_leaves_a_member_that_left_the_board_while_it_waited(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("BoldBeta"),
                       live("AceAlpha", act_state="work", parent_agent="CoolChief", session_action_revision="A1"))
    process = subprocess.Popen([PYTHON, str(CLI), "restart", "demo", "AceAlpha", "--from", "CoolChief", "--when-idle",
                                "--timeout", "30"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.0)
    board(env, "set", "demo", "AceAlpha", "--desired", "left")
    fake.rows["AceAlpha"].update(act_state="wait")
    _out, err = process.communicate(timeout=60)
    assert process.returncode != 0 and "left board demo" in err and fake.posted("/api/exit") == []


def test_pause_leaves_a_member_whose_launch_can_no_longer_be_told(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("BoldBeta"),
                       live("AceAlpha", act_state="work", session_action_revision="A1"))
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    process = subprocess.Popen([PYTHON, str(CLI), "pause", "demo", "--from", "CoolChief", "--wait", "20"], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.0)
    fake.rows["AceAlpha"] = {key: value for key, value in fake.rows["AceAlpha"].items()
                             if key != "session_action_revision"}
    fake.rows["AceAlpha"]["act_state"] = "wait"
    out, _err = process.communicate(timeout=60)
    assert "changed    AceAlpha" in out and fake.posted("/api/exit") == []


def test_restart_resumes_nobody_once_the_dashboard_turned_to_another_mail_after_the_exit(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("BoldBeta"), live("AceAlpha", parent_agent="CoolChief"))
    fake.instance = "instance-a"
    board(env, "status", "demo")  # the board records instance-a
    fake.on_exit = lambda session: setattr(fake, "instance", "instance-b")  # its version, roster and rows: the other Mail
    result = board(env, "restart", "demo", "AceAlpha", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "another ORRERY Mail" in result.stderr
    assert fake.posted("/api/exit") == ["AceAlpha"] and fake.posted("/api/jump") == []


def test_resume_annotates_nobody_once_the_dashboard_turned_to_another_mail_after_the_resume(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("BoldBeta"), stopped("AceAlpha"))
    fake.instance = "instance-a"
    board(env, "status", "demo")
    fake.on_jump = lambda session: setattr(fake, "instance", "instance-b")
    result = board(env, "resume", "demo", "--only", "AceAlpha", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "other Mail AceAlpha" in result.stdout and fake.posted("/api/annotate") == []


def test_a_dashboard_that_does_not_say_its_mail_gets_no_posts_kept_and_no_annotation(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha"), live("BoldBeta"), live("CalmGamma"))
    fake.instance = "instance-a"
    fake.messages = post_rows(104, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] a", "x", 1)
    board(env, "posts", "demo")
    fake.instance, fake.version_down = "instance-b", True  # its roster names the other Mail, /api/version says nothing
    fake.messages += post_rows(105, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] b", "y", 0)
    assert board(env, "posts", "demo", check=False).returncode != 0
    kept = json.loads((work / ".orrery-board" / "demo" / "posts.json").read_text())
    assert "105" not in kept["posts"] and kept["instance"] == "instance-a"
    result = board(env, "add", "demo", "CalmGamma", "--role", "worker", check=False)  # the roster changes, unlabelled
    assert result.returncode == 0 and "no annotation was sent" in result.stderr and fake.posted("/api/annotate") == []


def test_pause_exits_nobody_while_the_mail_cannot_be_told_or_recorded(env, tmp_path):
    work, fake = team(env, tmp_path)
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    fake.instance, fake.version_down = "instance-a", True  # a board with no record yet
    result = board(env, "pause", "demo", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "did not say which ORRERY Mail" in result.stderr
    fake.version_down = False
    lock = work / ".orrery-board" / "demo" / ".lock"
    lock.chmod(0o444)  # the first record cannot be written
    try:
        assert board(env, "pause", "demo", "--from", "CoolChief", check=False).returncode != 0
    finally:
        lock.chmod(0o644)
    board(env, "status", "demo")  # now it records instance-a
    fake.rows["AceAlpha"]["mail_instance_id"] = None  # this row alone names no Mail
    result = board(env, "pause", "demo", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "other Mail AceAlpha" in result.stdout and fake.posted("/api/exit") == []


def test_posts_gathered_while_the_dashboard_turned_to_another_mail_are_not_kept(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    fake.messages = post_rows(104, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] a", "x", 1)
    board(env, "posts", "demo")
    fake.messages += post_rows(105, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] b", "y", 0)
    fake.on_get = lambda path: setattr(fake, "instance", "instance-b") if path == "/api/mail/topic" else None
    result = board(env, "posts", "demo", check=False)
    assert result.returncode != 0 and "turned to another ORRERY Mail" in result.stderr
    assert "105" not in json.loads((work / ".orrery-board" / "demo" / "posts.json").read_text())["posts"]


def test_posts_gathered_across_a_rebind_are_not_kept(env, tmp_path):
    work, fake = team(env, tmp_path)  # a project-scope Mail: the board records none
    fake.messages = post_rows(104, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] a", "x", 1)

    def rebind(path):
        if path == "/api/mail/topic" and fake.instance is None:
            fake.instance = "instance-b"
            board(env, "rebind", "demo", "--from", "CoolChief")
    fake.on_get = rebind
    assert board(env, "posts", "demo", check=False).returncode != 0
    path = work / ".orrery-board" / "demo" / "posts.json"
    assert not path.exists() or "104" not in json.loads(path.read_text())["posts"]


def test_resume_looks_again_at_each_member_after_the_one_before(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), stopped("AceAlpha"), stopped("BoldBeta"))
    fake.on_jump = lambda session: fake.rows["BoldBeta"].update(running=None) if session == "AceAlpha" else None
    result = board(env, "resume", "demo", "--only", "AceAlpha,BoldBeta", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "unknown    BoldBeta" in result.stdout and fake.posted("/api/jump") == ["AceAlpha"]


def test_resume_takes_a_member_that_runs_meanwhile_for_running_only_on_the_boards_mail(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief"), stopped("AceAlpha"), stopped("BoldBeta"))
    fake.instance = "instance-a"
    board(env, "status", "demo")
    board(env, "set", "demo", "BoldBeta", "--desired", "paused")

    def namesake(session):  # BoldBeta runs now, but its row is another Mail's
        if session == "AceAlpha":
            fake.rows["BoldBeta"].update(running=True, category="agent", act_state="wait", mail_instance_id="instance-b")
    fake.on_jump = namesake
    result = board(env, "resume", "demo", "--only", "AceAlpha,BoldBeta", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "other Mail BoldBeta" in result.stdout and fake.posted("/api/jump") == ["AceAlpha"]
    assert roster_of(work)["BoldBeta"]["desired"] == "paused"


def test_launch_starts_nothing_when_the_board_folder_cannot_take_a_new_file(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    log = tmp_path / "logs" / "run.log"
    folder.chmod(0o555)  # its files may be written, but no new file goes in
    try:
        result = board(env, "launch", "demo", "AceAlpha", "--log", str(log), "--", "echo", "hi", check=False)
    finally:
        folder.chmod(0o755)
    assert result.returncode != 0 and "nothing was started" in result.stderr
    time.sleep(0.5)
    assert "ALL_DONE" not in (log.read_text() if log.exists() else "")


def test_a_close_while_launch_opens_its_log_keeps_the_run_from_starting(env, tmp_path):
    work, _fake = team(env, tmp_path)
    fifo = tmp_path / "run.log"
    os.mkfifo(str(fifo))  # launch waits at its log's open, past its first checks
    process = subprocess.Popen([PYTHON, str(CLI), "launch", "demo", "AceAlpha", "--log", str(fifo), "--", "echo", "hi"],
                               env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.0)
    board(env, "close", "demo", "--why", "done", "--from", "CoolChief")
    reader = os.open(str(fifo), os.O_RDONLY | os.O_NONBLOCK)
    try:
        _out, err = process.communicate(timeout=60)
    finally:
        os.close(reader)
    assert process.returncode != 0 and "closed meanwhile" in err
    assert "pid" not in roster_of(work)["AceAlpha"]


def test_the_viewer_serves_nothing_of_the_old_mail_after_a_rebind(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    fake.rows["AceAlpha"]["model"] = "model-of-mail-a"
    fake.messages = post_rows(104, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] a", "x", 1)
    server, fetch = viewer(env)
    try:
        assert [post["id"] for post in fetch("/api/posts?name=demo")[1]["posts"]] == [104]
        assert fetch("/api/board?name=demo")[0] == 200
        fake.instance = "instance-b"
        fake.rows["AceAlpha"]["model"] = "model-of-mail-b"
        fake.messages = post_rows(105, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] b", "y", 0)
        board(env, "rebind", "demo", "--from", "CoolChief")
        status, data = fetch("/api/posts?name=demo")
        assert status == 200 and [post["id"] for post in data["posts"]] == [105]
        status, data = fetch("/api/board?name=demo")
        ace = next(member for member in data["members"] if member["agent"] == "AceAlpha")
        assert status == 200 and (ace["live"] is None or ace["live"]["model"] == "model-of-mail-b")
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_nothing_is_recorded_while_the_dashboard_cannot_say_its_mail(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    board(env, "status", "demo")
    folder = work / ".orrery-board" / "demo"
    version = json.loads((folder / "plan.json").read_text())["version"]
    fake.version_down = True
    result = board(env, "decide", "demo", "--quote", "x", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "did not say which ORRERY Mail" in result.stderr
    assert not (folder / "decisions.jsonl").exists()
    result = board(env, "plan", "demo", "task", "b", "--title", "B", "--owner", "AceAlpha", "--announce",
                   "--from", "CoolChief", check=False)
    assert result.returncode != 0 and json.loads((folder / "plan.json").read_text())["version"] == version
    # The rounds still stop: with the posts unread, only with --force (what is left cannot be checked).
    assert board(env, "rounds", "demo", "--stop", "--force", "--from", "CoolChief", check=False).returncode == 0


def test_opening_the_list_or_a_dry_run_records_no_mail(env, tmp_path):
    work, fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    board(env, "plan", "demo", "task", "a", "--status", "done", "--from", "AceAlpha")
    for agent in ("CoolChief", "AceAlpha", "BoldBeta"):
        board(env, "set", "demo", agent, "--status", "standby")  # the list gathers its posts for the finished badge
    fake.instance = "instance-a"
    folder = work / ".orrery-board" / "demo"
    server, fetch = viewer(env)
    try:
        assert fetch("/api/boards")[0] == 200
    finally:
        server.terminate()
        server.wait(timeout=10)
    assert "mail_instance_id" not in json.loads((folder / "board.json").read_text())
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    result = board(env, "pause", "demo", "--from", "CoolChief", "--dry-run", check=False)  # BoldBeta is not ready: 1
    assert "would exit AceAlpha" in result.stdout
    assert "mail_instance_id" not in json.loads((folder / "board.json").read_text())


def test_a_plan_or_board_file_of_the_wrong_shape_is_that_boards_error(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    plan = json.loads((folder / "plan.json").read_text())
    (folder / "plan.json").write_text(json.dumps(dict(plan, tasks=2)), encoding="utf-8")
    result = board(env, "status", "demo", check=False)
    assert result.returncode != 0 and "tasks is not what the board keeps there" in result.stderr
    assert board(env, "rounds", "demo", "--stop", "--from", "CoolChief", check=False).returncode != 0
    result = board(env, "plan", "demo", "goal", "changed", "--why", "test", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and json.loads((folder / "plan.json").read_text())["tasks"] == 2
    (folder / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    board(env, "init", "other", "--dir", str(other), "--goal", "g", "--no-annotate")
    record = json.loads((folder / "board.json").read_text())
    (folder / "board.json").write_text(json.dumps(dict(record, closed=True)), encoding="utf-8")
    listed = board(env, "list").stdout
    assert "cannot read" in listed and "other" in listed


# ── round 1, HeartyMendel's REVIEW-r1c ──

def test_init_with_a_coordinator_makes_the_whole_board_when_the_dashboard_cannot_label_it(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()  # the env's dashboard is port 9: nothing answers
    result = board(env, "init", "demo", "--dir", str(work), "--goal", "g", "--coordinator", "CoolChief", check=False)
    assert result.returncode == 0 and "no annotation was sent" in result.stderr
    assert roster_of(work)["CoolChief"]["role"] == "coordinator"
    fake = FakeDashboard([live("CoolChief")])
    fake.version_down = True  # it answers, but does not say which Mail it serves
    other = tmp_path / "other"
    other.mkdir()
    result = board(dict(env, ORRERY_BOARD_DASHBOARD=fake.url), "init", "other", "--dir", str(other), "--goal", "g",
                   "--coordinator", "CoolChief", check=False)
    assert result.returncode == 0 and "no annotation was sent" in result.stderr and fake.posted("/api/annotate") == []
    roster = json.loads((other / ".orrery-board" / "other" / "members.json").read_text())["members"]
    assert roster["CoolChief"]["role"] == "coordinator"


def test_pause_does_not_take_a_namesake_stopped_on_another_mail_for_its_member(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief"), live("BoldBeta"), live("AceAlpha", act_state="work"))
    fake.instance = "instance-a"
    board(env, "status", "demo")
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    process = subprocess.Popen([PYTHON, str(CLI), "pause", "demo", "--from", "CoolChief", "--wait", "20"], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.0)
    fake.instance = "instance-b"
    fake.rows["AceAlpha"].update(running=False, category="retired", act_state=None)
    out, _err = process.communicate(timeout=60)
    assert "other Mail AceAlpha" in out and "paused_at" not in roster_of(work)["AceAlpha"]


def test_a_closed_board_shows_its_kept_posts_when_the_dashboard_cannot_say_its_mail(env, tmp_path):
    _work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    fake.messages = post_rows(571, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] last", "x", 1)
    board(env, "posts", "demo")
    board(env, "close", "demo", "--why", "done", "--from", "CoolChief")
    fake.version_down = True
    assert "#571" in board(env, "posts", "demo").stdout
    server, fetch = viewer(env)
    try:
        status, data = fetch("/api/posts?name=demo")
        assert status == 200 and data["stale"] and [post["id"] for post in data["posts"]] == [571]
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_an_init_stopped_by_its_folder_or_a_bad_plan_leaves_nothing_registered(env, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    work.chmod(0o555)
    try:
        result = board(env, "init", "demo", "--dir", str(work), "--goal", "g", "--no-annotate", check=False)
    finally:
        work.chmod(0o755)
    assert result.returncode != 0 and "was not made" in result.stderr and "Traceback" not in result.stderr
    registry = Path(env["ORRERY_BOARD_HOME"]) / "boards.json"
    assert "demo" not in (json.loads(registry.read_text()) if registry.exists() else {})
    folder = work / ".orrery-board" / "demo"
    folder.mkdir(parents=True)
    (folder / "plan.json").write_text(json.dumps({"goal": "g", "tasks": 2}), encoding="utf-8")
    result = board(env, "init", "demo", "--dir", str(work), "--goal", "g", "--no-annotate", check=False)
    assert result.returncode != 0 and "tasks is not what the board keeps there" in result.stderr
    assert not (folder / "board.json").exists()


# ── round 2: lines, linked versions, owned paths, the coordinator's place, balances ──

def test_a_line_separator_inside_a_quote_or_a_title_keeps_the_record(env, tmp_path):
    _work, _fake = team(env, tmp_path)
    board(env, "decide", "demo", "--quote", "A B", "--from", "CoolChief")
    board(env, "decide", "demo", "--quote", "C", "--from", "CoolChief")
    listed = board(env, "decide", "demo", "--list").stdout
    assert "D1" in listed and "D2" in listed
    board(env, "plan", "demo", "task", "x", "--title", "one two", "--owner", "AceAlpha", "--announce",
          "--from", "CoolChief")
    assert "x" in board(env, "plan", "demo", "history").stdout


def test_a_change_after_a_post_was_linked_to_the_version_makes_the_next_version(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "t1", "--title", "T1", "--owner", "AceAlpha", "--why", "init", "--from", "CoolChief")
    board(env, "plan", "demo", "link", "--post", "7001", "--force", "--from", "CoolChief")
    board(env, "plan", "demo", "task", "t2", "--title", "T2", "--owner", "AceAlpha", "--why", "init", "--from", "CoolChief")
    folder = work / ".orrery-board" / "demo"
    assert json.loads((folder / "plan.json").read_text())["version"] == 3
    assert [task["id"] for task in kept_version(folder, 2)["tasks"]] == ["t1"]


def test_owned_paths_overlap_however_they_are_written(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "set", "demo", "AceAlpha", "--owns", "./src")
    board(env, "set", "demo", "BoldBeta", "--owns", "src//file.py")
    found = json.loads(board(env, "status", "demo", "--json").stdout)["overlaps"]
    assert [item["paths"] for item in found] == [["./src", "src//file.py"]]
    board(env, "set", "demo", "AceAlpha", "--owns", ".")
    board(env, "set", "demo", "BoldBeta", "--owns", str(work / "docs"))
    assert json.loads(board(env, "status", "demo", "--json").stdout)["overlaps"]


def test_the_coordinator_the_board_names_comes_first_after_a_handover_to_a_member(env, tmp_path):
    _work, _fake = team(env, tmp_path)
    board(env, "handover", "demo", "CoolChief", "BoldBeta", "--from", "CoolChief", "--no-annotate")
    rows = json.loads(board(env, "status", "demo", "--json").stdout)["members"]
    assert rows[0]["agent"] == "BoldBeta"


def test_a_provider_measured_by_its_balance_shows_what_is_left(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha", harness_kind="dsh", provider="deepseek"),
                       live("BoldBeta"))
    fake.quotas = {"providers": [{"provider": "dsh", "measurement_kind": "balance", "buckets": [],
                                  "balance": {"currency": "USD", "total_balance": "12.50", "is_available": True}}]}
    assert "USD 12.50 left" in board(env, "status", "demo", "--quota").stdout
    fake.quotas["providers"][0]["balance"].update(total_balance="0.00", is_available=False)
    assert "used up" in board(env, "status", "demo", "--quota").stdout


# ── round 2: resumes without Mail, late answers, questions ──

def test_restart_brings_back_no_member_that_would_come_back_without_mail(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("BoldBeta"), live("AceAlpha", parent_agent="CoolChief"))
    fake.on_exit = lambda session: fake.rows[session].update(resume_mode="conversation_only", mail_status="unavailable",
                                                            mail_message="Mail could not authenticate it")
    result = board(env, "restart", "demo", "AceAlpha", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "cannot bring it back with Mail" in result.stderr and fake.posted("/api/jump") == []


def test_resume_tells_a_member_that_came_back_without_mail(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), stopped("AceAlpha"), live("BoldBeta"))
    fake.after_resume["AceAlpha"] = {"mail_status": "unavailable", "mail_message": "conversation only"}
    result = board(env, "resume", "demo", "--only", "AceAlpha", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "no Mail    AceAlpha" in result.stdout and "members demo" not in result.stdout


def test_a_resume_answered_late_is_looked_at_before_it_counts_as_failed(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief"), stopped("AceAlpha"), live("BoldBeta"))
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    fake.on_jump = lambda session: time.sleep(2.5)  # the row runs already; the answer comes late
    result = board(dict(env, ORRERY_BOARD_ACTION_SECONDS="1"), "resume", "demo", "--only", "AceAlpha",
                   "--from", "CoolChief", check=False)
    assert "unanswered AceAlpha" in result.stdout and "resumed    AceAlpha" in result.stdout
    assert roster_of(work)["AceAlpha"]["desired"] == "active"


def test_resume_says_which_running_member_waits_at_a_question(env, tmp_path):
    _work, _fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha", act_state="ask"), live("BoldBeta"))
    result = board(env, "resume", "demo", "--only", "AceAlpha", "--from", "CoolChief", check=False)
    assert "running    AceAlpha (it waits at a question" in result.stdout


def test_resume_gives_no_plain_wake_hint_when_the_screens_could_not_be_checked(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), stopped("AceAlpha"), live("BoldBeta"))
    asked = []

    def quiet_after_the_resume(path):  # the roster answers twice (before, and the resume's wait), then no more
        if path == "/api/agents":
            asked.append(path)
            if len(asked) >= 3:
                raise RuntimeError("the dashboard stops answering")
    fake.on_get = quiet_after_the_resume
    result = board(env, "resume", "demo", "--only", "AceAlpha", "--from", "CoolChief", check=False)
    assert "resumed    AceAlpha" in result.stdout and "could not be checked" in result.stdout


def test_a_round_that_could_not_read_the_posts_does_not_hide_a_post_that_missed_a_member(env, tmp_path):
    _work, fake = team(env, tmp_path)
    board(env, "rounds", "demo", "--from", "CoolChief")  # a round that read the posts
    time.sleep(1.1)
    fake.messages = post_rows(1001, "BoldBeta", {"CoolChief": "to"}, "[demo] left one out", "x", 0)  # AceAlpha left out
    fake.edge_down = True
    board(env, "rounds", "demo", "--from", "CoolChief")  # this round cannot read them
    fake.edge_down = False
    assert "post_missed" in codes(status_rows(env)["BoldBeta"])


# ── round 1, SandyFeynman's REVIEW-r1c ──

def test_an_action_keeps_to_the_project_scope_mail_it_began_on(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("BoldBeta"), live("AceAlpha", parent_agent="CoolChief"))
    fake.on_exit = lambda session: setattr(fake, "instance", "instance-b")  # a project-scope Mail turns to an instance
    result = board(env, "restart", "demo", "AceAlpha", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "another ORRERY Mail" in result.stderr and fake.posted("/api/jump") == []


def test_resume_on_a_project_scope_mail_annotates_nobody_once_the_dashboard_turned(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), stopped("AceAlpha"), live("BoldBeta"))
    fake.on_jump = lambda session: setattr(fake, "instance", "instance-b")
    result = board(env, "resume", "demo", "--only", "AceAlpha", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "other Mail AceAlpha" in result.stdout and fake.posted("/api/annotate") == []


def test_restart_and_resume_bring_on_nobody_who_left_the_board_meanwhile(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), stopped("BoldBeta"), live("AceAlpha", parent_agent="CoolChief"))
    fake.on_exit = lambda session: board(env, "set", "demo", "AceAlpha", "--desired", "left")
    result = board(env, "restart", "demo", "AceAlpha", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "left board demo meanwhile" in result.stderr and fake.posted("/api/jump") == []
    fake.on_jump = lambda session: board(env, "set", "demo", "BoldBeta", "--desired", "left")
    result = board(env, "resume", "demo", "--only", "BoldBeta", "--from", "CoolChief", check=False)
    assert "left       BoldBeta" in result.stdout and fake.posted("/api/annotate") == []


def test_a_plan_json_without_its_version_beside_its_history_is_not_taken_for_a_new_v1(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    folder = work / ".orrery-board" / "demo"
    plan = json.loads((folder / "plan.json").read_text())
    plan.pop("version")
    (folder / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    result = board(env, "plan", "demo", "goal", "changed", "--why", "review", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "has no version" in result.stderr
    assert kept_version(folder, 2)["tasks"][0]["id"] == "a"
    for name in ("board.json", "members.json"):
        (folder / name).unlink()
    (Path(env["ORRERY_BOARD_HOME"]) / "boards.json").unlink()
    result = board(env, "init", "demo", "--dir", str(work), "--goal", "g", "--no-annotate", check=False)
    assert result.returncode != 0 and "has no version" in result.stderr and not (folder / "board.json").exists()


def test_launch_starts_nothing_for_a_task_removed_while_it_opened_its_log(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    fifo = tmp_path / "run.log"
    os.mkfifo(str(fifo))
    process = subprocess.Popen([PYTHON, str(CLI), "launch", "demo", "AceAlpha", "--for", "a", "--log", str(fifo),
                                "--", "echo", "hi"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.0)
    board(env, "plan", "demo", "task", "a", "--remove", "--why", "typo", "--from", "CoolChief")
    reader = os.open(str(fifo), os.O_RDONLY | os.O_NONBLOCK)
    try:
        _out, err = process.communicate(timeout=60)
    finally:
        os.close(reader)
    assert process.returncode != 0 and "left the plan" in err and "pid" not in roster_of(work)["AceAlpha"]


def test_posts_kept_before_the_board_knew_its_mail_are_set_aside_not_merged(env, tmp_path):
    work, fake = team(env, tmp_path)  # a project-scope Mail
    fake.messages = (post_rows(110, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] a", "x", 2)
                     + post_rows(111, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] b", "y", 1))
    board(env, "posts", "demo")
    fake.instance = "instance-b"  # the dashboard now serves an instance, whose #110 is another post
    fake.messages = post_rows(110, "BoldBeta", {"CoolChief": "to"}, "[demo] other", "z", 0)
    posts = json.loads(board(env, "posts", "demo", "--json").stdout)
    assert [post["id"] for post in posts] == [110] and sorted(posts[0]["recipients"]) == ["CoolChief"]
    assert list((work / ".orrery-board" / "demo").glob("posts.unbound.*.json"))  # set aside, under the time it was


def test_reopen_on_another_mail_leaves_the_board_closed(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    board(env, "status", "demo")
    board(env, "close", "demo", "--why", "done", "--from", "CoolChief")
    fake.instance = "instance-b"
    assert board(env, "reopen", "demo", "--from", "CoolChief", check=False).returncode != 0
    assert json.loads((work / ".orrery-board" / "demo" / "board.json").read_text()).get("closed")


def test_the_viewer_serves_nothing_the_list_gathered_from_another_mail(env, tmp_path):
    _work, fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    board(env, "plan", "demo", "task", "a", "--status", "done", "--from", "AceAlpha")
    for agent in ("CoolChief", "AceAlpha", "BoldBeta"):
        board(env, "set", "demo", agent, "--status", "standby")
    fake.instance = "instance-a"
    fake.rows["AceAlpha"]["model"] = "model-of-mail-a"
    fake.messages = post_rows(110, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] a", "x", 1)
    server, fetch = viewer(env)
    try:
        assert fetch("/api/boards")[0] == 200  # gathers the board's posts for its finished badge, records nothing
        fake.instance = "instance-b"
        fake.rows["AceAlpha"]["model"] = "model-of-mail-b"
        fake.messages = post_rows(210, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] b", "y", 0)
        status, data = fetch("/api/posts?name=demo")
        assert status == 200 and [post["id"] for post in data["posts"]] == [210]
        ace = next(member for member in fetch("/api/board?name=demo")[1]["members"] if member["agent"] == "AceAlpha")
        assert ace["live"] is None or ace["live"]["model"] == "model-of-mail-b"
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_a_null_in_the_plan_is_a_fault(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    plan = json.loads((folder / "plan.json").read_text())
    for key in ("tasks", "version"):
        (folder / "plan.json").write_text(json.dumps(dict(plan, **{key: None})), encoding="utf-8")
        result = board(env, "status", "demo", check=False)
        assert result.returncode != 0 and "%s is not what the board keeps there" % key in result.stderr


def test_folder_notes_follow_how_orrery_launches_codex_and_dsh(env, tmp_path):
    work, elsewhere = tmp_path / "work", tmp_path / "elsewhere"
    elsewhere.mkdir()
    team(env, tmp_path, live("CoolChief"),
         live("AceAlpha", harness="codex", cwd=str(elsewhere), parent_agent="CoolChief"),  # a Codex child
         live("BoldBeta", harness="dsh", cwd=str(elsewhere), approval_mode="danger-full-access"))  # dsh in Full access

    def notes():
        rows = json.loads(board(env, "status", "demo", "--json").stdout)["members"]
        return {row["agent"]: [flag for flag in row["flags"] if flag["code"] == "folder_elsewhere"] for row in rows}

    assert notes()["AceAlpha"] == [] and notes()["BoldBeta"] == []  # the child sandbox is off by default: full access
    settings = Path(env["HOME"]) / ".agentstack" / "env.sh"
    settings.parent.mkdir(parents=True)
    settings.write_text("export AGENTSTACK_CHILD_SANDBOX='on'\n")
    assert [flag["harness"] for flag in notes()["AceAlpha"]] == ["codex"]
    settings.write_text("export AGENTSTACK_CHILD_SANDBOX='on'\nexport AGENTSTACK_SPAWN_ROOTS='%s'\n" % tmp_path)
    assert notes()["AceAlpha"] == []  # the board's folder is under a spawn root ORRERY lets it write
    settings.write_text("export AGENTSTACK_CHILD_SANDBOX='on'\nexport AGENTSTACK_CODEX_ADD_DIRS='/nowhere'\n"
                        "export AGENTSTACK_CODEX_ADD_DIRS='%s'  # the last export wins, as in the shell\n" % work)
    assert notes()["AceAlpha"] == []


# ── round 2: the viewer's kept posts, and its autostart ──

def test_the_viewer_marks_posts_stale_as_soon_as_a_gathering_fails(env, tmp_path):
    _work, fake = team(env, tmp_path)
    fake.messages = post_rows(104, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] a", "x", 1)
    server, fetch = viewer(dict(env, ORRERY_BOARD_POSTS_SECONDS="0"))
    try:
        status, data = fetch("/api/posts?name=demo")
        assert status == 200 and not data.get("stale")
        fake.edge_down = True
        fake.messages += post_rows(105, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] b", "y", 0)
        status, data = fetch("/api/posts?name=demo")
        assert status == 200 and data.get("stale") and [post["id"] for post in data["posts"]] == [104]
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_the_viewer_gathers_a_board_closed_a_moment_ago_again(env, tmp_path):
    _work, fake = team(env, tmp_path)
    fake.messages = post_rows(61, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] work", "x", 2)
    server, fetch = viewer(env)
    try:
        assert [post["id"] for post in fetch("/api/posts?name=demo")[1]["posts"]] == [61]
        board(env, "close", "demo", "--why", "done", "--from", "CoolChief")
        fake.messages += post_rows(63, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] [closed] bye", "y", 0)
        assert [post["id"] for post in fetch("/api/posts?name=demo")[1]["posts"]] == [63, 61]
    finally:
        server.terminate()
        server.wait(timeout=10)


@pytest.mark.skipif(sys.platform != "darwin", reason="serve --autostart writes a macOS LaunchAgent")
def test_serve_autostart_refuses_what_it_cannot_run_and_keeps_what_it_cannot_replace(env, tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    launchctl = tools / "launchctl"
    launchctl.write_text("#!/bin/sh\n[ \"$1\" = \"$LAUNCHCTL_FAIL\" ] && exit 5\nexit 0\n")  # fails what it is told to
    launchctl.chmod(0o755)
    env["PATH"] = "%s:%s" % (tools, env["PATH"])
    agent = Path(env["HOME"]) / "Library" / "LaunchAgents" / "local.orrery-board.viewer.plist"
    copy = Path(env["HOME"]) / "Library" / "Application Support" / "orrery-board" / "autostart"
    assert board(env, "serve", "--port", "0", "--autostart", check=False).returncode != 0 and not agent.exists()
    import socket
    with socket.socket() as spare:
        spare.bind(("127.0.0.1", 0))
        port = spare.getsockname()[1]
    board(env, "serve", "--port", str(port), "--autostart")
    first = agent.read_bytes()
    from_copy = subprocess.run([PYTHON, str(copy / "bin" / "orrery-board"), "serve", "--port", str(port), "--autostart"],
                               env=env, capture_output=True, text=True, timeout=60)
    assert from_copy.returncode != 0 and "autostart copy" in from_copy.stderr and (copy / "bin" / "orrery-board").exists()
    result = board(dict(env, LAUNCHCTL_FAIL="bootstrap"), "serve", "--port", str(port), "--with", "Other", "--autostart",
                   check=False)
    assert result.returncode != 0 and "put back" in result.stderr
    assert agent.read_bytes() == first and (copy / "bin" / "orrery-board").exists()
    result = board(dict(env, LAUNCHCTL_FAIL="bootout"), "serve", "--no-autostart", check=False)
    assert result.returncode != 0 and agent.exists() and copy.exists()
    assert "autostart removed" in board(env, "serve", "--no-autostart").stdout and not agent.exists()


# ── round 2: the plan and its history ──

def cli_module():
    """bin/orrery-board as a module, for what a test cannot reach from outside (a change between two of its steps)."""
    from importlib.machinery import SourceFileLoader
    from importlib.util import module_from_spec, spec_from_loader
    loader = SourceFileLoader("orrery_board_cli", str(CLI))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def test_an_announcement_is_of_the_version_its_change_made_not_the_newest():
    cli = cli_module()
    history = [{"seq": 1, "kind": "init", "version": 1, "bumped": True},
               {"seq": 2, "kind": "change", "version": 2, "bumped": True, "why": "mine"},
               {"seq": 3, "kind": "change", "version": 3, "bumped": True, "why": "made by another meanwhile"}]
    assert [change["seq"] for change in cli.group_of(history, history[1])] == [2]


def test_a_change_the_history_cannot_keep_changes_nothing(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    folder = work / ".orrery-board" / "demo"
    history = folder / "plan-history.jsonl"
    history.chmod(0o444)
    try:
        result = board(env, "plan", "demo", "task", "b", "--title", "B", "--owner", "BoldBeta", "--from", "CoolChief",
                       check=False)
    finally:
        history.chmod(0o644)
    assert result.returncode != 0 and "nothing was changed" in result.stderr
    assert [task["id"] for task in json.loads((folder / "plan.json").read_text())["tasks"]] == ["a"]
    board(env, "plan", "demo", "task", "b", "--title", "B", "--owner", "BoldBeta", "--from", "CoolChief")
    assert [task["id"] for task in json.loads((folder / "plan.json").read_text())["tasks"]] == ["a", "b"]
    board(env, "set", "demo", "AceAlpha", "--running", "train")
    runs = folder / "runs.jsonl"
    runs.write_text("", encoding="utf-8")
    runs.chmod(0o444)
    try:
        result = board(env, "set", "demo", "AceAlpha", "--running", "", check=False)
    finally:
        runs.chmod(0o644)
    assert result.returncode != 0 and roster_of(work)["AceAlpha"].get("running") == "train"


def test_removing_a_task_another_waits_for_is_refused(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    board(env, "plan", "demo", "task", "b", "--title", "B", "--owner", "BoldBeta", "--after", "a", "--from", "CoolChief")
    result = board(env, "plan", "demo", "task", "a", "--remove", "--why", "typo", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "task b waits for tasks not in the plan: a" in result.stderr
    tasks = json.loads((work / ".orrery-board" / "demo" / "plan.json").read_text())["tasks"]
    assert [task["id"] for task in tasks] == ["a", "b"]


def test_a_plan_file_says_remove_with_true_or_false_and_uses_known_statuses(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"tasks": [{"id": "a", "status": "donne"}]}), encoding="utf-8")
    assert board(env, "plan", "demo", "apply", str(spec), "--from", "CoolChief", check=False).returncode != 0
    spec.write_text(json.dumps({"tasks": [{"id": "a", "remove": "false"}]}), encoding="utf-8")
    assert board(env, "plan", "demo", "apply", str(spec), "--why", "batch", "--from", "CoolChief", check=False).returncode != 0
    tasks = json.loads((work / ".orrery-board" / "demo" / "plan.json").read_text())["tasks"]
    assert [(task["id"], task.get("status") or "todo") for task in tasks] == [("a", "todo")]


def test_a_link_fills_only_the_marks_of_its_own_version_and_undo_puts_them_back(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--note", "see #POST", "--why", "one",
          "--from", "CoolChief")  # v2
    board(env, "plan", "demo", "task", "b", "--title", "B", "--owner", "BoldBeta", "--note", "see #POST", "--why", "two",
          "--from", "CoolChief")  # v3

    def notes():
        tasks = json.loads((work / ".orrery-board" / "demo" / "plan.json").read_text())["tasks"]
        return {task["id"]: task.get("note") or "" for task in tasks}

    board(env, "plan", "demo", "link", "--version", "2", "--post", "2001", "--force", "--from", "CoolChief")
    assert "#2001" in notes()["a"] and "#POST" in notes()["b"]
    board(env, "plan", "demo", "link", "--post", "2001", "--undo", "--from", "CoolChief")
    assert "#POST" in notes()["a"] and "#2001" not in notes()["a"]


def test_an_undo_between_a_link_and_its_notes_or_a_kept_copy_that_cannot_be_written_leaves_no_number_behind(env, tmp_path, monkeypatch):
    """O07 of the overall review (12-24): an undo that came after a link's history line and before its notes left the
    history untied and the notes, current and kept, naming the post; and an undo whose kept copy could not be written
    put the current notes back only, after which a second try said the post was tied to nothing."""
    work, _fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    folder, chief = work / ".orrery-board" / "demo", ("--from", "CoolChief")
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--note", "see #POST", "--why", "one", *chief)  # v2
    notes = lambda: json.loads((folder / "plan.json").read_text())["tasks"][0]["note"]
    kept = lambda: json.loads(gzip.decompress((folder / "plan-versions" / "v0002.json.gz").read_bytes()))["tasks"][0]["note"]

    def tied():
        links = {}
        for line in (folder / "plan-history.jsonl").read_text().splitlines():
            entry = json.loads(line)
            if entry.get("kind") == "link":
                links[entry["post"]] = entry["version"]
            elif entry.get("kind") == "unlink":
                links.pop(entry["post"], None)
        return links
    cli = cli_module()
    real_marks, real_keep, undo = cli.version_marks, cli.keep_version, []

    def marks(directory, version):  # the link's history line is in: an undo comes just now
        if not undo:
            undo.append(subprocess.Popen([PYTHON, str(CLI), "plan", "demo", "link", "--undo", "--post", "51", *chief], env=env,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
            try:
                undo[0].wait(3)  # it went in between; with the link's hold of the lock it waits for the link to end
            except subprocess.TimeoutExpired:
                pass
        return real_marks(directory, version)
    monkeypatch.setattr(cli, "version_marks", marks)
    cli.main(["plan", "demo", "link", "--version", "2", "--post", "51", "--force", *chief])
    _out, err = undo[0].communicate(timeout=60)
    assert undo[0].returncode == 0, err
    assert tied() == {} and notes() == "see #POST" and kept() == "see #POST"

    monkeypatch.setattr(cli, "version_marks", real_marks)
    board(env, "plan", "demo", "link", "--version", "2", "--post", "52", "--force", *chief)
    assert tied() == {52: 2} and notes() == "see #52" and kept() == "see #52"

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(cli, "keep_version", full)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["plan", "demo", "link", "--undo", "--post", "52", *chief])
    assert "nothing was changed" in str(stopped.value)
    assert tied() == {52: 2} and notes() == "see #52" and kept() == "see #52"  # all of it as it was
    monkeypatch.setattr(cli, "keep_version", real_keep)
    cli.main(["plan", "demo", "link", "--undo", "--post", "52", *chief])  # and a second try unties it
    assert tied() == {} and notes() == "see #POST" and kept() == "see #POST"


def test_a_wrong_name_or_an_unreadable_body_keeps_nothing(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    assert board(env, "decide", "demo", "--quote", "x", "--to", "Typo", "--from", "CoolChief", check=False).returncode != 0
    assert not (folder / "decisions.jsonl").exists()
    result = board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--announce",
                   "--body-file", str(tmp_path / "missing.md"), "--from", "CoolChief", check=False)
    assert result.returncode != 0 and json.loads((folder / "plan.json").read_text())["version"] == 1
    board(env, "close", "demo", "--why", "done", "--from", "CoolChief")
    assert board(env, "reopen", "demo", "--to", "Typo", "--from", "CoolChief", check=False).returncode != 0
    assert json.loads((folder / "board.json").read_text()).get("closed")


def test_close_and_reopen_recheck_previews_and_reject_a_concurrent_rebind(env, tmp_path, monkeypatch, capsys):
    work, fake = team(env, tmp_path)
    fake.instance = "original"
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    chief = ["--from", "CoolChief"]
    state = lambda: json.loads((work / ".orrery-board" / "demo" / "board.json").read_text())

    def interrupted(change, command, *opts):
        cli = cli_module()
        original = cli.live_states
        def switch():
            change()
            return original()
        monkeypatch.setattr(cli, "live_states", switch)
        with pytest.raises(SystemExit):
            cli.main([command, "demo", *opts, "--to", "AceAlpha", *chief])
        assert capsys.readouterr().out == ""

    leave = lambda: board(env, "set", "demo", "AceAlpha", "--desired", "left")
    join = lambda: board(env, "set", "demo", "AceAlpha", "--desired", "active")
    interrupted(leave, "close", "--dry-run", "--why", "done")
    join()
    board(env, "close", "demo", "--why", "pause", *chief)
    interrupted(lambda: board(env, "reopen", "demo", *chief), "close", "--print")
    interrupted(leave, "reopen", "--print")
    join()
    board(env, "close", "demo", "--why", "pause", *chief)
    before = state()["closed"]

    def rebind():
        fake.instance = "other"
        board(env, "rebind", "demo", "--from", "owner")

    interrupted(rebind, "reopen", "--why", "back")
    assert state()["mail_instance_id"] == "other" and state()["closed"] == before


def test_close_and_reopen_print_give_the_same_post_again(env, tmp_path):
    _work, _fake = team(env, tmp_path)
    extra = tmp_path / "extra.md"
    extra.write_text("thanks all", encoding="utf-8")
    first = json.loads(board(env, "close", "demo", "--why", "done", "--to", "all", "--body-file", str(extra),
                             "--from", "CoolChief").stdout)
    again = json.loads(board(env, "close", "demo", "--print", "--from", "CoolChief").stdout)
    assert again["to"] == first["to"] != [] and "thanks all" in again["body_md"]
    first = json.loads(board(env, "reopen", "demo", "--to", "all", "--body-file", str(extra), "--from", "CoolChief").stdout)
    again = json.loads(board(env, "reopen", "demo", "--print", "--from", "CoolChief").stdout)
    assert again["to"] == first["to"] != [] and "thanks all" in again["body_md"]


def test_posts_while_a_member_was_away_are_not_counted_as_missing_it(env, tmp_path):
    _work, fake = team(env, tmp_path)
    board(env, "set", "demo", "BoldBeta", "--desired", "left")
    time.sleep(1.1)
    fake.messages = post_rows(701, "CoolChief", {"AceAlpha": "to"}, "[demo] while away", "x", 0)
    time.sleep(1.1)
    board(env, "add", "demo", "BoldBeta", "--role", "worker", "--no-annotate")
    board(env, "set", "demo", "BoldBeta", "--status", "working")  # a later change of its record
    posts = json.loads(board(env, "posts", "demo", "--json").stdout)
    assert [post["id"] for post in posts] == [701] and posts[0]["missing"] == []


# ── round 2, HeartyMendel's REVIEW-r2 ──

def test_a_member_back_through_a_handover_keeps_its_earlier_stay(env, tmp_path):
    _work, fake = team(env, tmp_path)
    board(env, "set", "demo", "BoldBeta", "--desired", "left")
    time.sleep(1.1)
    fake.messages = post_rows(801, "CoolChief", {"AceAlpha": "to"}, "[demo] while away", "x", 0)
    time.sleep(1.1)
    board(env, "handover", "demo", "AceAlpha", "BoldBeta", "--from", "CoolChief", "--no-annotate")
    posts = json.loads(board(env, "posts", "demo", "--json").stdout)
    assert [post["id"] for post in posts] == [801] and posts[0]["missing"] == []


def test_a_used_up_balance_of_zero_reads_as_zero(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha", harness_kind="dsh", provider="deepseek"),
                       live("BoldBeta"))
    fake.quotas = {"providers": [{"provider": "dsh", "measurement_kind": "balance", "buckets": [],
                                  "balance": {"total_balance": 0, "is_available": False}}]}
    assert ": 0 left (used up" in board(env, "status", "demo", "--quota").stdout


def test_the_posts_route_reports_a_damaged_board_as_its_error(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    record = json.loads((folder / "board.json").read_text())
    (folder / "board.json").write_text(json.dumps(dict(record, closings=123)), encoding="utf-8")
    server, fetch = viewer(env)
    try:
        status, data = fetch("/api/posts?name=demo")
        assert status == 404 and "closings" in data.get("error", "")
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_the_viewer_serves_no_unbound_kept_posts_for_a_board_with_a_mail(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.messages = post_rows(401, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] a", "x", 1)
    board(env, "posts", "demo")  # a project-scope Mail: posts.json says no instance
    folder = work / ".orrery-board" / "demo"
    record = json.loads((folder / "board.json").read_text())
    (folder / "board.json").write_text(json.dumps(dict(record, mail_instance_id="instance-a")), encoding="utf-8")
    server, fetch = viewer(dict(env, ORRERY_BOARD_DASHBOARD="http://127.0.0.1:9"))
    try:
        status, data = fetch("/api/posts?name=demo")
        assert status == 200 and data["stale"] and data["posts"] == []
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_reopen_says_its_recipient_notes_once(env, tmp_path):
    _work, _fake = team(env, tmp_path)
    board(env, "close", "demo", "--why", "done", "--from", "CoolChief")
    result = board(env, "reopen", "demo", "--why", "more", "--from", "CoolChief")
    assert result.stderr.count("note: to is empty on purpose") == 1


# ── round 3: small things, and the owner's decisions on status changes and waking ──

def test_plan_views_take_json_after_their_name_and_an_eta_out_of_range_is_said(env, tmp_path):
    _work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    for view in (("history",), ("show",), ("diff", "1")):
        json.loads(board(env, "plan", "demo", *view, "--json").stdout)
    result = board(env, "plan", "demo", "task", "a", "--eta", "25:00", "--from", "AceAlpha", check=False)
    assert result.returncode != 0 and "not a time of day" in result.stderr and "Traceback" not in result.stderr


def test_a_plan_from_before_versions_can_be_linked(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    (folder / "plan.json").write_text(json.dumps({"goal": "x", "tasks": []}), encoding="utf-8")  # no history either
    (folder / "plan-history.jsonl").unlink()
    result = board(env, "plan", "demo", "link", "--post", "7001", "--force", "--from", "CoolChief", check=False)
    assert "Traceback" not in result.stderr


def test_a_running_row_wins_over_a_stopped_row_of_the_same_name(env, tmp_path):
    _work, fake = team(env, tmp_path)
    fake.rows["AceAlpha-stopped"] = live("AceAlpha", running=False, category="retired", act_state=None)
    rows = status_rows(env)
    assert rows["AceAlpha"]["live"].startswith("agent")


def test_someone_setting_anothers_task_status_is_told_but_not_stopped(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    result = board(env, "plan", "demo", "task", "a", "--status", "done", "--from", "BoldBeta")
    assert "which AceAlpha owns" in result.stderr
    tasks = json.loads((work / ".orrery-board" / "demo" / "plan.json").read_text())["tasks"]
    assert tasks[0]["status"] == "done"
    assert "which" not in board(env, "plan", "demo", "task", "a", "--status", "working", "--from", "CoolChief").stderr


def test_a_post_to_oneself_only_wakes_nobody_where_mail_takes_wake(env, tmp_path):
    _work, _fake = team(env, tmp_path, live("CoolChief", parent_agent="Owner"), live("AceAlpha"), live("BoldBeta"))
    board(env, "mail-wake", "on")
    message = members(env, "--from", "CoolChief", "--to", "")  # a child: its bound proxy needs someone in to
    assert message["to"] == ["CoolChief"] and message["wake"] == "none"
    board(env, "mail-wake", "off")
    assert "wake" not in members(env, "--from", "CoolChief", "--to", "")


# ── round 2, SandyFeynman's REVIEW-r2 ──

def plan_of(work):
    return json.loads((work / ".orrery-board" / "demo" / "plan.json").read_text())


def test_a_plan_json_behind_its_history_takes_no_change(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    v1 = (folder / "plan.json").read_text()
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")  # v2
    (folder / "plan.json").write_text(v1, encoding="utf-8")  # only plan.json came back from git, as v1
    result = board(env, "plan", "demo", "goal", "changed", "--why", "review", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "go to v2" in result.stderr
    assert kept_version(folder, 2)["tasks"][0]["id"] == "a"


def test_launch_and_handover_check_the_histories_they_write_before_anything_changes(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    board(env, "set", "demo", "AceAlpha", "--running", "old", "--log", str(tmp_path / "old.log"))
    runs = folder / "runs.jsonl"
    runs.write_text("", encoding="utf-8")
    runs.chmod(0o444)
    marker = tmp_path / "started"
    try:
        result = board(env, "launch", "demo", "AceAlpha", "--log", str(tmp_path / "new.log"), "--",
                       "touch", str(marker), check=False)
    finally:
        runs.chmod(0o644)
    time.sleep(0.5)
    assert result.returncode != 0 and "nothing was started" in result.stderr and not marker.exists()
    history = folder / "plan-history.jsonl"
    history.chmod(0o444)
    try:
        result = board(env, "handover", "demo", "AceAlpha", "NewNova", "--from", "CoolChief", "--no-annotate", check=False)
    finally:
        history.chmod(0o644)
    assert result.returncode != 0 and "nothing was changed" in result.stderr
    assert roster_of(work)["AceAlpha"]["desired"] != "left" and "NewNova" not in roster_of(work)


def test_posts_set_aside_twice_keep_both(env, tmp_path):
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    for number, instance in ((110, None), (210, "instance-b"), (112, None), (212, "instance-b")):
        fake.instance = instance
        if instance is None:
            record = json.loads((folder / "board.json").read_text())
            record.pop("mail_instance_id", None)
            (folder / "board.json").write_text(json.dumps(record), encoding="utf-8")
        fake.messages = post_rows(number, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] p", "x", 0)
        board(env, "posts", "demo", check=False)
        time.sleep(1.1)  # set aside under the second it happens
    kept = sorted(path.name for path in folder.glob("posts.*.json"))
    numbers = set()
    for name in kept:
        numbers |= set(json.loads((folder / name).read_text())["posts"])
    assert {"110", "112"} <= numbers


def test_init_checks_what_the_folder_holds_before_it_writes(env, tmp_path):
    work = tmp_path / "work"
    folder = work / ".orrery-board" / "demo"
    folder.mkdir(parents=True)
    (folder / "members.json").write_text(json.dumps({"members": 3}), encoding="utf-8")
    result = board(env, "init", "demo", "--dir", str(work), "--goal", "g", "--coordinator", "CoolChief", "--no-annotate",
                   check=False)
    assert result.returncode != 0 and not (folder / "board.json").exists()
    registry = Path(env["ORRERY_BOARD_HOME"]) / "boards.json"
    assert "demo" not in (json.loads(registry.read_text()) if registry.exists() else {})


def test_link_and_undo_change_only_the_notes_their_version_set(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--note", "old #POST", "--why", "one",
          "--from", "CoolChief")  # v2
    board(env, "plan", "demo", "task", "a", "--title", "A2", "--note", "new #POST", "--why", "two", "--from", "CoolChief")  # v3
    board(env, "plan", "demo", "link", "--version", "2", "--post", "2001", "--force", "--from", "CoolChief")
    assert plan_of(work)["tasks"][0]["note"] == "new #POST" and kept_version(folder, 2)["tasks"][0]["note"] == "old #2001"
    board(env, "plan", "demo", "link", "--version", "3", "--post", "2002", "--force", "--from", "CoolChief")
    assert plan_of(work)["tasks"][0]["note"] == "new #2002"
    board(env, "plan", "demo", "task", "b", "--title", "B", "--owner", "BoldBeta", "--note",
          "related #1234, original #123. link #POST", "--why", "three", "--from", "CoolChief")  # v4
    board(env, "plan", "demo", "link", "--version", "4", "--post", "123", "--force", "--from", "CoolChief")
    board(env, "plan", "demo", "link", "--post", "123", "--undo", "--from", "CoolChief")
    note = next(task["note"] for task in plan_of(work)["tasks"] if task["id"] == "b")
    assert note == "related #1234, original #123. link #POST"


def test_link_and_undo_change_nothing_when_the_kept_versions_cannot_be_written(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--note", "see #POST", "--from", "CoolChief")
    lines = len((folder / "plan-history.jsonl").read_text().splitlines())
    (folder / "plan-versions").chmod(0o555)
    try:
        result = board(env, "plan", "demo", "link", "--post", "7001", "--force", "--from", "CoolChief", check=False)
    finally:
        (folder / "plan-versions").chmod(0o755)
    assert result.returncode != 0 and len((folder / "plan-history.jsonl").read_text().splitlines()) == lines
    assert plan_of(work)["tasks"][0]["note"] == "see #POST"


def test_a_version_linked_to_its_announcement_takes_no_joined_change(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--why", "same", "--post", "440",
          "--from", "CoolChief")  # v2, decided in #440
    board(env, "plan", "demo", "link", "--post", "441", "--force", "--from", "CoolChief")  # announced in #441
    board(env, "plan", "demo", "task", "b", "--title", "B", "--owner", "BoldBeta", "--why", "same", "--post", "440",
          "--from", "CoolChief")
    assert plan_of(work)["version"] == 3
    assert [task["id"] for task in kept_version(work / ".orrery-board" / "demo", 2)["tasks"]] == ["a"]


def test_a_decision_post_number_cannot_join_a_version_from_another_mail(env, tmp_path):
    work, fake = team(env, tmp_path)
    chief = ("--from", "CoolChief")
    change = ("--why", "take the next item", "--post", "440", *chief)
    fake.instance, fake.topic_api = "source", True
    fake.messages = post_rows(440, "CoolChief", {"AceAlpha": "to"}, "[demo] first item", "one", 0)
    board(env, "posts", "demo", "--json")
    board(env, "plan", "demo", "task", "a", "--title", "A", *change)
    fake.instance = "destination"
    fake.messages = post_rows(440, "CoolChief", {"BoldBeta": "to"}, "[demo] second item", "two", 0)
    board(env, "rebind", "demo", *chief)
    board(env, "plan", "demo", "task", "b", "--title", "B", *change)
    board(env, "plan", "demo", "task", "c", "--title", "C", *change)
    assert plan_of(work)["version"] == 3
    folder = work / ".orrery-board" / "demo"
    assert [task["id"] for task in kept_version(folder, 2)["tasks"]] == ["a"]
    assert [task["id"] for task in kept_version(folder, 3)["tasks"]] == ["a", "b", "c"]


def test_an_announcement_with_a_wrong_name_saves_nothing_and_a_body_on_stdin_is_kept(env, tmp_path):
    work, _fake = team(env, tmp_path)
    result = board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--announce", "--to", "Typo",
                   "--from", "CoolChief", check=False)
    assert result.returncode != 0 and plan_of(work)["version"] == 1
    result = subprocess.run([PYTHON, str(CLI), "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha",
                             "--announce", "--body-file", "/dev/stdin", "--from", "CoolChief"],
                            env=env, input="please do A", capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "please do A" in json.loads(result.stdout)["body_md"]


def test_resume_wakes_nobody_it_could_not_look_at_last(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), stopped("AceAlpha"), live("BoldBeta"))
    asked = []

    def gone_at_the_last_look(path):
        if path == "/api/agents":
            asked.append(path)
            if len(asked) == 3:  # the look after the resume: its row is not there
                fake.rows["AceAlpha-away"] = fake.rows.pop("AceAlpha")
                fake.rows["AceAlpha-away"]["name"] = "AceAlpha-away"
    fake.on_get = gone_at_the_last_look
    result = board(env, "resume", "demo", "--only", "AceAlpha", "--from", "CoolChief", check=False)
    assert "unchecked  AceAlpha" in result.stdout and "--to AceAlpha" not in result.stdout


def test_resume_does_not_take_a_member_running_without_mail_for_back(env, tmp_path):
    work, _fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha", mail_status="unavailable"), live("BoldBeta"))
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    result = board(env, "resume", "demo", "--only", "AceAlpha", "--from", "CoolChief", check=False)
    assert result.returncode != 0 and "no Mail    AceAlpha" in result.stdout
    assert roster_of(work)["AceAlpha"]["desired"] == "paused"


@pytest.mark.skipif(sys.platform != "darwin", reason="serve --autostart writes a macOS LaunchAgent")
def test_serve_autostart_puts_the_earlier_one_back_when_the_switch_fails(env, tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    launchctl = tools / "launchctl"
    launchctl.write_text("#!/bin/sh\nexit 0\n")
    launchctl.chmod(0o755)
    env["PATH"] = "%s:%s" % (tools, env["PATH"])
    import socket
    with socket.socket() as spare:
        spare.bind(("127.0.0.1", 0))
        port = spare.getsockname()[1]
    agents = Path(env["HOME"]) / "Library" / "LaunchAgents"
    board(env, "serve", "--port", str(port), "--autostart")
    first = (agents / "local.orrery-board.viewer.plist").read_bytes()
    agents.chmod(0o555)  # the new LaunchAgent cannot be written
    try:
        result = board(env, "serve", "--port", str(port), "--with", "Other", "--autostart", check=False)
    finally:
        agents.chmod(0o755)
    copy = Path(env["HOME"]) / "Library" / "Application Support" / "orrery-board" / "autostart"
    assert result.returncode != 0 and "put back" in result.stderr
    assert (agents / "local.orrery-board.viewer.plist").read_bytes() == first and (copy / "bin" / "orrery-board").exists()


# ── round 3, HeartyMendel's REVIEW-r3 ──

def test_link_undo_and_handover_stop_before_writing_when_plan_json_is_behind(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    v1 = (folder / "plan.json").read_text()
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")  # v2
    (folder / "plan.json").write_text(v1, encoding="utf-8")
    lines = len((folder / "plan-history.jsonl").read_text().splitlines())
    for command in (("plan", "demo", "link", "--version", "2", "--post", "7001", "--force", "--from", "CoolChief"),
                    ("handover", "demo", "AceAlpha", "NewNova", "--from", "CoolChief", "--no-annotate")):
        result = board(env, *command, check=False)
        assert result.returncode != 0 and "go to v2" in result.stderr
    assert len((folder / "plan-history.jsonl").read_text().splitlines()) == lines
    assert roster_of(work)["AceAlpha"]["desired"] != "left" and "NewNova" not in roster_of(work)


def test_link_and_undo_recover_the_marks_of_an_interrupted_version(env, tmp_path):
    work, _ = team(env, tmp_path)
    folder, chief = work / ".orrery-board" / "demo", ("--from", "CoolChief")
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", *chief)
    board(env, "plan", "demo", "task", "prior", "--title", "P", "--owner", "AceAlpha", *chief)
    board(env, "plan", "demo", "task", "prior", "--note", "earlier #POST", *chief)
    current = folder / "plan.json"
    plan = json.loads(current.read_text())
    plan["tasks"][0].update(title="A2", note="old task #POST")
    plan["tasks"].insert(1, dict(plan["tasks"][0], id="b", title="B", note="use #POST"))
    plan["version"] += 1  # process exited before writing this version to history
    current.write_text(json.dumps(plan))
    board(env, "plan", "demo", "task", "c", "--title", "C", "--owner", "BoldBeta", "--why", "next", *chief)
    link = ("plan", "demo", "link", "--post", "51", *chief)
    for action, mark in ((["--version", str(plan["version"]), "--force"], "#51"), (["--undo"], "#POST")):
        board(env, *link, *action)
        for state in (json.loads(current.read_text()), cli_module().read_version(folder, plan["version"])):
            assert [row["note"] for row in state["tasks"][:2]] == ["old task " + mark, "use " + mark]
            assert state["tasks"][2]["note"] == "earlier #POST"


def test_a_plan_change_cut_off_before_its_record_is_kept_as_its_version_before_the_next(env, tmp_path):
    """O05 of the overall review (12-24): a change wrote plan.json and its process ended before the history line and the
    kept copy. The next change made the version after it: a history of v1, v3, and no v2 anywhere."""
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    plan = json.loads((folder / "plan.json").read_text())
    plan["tasks"].append(dict(plan["tasks"][0], id="b", title="B"))  # what the cut-off change left: plan.json alone
    plan["version"] += 1
    cut = plan["version"]
    (folder / "plan.json").write_text(json.dumps(plan))
    result = board(env, "plan", "demo", "task", "c", "--title", "C", "--owner", "BoldBeta", "--why", "more", "--from", "CoolChief")
    assert "a change to the plan stopped half way" in result.stderr
    history = [json.loads(line) for line in (folder / "plan-history.jsonl").read_text().splitlines()]
    assert [(entry["kind"], entry["version"]) for entry in history if entry.get("bumped")][-2:] == [("recovered", cut), ("change", cut + 1)]
    kept = lambda number: json.loads(gzip.decompress((folder / "plan-versions" / ("v%04d.json.gz" % number)).read_bytes()))
    assert [task["id"] for task in kept(cut)["tasks"]] == ["a", "b"] and [task["id"] for task in kept(cut + 1)["tasks"]] == ["a", "b", "c"]
    assert "stopped before its record" in board(env, "plan", "demo", "history").stdout
    again = board(env, "plan", "demo", "task", "d", "--title", "D", "--owner", "BoldBeta", "--why", "more", "--from", "CoolChief")
    assert "stopped half way" not in again.stderr  # once kept, the plan and its history agree
    # Its line says what that change did: a report takes the tasks from the history, and the viewer shows it.
    [recovered] = [entry for entry in history if entry["kind"] == "recovered"]
    assert [(edit["action"], edit["id"], edit["after"]["title"], edit["owner"]) for edit in recovered["edits"]] == [("add", "b", "B", "AceAlpha")]
    # A process that ended a step later: the history has the version, and no copy of it was kept.
    copy = max((folder / "plan-versions").iterdir())
    copy.unlink()
    board(env, "plan", "demo", "task", "d", "--status", "working", "--from", "CoolChief")
    assert copy.exists()


def test_a_tools_log_cannot_be_followed_through_a_hard_link(env, tmp_path):
    work, _ = team(env, tmp_path)
    log, alias = tmp_path / "a.log", tmp_path / "b.log"
    log.write_text("step 1\n")
    os.link(log, alias)
    board(env, "set", "demo", "AceAlpha", "--run", "a", "--log", str(log), "--put-by", "tool")
    follow = ("set", "demo", "BoldBeta", "--run", "b", "--log", str(alias))
    refused = board(env, *follow, check=False)
    assert refused.returncode and "one log cannot stand for two" in refused.stderr
    assert not roster_of(work)["BoldBeta"].get("runs")
    alias.unlink()
    alias.write_text("step 1\n")
    board(env, *follow)


def test_launch_stops_on_a_damaged_round_or_an_invalid_cap(env, tmp_path):
    work, _ = team(env, tmp_path)
    path = work / ".orrery-board" / "demo" / "rounds.json"
    marker = tmp_path / "started"
    command = ("launch", "demo", "BoldBeta", "--log", str(tmp_path / "b.log"), "--", "touch", str(marker))
    for bad in ('{"max_runs":1,', '[]', '{"max_runs":"1"}', '{"max_runs":true}', '{"max_runs":-1}', '{"max_runs":null}'):
        path.write_text(bad)
        stopped = board(env, *command, check=False)
        assert stopped.returncode and "rounds.json" in stopped.stderr and "nothing was started" in stopped.stderr
        assert not marker.exists() and path.read_text() == bad and not roster_of(work)["BoldBeta"].get("running")
    path.write_text('{"max_runs":0}')
    board(env, *command)


@pytest.mark.parametrize("name", [(), ("--run", "sample")])
def test_an_uncapped_launch_cannot_replace_a_live_process(env, tmp_path, name):
    work, _ = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    opts = ("demo", "AceAlpha", *name)
    board(env, "set", *opts, "--running", "first", "--pid", str(os.getpid()), "--log", str(tmp_path / "first.log"))
    before = roster_of(work)["AceAlpha"]
    marker = tmp_path / "started"
    result = board(env, "launch", *opts, "--log", str(tmp_path / "next.log"), "--", "touch", str(marker), check=False)
    assert result.returncode and "different --run" in result.stderr and not marker.exists()
    assert roster_of(work)["AceAlpha"] == before
    assert not (folder / "runs.jsonl").exists() or not (folder / "runs.jsonl").read_bytes()
    board(env, "launch", "demo", "AceAlpha", "--run", "other", "--log", str(tmp_path / "next.log"), "--", "true")
    assert "other" in roster_of(work)["AceAlpha"]["runs"]


def test_a_spare_slot_does_not_let_launch_hide_a_live_run(env, tmp_path):
    work, _ = team(env, tmp_path)
    board(env, "rounds", "demo", "--max-runs", "2", "--from", "CoolChief")
    board(env, "set", "demo", "AceAlpha", "--run", "fit", "--running", "one", "--pid", str(os.getpid()),
          "--log", str(tmp_path / "one"))
    marker = tmp_path / "started"
    second = board(env, "launch", "demo", "AceAlpha", "--run", "fit", "--log", str(tmp_path / "two"),
                   "--", "touch", str(marker), check=False)
    assert second.returncode and "stop your own first" in second.stderr and not marker.exists()
    assert roster_of(work)["AceAlpha"]["runs"]["fit"]["pid"] == os.getpid()
    board(env, "launch", "demo", "AceAlpha", "--run", "other", "--log", str(tmp_path / "two"), "--", "true")
    assert set(roster_of(work)["AceAlpha"]["runs"]) == {"fit", "other"}


def test_the_coordinator_says_how_many_runs_go_at_once_and_launch_keeps_to_it(env, tmp_path):
    """Ruby's 4th proposal (12-24): a team was kept to so many runs at once by its brief alone. rounds --max-runs puts it
    on the board (the coordinator's or the owner's to set), and launch starts no more meanwhile."""
    work, _fake = team(env, tmp_path)
    folder, ace, beta = work / ".orrery-board" / "demo", dict(env, AGENT_NAME="AceAlpha"), dict(env, AGENT_NAME="BoldBeta")
    refused = board(ace, "rounds", "demo", "--max-runs", "1", "--from", "AceAlpha", check=False)
    assert refused.returncode != 0 and "the coordinator's or the owner's" in refused.stderr
    assert "at most 1 run at once on this Mac" in board(env, "rounds", "demo", "--max-runs", "1", "--from", "CoolChief").stdout
    assert json.loads((folder / "rounds.json").read_text())["max_runs"] == 1
    board(ace, "launch", "demo", "AceAlpha", "--run", "a", "--log", str(tmp_path / "a.log"), "--", "sleep", "30")
    held = board(beta, "launch", "demo", "BoldBeta", "--log", str(tmp_path / "b.log"), "--", "true", check=False)
    assert held.returncode != 0 and "at most 1 run going at once" in held.stderr and "(AceAlpha a)" in held.stderr
    assert "Nothing was started" in held.stderr and not json.loads((folder / "members.json").read_text())["members"]["BoldBeta"].get("running")
    # Under its own name on another log it would go on beside the first, which nothing counted any more.
    again = board(ace, "launch", "demo", "AceAlpha", "--run", "a", "--log", str(tmp_path / "a2.log"), "--", "true", check=False)
    assert again.returncode != 0 and "stop your own first" in again.stderr and "stop your own first" not in held.stderr
    assert "runs on demo now: 1 (at most 1 at once on this Mac)" in board(env, "runs", "demo").stdout
    for others in (("--every", "30"), ("--start",), ("--stop", "--force"), ("--ack", "AceAlpha", "5")):  # not passed over without a word
        both = board(env, "rounds", "demo", "--max-runs", "3", *others, "--from", "CoolChief", check=False)
        assert both.returncode != 0 and "nothing was changed" in both.stderr
    assert {key: value for key, value in json.loads((folder / "rounds.json").read_text()).items() if key in ("max_runs", "every", "stopped")} == {"max_runs": 1}
    pid = json.loads((folder / "members.json").read_text())["members"]["AceAlpha"]["runs"]["a"]["pid"]
    subprocess.run(["kill", "-TERM", "-%d" % pid], check=True)
    for _ in range(50):
        if subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode:
            break
        time.sleep(0.1)
    board(beta, "launch", "demo", "BoldBeta", "--log", str(tmp_path / "b.log"), "--", "true")  # one that is over is no run going
    assert "no limit" in board(env, "rounds", "demo", "--max-runs", "0", "--from", "CoolChief").stdout
    assert "max_runs" not in json.loads((folder / "rounds.json").read_text())


def test_launch_starts_nothing_on_a_board_closed_and_opened_again_since_it_read_it(env, tmp_path, monkeypatch):
    """O09 of the overall review (12-24): between launch's first read of the board and its start, the board was closed and
    opened again; the old request then ran (a test's true), and went on the roster."""
    work, _fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    monkeypatch.setenv("AGENT_NAME", "AceAlpha")
    cli, folder, marker = cli_module(), work / ".orrery-board" / "demo", tmp_path / "ran"
    real, calls = cli.process_start, []

    def meanwhile(pid):  # launch checks that ps runs before it takes the lock: the close and the reopen come just then
        if not calls:
            board(env, "close", "demo", "--why", "a pause", "--from", "CoolChief")
            board(env, "reopen", "demo", "--why", "on again", "--from", "CoolChief")
        calls.append(pid)
        return real(pid)
    monkeypatch.setattr(cli, "process_start", meanwhile)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["launch", "demo", "AceAlpha", "--log", str(tmp_path / "run.log"), "--", "touch", str(marker)])
    assert "closed and opened again meanwhile" in str(stopped.value) and "nothing was started" in str(stopped.value)
    time.sleep(0.5)
    assert not marker.exists() and not json.loads((folder / "members.json").read_text())["members"]["AceAlpha"].get("running")


def test_a_closed_output_pipe_leaves_finished_runs_on_the_roster(env, tmp_path):
    work, fake = team(env, tmp_path)
    for name in ("fit", "opt"):
        log = tmp_path / name
        log.write_text("ALL_DONE exit=0\n")
        board(env, "set", "demo", "AceAlpha", "--run", name, "--log", str(log))
    ace = dict(env, AGENT_NAME="AceAlpha")
    post = ("members", "demo", "--from", "AceAlpha", "--subject", "done", "--to", "CoolChief")
    read, write = os.pipe()
    os.close(read)
    try:
        result = subprocess.run([PYTHON, str(CLI), *post], env=ace, stdout=write, stderr=subprocess.PIPE, timeout=15)
    finally:
        os.close(write)
    assert result.returncode and set(roster_of(work)["AceAlpha"]["runs"]) == {"fit", "opt"}
    assert b"cannot write the post" in result.stderr and b"Traceback" not in result.stderr
    fake.messages = post_rows(40, "AceAlpha", {"CoolChief": "to"}, "[demo] done", "earlier", 0)
    assert json.loads(board(ace, *post).stdout)["to"] == ["CoolChief"]
    assert set(roster_of(work)["AceAlpha"]["runs"]) == {"fit", "opt"}
    fake.messages += post_rows(41, "AceAlpha", {"CoolChief": "to"}, "[demo] done", "sent", 0)
    board(ace, "plan", "demo")
    assert not roster_of(work)["AceAlpha"].get("runs")


@pytest.mark.parametrize("check", ["rounds", "author"])
def test_a_successful_run_waits_for_its_actual_post_on_this_mail(env, tmp_path, check):
    work, fake = team(env, tmp_path)
    fake.instance, fake.topic_api = "instance-a", True
    ace = dict(env, AGENT_NAME="AceAlpha")
    log, body = tmp_path / "sample.log", tmp_path / "message.txt"
    log.write_text("ALL_DONE exit=0\n")
    body.write_text("finished sample\n")
    board(env, "set", "demo", "AceAlpha", "--run", "sample", "--log", str(log))
    pending = lambda: "sample" in (roster_of(work)["AceAlpha"].get("runs") or {})
    subject = "[demo] results"
    posted = lambda n, who, words: post_rows(n, who, {"CoolChief": "to"}, subject, words, 0)
    fake.messages = posted(100, "AceAlpha", "finished sample")
    made = board(ace, "members", "demo", "--subject", "results", "--body-file", str(body), "--to", "CoolChief")
    assert json.loads(made.stdout)["subject"] == subject and pending()
    fake.messages += posted(101, "BoldBeta", "finished sample") + posted(102, "AceAlpha", "different")
    fake.messages += post_rows(103, "AceAlpha", {"CoolChief": "to"}, "[demo] unrelated", "finished sample", 0)
    def look():
        return (board(env, "rounds", "demo", "--from", "CoolChief", "--json")
                if check == "rounds" else board(ace, "plan", "demo"))
    look()
    assert pending()
    fake.messages += posted(104, "AceAlpha", "finished sample")
    if check == "rounds":
        assert not [i for i in json.loads(look().stdout)["items"] if i["code"] in ("run_ended", "run_exited")]
    else:
        look()
    assert not pending()
    look()
    [entry] = (work / ".orrery-board" / "demo" / "runs.jsonl").read_text().splitlines()
    assert json.loads(entry)["exit"] == 0 and json.loads(entry)["reported_post"] == 104


def test_retrying_a_run_confirmation_after_the_history_write_does_not_record_it_twice(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance, fake.topic_api = "instance-a", True
    ace = dict(env, AGENT_NAME="AceAlpha")
    log = tmp_path / "sample.log"
    log.write_text("ALL_DONE exit=0\n")
    board(env, "set", "demo", "AceAlpha", "--run", "sample", "--log", str(log))
    subject = members(ace, "--subject", "results", "--to", "CoolChief")["subject"]
    fake.messages = post_rows(104, "AceAlpha", {"CoolChief": "to"}, subject, "sample result", 0)
    script = """
import os, runpy, sys
from pathlib import Path
main = runpy.run_path(sys.argv[1])['main']
write = main.__globals__['write_json']
def interrupt(path, data):
    if Path(path).name == 'members.json':
        os._exit(91)
    write(path, data)
main.__globals__['write_json'] = interrupt
main(['plan', 'demo'])
"""
    cut = subprocess.run([PYTHON, "-B", "-c", script, str(CLI)], env=ace, capture_output=True, timeout=10)
    assert cut.returncode == 91, cut.stderr
    history = work / ".orrery-board" / "demo" / "runs.jsonl"
    [entry] = history.read_text().splitlines()
    assert json.loads(entry)["reported_post"] == 104
    assert "sample" in roster_of(work)["AceAlpha"]["runs"]
    fake.messages += post_rows(105, "AceAlpha", {"CoolChief": "to"}, subject, "another copy", 0)
    board(ace, "plan", "demo")
    assert not roster_of(work)["AceAlpha"].get("runs")
    assert history.read_text().splitlines() == [entry]


def test_a_run_awaits_its_own_addressees_and_mail_even_when_a_cached_post_matches(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance, fake.topic_api = "source", True
    ace = dict(env, AGENT_NAME="AceAlpha")
    log = tmp_path / "run.log"
    log.write_text("ALL_DONE exit=0\n")
    board(env, "set", "demo", "AceAlpha", "--running", "sample", "--log", str(log))
    pending = lambda: roster_of(work)["AceAlpha"].get("running") == "sample"
    draft = ("members", "demo", "--subject", "result", "--to", "CoolChief")
    subject = json.loads(board(ace, *draft).stdout)["subject"]
    sent = lambda n: post_rows(n, "AceAlpha", {"CoolChief": "to"}, subject, "done", 0)
    fake.messages = post_rows(101, "AceAlpha", {"BoldBeta": "to", "CoolChief": "bcc"}, subject, "done", 0)
    board(ace, "plan", "demo")
    assert pending()
    fake.messages = sent(102)
    board(env, "posts", "demo", "--json")  # populate the cache without a command by the author
    fake.topic_soft_fail = True
    board(ace, "plan", "demo")
    assert pending()
    fake.messages, fake.topic_soft_fail = [], False
    board(ace, "plan", "demo")
    assert pending()  # only a cached copy
    fake.instance, fake.messages = "destination", sent(103)
    board(env, "rebind", "demo", "--from", "CoolChief")
    board(ace, "plan", "demo")
    assert pending()  # matching post on another Mail
    board(ace, *draft)
    assert pending()
    fake.messages += sent(104)
    board(ace, "plan", "demo")
    assert not pending()


def test_a_post_that_could_not_be_made_takes_no_run_off_the_roster(env, tmp_path):
    """O08 of the overall review (12-24): AceAlpha's two runs had ended well; its post to a name not on the board failed
    (exit 1, nothing on stdout), and both runs left its line all the same, so nothing asked after their results."""
    work, _fake = team(env, tmp_path)
    folder, ace = work / ".orrery-board" / "demo", dict(env, AGENT_NAME="AceAlpha", CLAUDE_CODE_SESSION_ID="abc-1")
    runs = lambda: sorted(json.loads((folder / "members.json").read_text())["members"]["AceAlpha"].get("runs") or {})
    for name in ("fit", "opt"):
        log, process = tmp_path / (name + ".log"), subprocess.Popen(["sleep", "60"])
        log.write_text("step 1\n")
        board(env, "set", "demo", "AceAlpha", "--run", name, "--log", str(log), "--pid", str(process.pid))
        process.kill()
        process.wait()
        with open(log, "a") as out:
            out.write("ALL_DONE exit=0\n")
    shell = tmp_path / "abc-1" / "tasks" / "x.output"  # where Claude Code's shell puts what a command says: it is heard
    shell.parent.mkdir(parents=True)
    post = ("members", "demo", "--from", "AceAlpha", "--subject", "@CoolChief both are done")

    def said(*more):
        with open(shell, "w") as out:
            done = subprocess.run([PYTHON, str(CLI), *post, *more], env=ace, stdout=subprocess.PIPE, stderr=out, text=True, timeout=60)
        return done, shell.read_text()
    failed, words = said("--to", "AbsentName")
    assert failed.returncode != 0 and failed.stdout == "" and "not on board demo: AbsentName" in words
    assert runs() == ["fit", "opt"]  # still on its line, for their results to be asked after
    made, words = said("--to", "CoolChief")
    assert made.returncode == 0 and json.loads(made.stdout)["to"] == ["CoolChief"] and words.count("seen in Mail") == 2
    assert runs() == ["fit", "opt"]
    _fake.messages = post_rows(42, "AceAlpha", {"CoolChief": "to"}, json.loads(made.stdout)["subject"], "results", 0)
    board(ace, "plan", "demo")
    assert runs() == []


def test_a_leading_dash_in_a_run_name_survives_the_suggested_command(env, tmp_path):
    import shlex
    work, _ = team(env, tmp_path)
    name = "-fit 2's"
    with subprocess.Popen(["sleep", "20"]) as process:
        try:
            board(env, "set", "demo", "AceAlpha", "--run=" + name, "--running", "fit", "--pid", str(process.pid))
        finally:
            process.terminate()
    items = json.loads(board(env, "rounds", "demo", "--json", "--from", "CoolChief").stdout)["items"]
    action = next(i["action"] for i in items if i["agent"] == "AceAlpha" and i["code"].startswith("run_"))
    command = action[action.index("(set") + 1:action.rindex(")")]
    words = shlex.split(command)
    assert words[1] == "--run=" + name
    board(env, "set", "demo", "AceAlpha", *words[1:])
    assert name not in roster_of(work)["AceAlpha"].get("runs", {})


def test_a_run_name_with_a_space_is_one_word_in_the_commands_the_board_shows(env, tmp_path):
    """O20 of the overall review (12-24): a run named "fit 2" was shown as set --run fit 2 --running '', which a shell
    takes as two words: the command failed, and the run stayed."""
    work, _fake = team(env, tmp_path)
    process = subprocess.Popen(["sleep", "60"])
    board(env, "set", "demo", "AceAlpha", "--run", "fit 2", "--running", "fit", "--pid", str(process.pid))
    process.kill()
    process.wait()
    items = json.loads(board(env, "rounds", "demo", "--json", "--from", "CoolChief").stdout)["items"]
    action = next(item["action"] for item in items if item["agent"] == "AceAlpha" and item["code"].startswith("run_"))
    command = action[action.index("(set") + 1:action.rindex(")")]
    import shlex
    words = shlex.split(command)
    assert words[words.index("--run") + 1] == "fit 2"
    board(env, "set", "demo", "AceAlpha", *words[1:])  # as shown, with the board and the member before it
    assert "fit 2" not in (json.loads((work / ".orrery-board" / "demo" / "members.json").read_text())["members"]["AceAlpha"].get("runs") or {})


def test_invalid_history_ids_and_post_numbers_cannot_feed_a_report_or_an_edit(env, tmp_path, monkeypatch):
    work, _ = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    folder, chief = work / ".orrery-board" / "demo", ("--from", "CoolChief")
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", *chief)
    cli, file = cli_module(), folder / "plan-history.jsonl"
    good = file.read_text()
    bad = [dict(kind="change", edits=[dict(kind=kind, id=ident, after=dict(title="x"))])
           for kind, ident in (("task", ["x"]), ("thread", {}), ("task", None))]
    bad += [dict(kind="link", post=[51]), dict(kind="unlink", post=True), dict(kind="link", post=0)]
    file.write_text(good + "".join(json.dumps(dict(row, at=cli.now(), version=2, seq=20+i)) + "\n" for i, row in enumerate(bad)))
    start = len(good.splitlines()) + 1
    assert cli.history_entries(folder)[1] == list(range(start, start + len(bad)))
    before = file.read_bytes()
    refused = board(env, "plan", "demo", "task", "new", "--title", "N", *chief, check=False)
    assert refused.returncode and "no record" in refused.stderr and file.read_bytes() == before
    from test_report import REPORT
    assert [task["id"] for task in REPORT.gather(cli, "demo", False).live] == ["a"]
    file.write_text(good)
    refused = board(env, "plan", "demo", "link", "--version", "2", "--post", "0", "--force", *chief, check=False)
    assert refused.returncode and file.read_text() == good


def test_a_history_line_that_is_no_record_is_named_and_stops_only_what_writes_from_it(env, tmp_path):
    """O19 of the overall review (12-24): one line of null at the end of plan-history.jsonl, valid JSON, and plan history,
    plan task and status --json all stopped with an AttributeError."""
    work, _fake = team(env, tmp_path)
    folder, chief = work / ".orrery-board" / "demo", ("--from", "CoolChief")
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", *chief)
    history = folder / "plan-history.jsonl"
    lines = len(history.read_text().splitlines())
    with open(history, "a") as out:
        out.write("null\n" + json.dumps({"kind": "change", "edits": "x"}) + "\n"
                  + json.dumps({"kind": "change", "edits": [{"kind": "task", "id": "a", "after": "x"}]}) + "\n" + '{"kind": "change", "ed\n')  # and a cut write
    shown = board(env, "plan", "demo", "history")
    assert "lines %d, %d, %d are no record the board writes" % (lines + 1, lines + 2, lines + 3) in shown.stderr and "A" in shown.stdout
    assert board(env, "status", "demo", "--json").returncode == 0
    refused = board(env, "plan", "demo", "task", "b", "--title", "B", "--owner", "BoldBeta", *chief, check=False)
    assert refused.returncode != 0 and "Nothing was changed" in refused.stderr and "line" in refused.stderr
    assert [task["id"] for task in json.loads((folder / "plan.json").read_text())["tasks"]] == ["a"]
    history.write_text("".join(history.read_text().splitlines(keepends=True)[:lines]) + '{"kind": "change", "ed\n')
    board(env, "plan", "demo", "task", "b", "--title", "B", "--owner", "BoldBeta", *chief)  # a cut write alone holds nothing up


def test_a_helper_that_takes_the_task_over_is_no_longer_its_helper(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "t1", "--title", "T1", "--owner", "AceAlpha", "--helpers", "BoldBeta",
          "--from", "CoolChief")
    board(env, "handover", "demo", "AceAlpha", "BoldBeta", "--from", "CoolChief", "--no-annotate")
    task = json.loads((work / ".orrery-board" / "demo" / "plan.json").read_text())["tasks"][0]
    assert task["owner"] == "BoldBeta" and "BoldBeta" not in (task.get("helpers") or [])


def test_the_note_on_anothers_task_status_comes_only_when_it_changed(env, tmp_path):
    _work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "t1", "--title", "T1", "--owner", "AceAlpha", "--from", "CoolChief")
    assert "which AceAlpha owns" not in board(env, "plan", "demo", "task", "t1", "--status", "todo", "--from", "BoldBeta").stderr
    result = board(env, "plan", "demo", "task", "t1", "--status", "dropped", "--why", "nope", "--from", "BoldBeta", check=False)
    assert result.returncode != 0 and "which AceAlpha owns" not in result.stderr


def test_announce_to_all_with_a_name_is_checked_as_recipients_reads_it(env, tmp_path):
    work, _fake = team(env, tmp_path)
    result = board(env, "plan", "demo", "task", "t1", "--title", "T1", "--owner", "AceAlpha", "--announce",
                   "--to", "all,AceAlpha", "--from", "CoolChief", check=False)
    assert result.returncode != 0
    assert json.loads((work / ".orrery-board" / "demo" / "plan.json").read_text())["version"] == 1


# ── round 3, SandyFeynman's REVIEW-r3 ──

def test_a_handover_on_a_plan_from_before_versions_keeps_the_board_readable(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    folder = work / ".orrery-board" / "demo"
    plan = json.loads((folder / "plan.json").read_text())
    plan.pop("version")
    (folder / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (folder / "plan-history.jsonl").unlink()
    shutil.rmtree(folder / "plan-versions")
    board(env, "handover", "demo", "AceAlpha", "NewNova", "--from", "CoolChief", "--no-annotate")
    assert board(env, "status", "demo").returncode == 0
    assert json.loads((folder / "plan.json").read_text())["tasks"][0]["owner"] == "NewNova"


def test_a_mail_move_does_not_retarget_old_brief_or_history_references(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "source"
    chief = ("--from", "CoolChief")
    def posts(label):
        return post_rows(101, "CoolChief", {"AceAlpha": "to"}, "[demo] old", label, 1)
    fake.messages = posts("source-only text")
    board(env, "plan", "demo", "task", "a", "--title", "sample", "--owner", "AceAlpha", "--note", "see #101", *chief)
    board(env, "plan", "demo", "link", "--post", "101", "--force", *chief)
    board(env, "set", "demo", "AceAlpha", "--task", "also #101")
    brief = lambda: board(env, "brief", "demo", "AceAlpha").stdout
    assert "source-only text" in brief()
    fake.instance, fake.messages = "destination", posts("unrelated replacement")
    board(env, "rebind", "demo", *chief)
    before = brief()
    assert "unrelated replacement" not in before and "旧 Mail" in before and "#101" in before
    assert "#101, earlier Mail" in board(env, "plan", "demo", "history").stdout
    fake.messages += post_rows(102, "CoolChief", {"AceAlpha": "to"}, "[demo] new", "genuine new text", 0)
    board(env, "plan", "demo", "task", "a", "--note", "see #101 and #102", *chief)
    board(env, "set", "demo", "AceAlpha", "--task", "#101 and #102")
    now = brief()
    assert "unrelated replacement" not in now and "genuine new text" in now
    diff = board(env, "plan", "demo", "diff", "2").stdout
    assert "post_sources" not in diff and "#102" in diff
    board(env, "plan", "demo", "link", "--post", "102", "--force", *chief)
    entries = [e for e in reversed(json.loads(board(env, "plan", "demo", "history", "--json").stdout)) if e["kind"] == "link"]
    assert len(entries) == 2 and not entries[0].get("post_mail") and entries[1].get("post_mail")
    if shutil.which("node"):
        page = (ROOT / "viewer" / "index.html").read_text()
        part = re.search(r"function historyPost\(.*?\n\}", page, re.S)[0]
        record = json.loads((work / ".orrery-board" / "demo" / "board.json").read_text())
        script = "const T = {oldMail:'old'};\n" + part + "\nconsole.log(JSON.stringify(%s.map(e=>historyPost(e,%s))));" % (
            json.dumps(entries), json.dumps(record))
        old, fresh = json.loads(subprocess.run(["node", "-e", script], check=True, text=True, capture_output=True).stdout)
        assert "data-post" not in old and "#101" in old and 'data-post="102"' in fresh


def test_rebinding_preserves_the_run_cap_but_forgets_the_previous_mails_cursor(env, tmp_path):
    work, fake = team(env, tmp_path)
    record = work / ".orrery-board" / "demo" / "rounds.json"
    fake.instance = "mail-a"
    board(env, "rounds", "demo", "--max-runs", "1", "--from", "CoolChief")
    original = json.loads(record.read_text())
    record.write_text(json.dumps(dict(original, seen=["old"], posts_read_at="old")))
    board(env, "set", "demo", "AceAlpha", "--running", "fit", "--pid", str(os.getpid()))
    fake.instance = "mail-b"
    board(env, "rebind", "demo", "--from", "owner")
    fresh = json.loads(record.read_text())
    assert all(fresh.get(k) == original[k] for k in ("max_runs", "max_runs_set_by", "max_runs_set_at"))
    assert "seen" not in fresh and "posts_read_at" not in fresh
    other = board(env, "launch", "demo", "BoldBeta", "--log", str(tmp_path / "b.log"), "--", "true", check=False)
    assert other.returncode and "at most 1 run" in other.stderr


def test_a_round_begun_before_a_rebind_does_not_save_over_the_new_mails_record(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    board(env, "rounds", "demo", "--quota", "on", "--from", "CoolChief")
    fired = []

    def rebind_meanwhile(path):
        if path == "/api/quotas" and not fired:
            fired.append(path)
            fake.instance = "instance-b"
            board(env, "rebind", "demo", "--from", "CoolChief")
    fake.on_get = rebind_meanwhile
    board(env, "rounds", "demo", "--from", "CoolChief", check=False)
    assert fired and "last" not in json.loads((work / ".orrery-board" / "demo" / "rounds.json").read_text())


def test_an_announcement_whose_member_left_while_its_body_came_saves_nothing(env, tmp_path):
    work, _fake = team(env, tmp_path)
    fifo = tmp_path / "body"
    os.mkfifo(str(fifo))
    process = subprocess.Popen([PYTHON, str(CLI), "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha",
                                "--announce", "--to", "AceAlpha", "--body-file", str(fifo), "--from", "CoolChief"],
                               env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.0)
    board(env, "set", "demo", "AceAlpha", "--desired", "left")
    with open(str(fifo), "w") as out:
        out.write("please do A")
    _out, err = process.communicate(timeout=60)
    assert process.returncode != 0 and "not on board" in err
    assert json.loads((work / ".orrery-board" / "demo" / "plan.json").read_text())["version"] == 1


def test_an_init_whose_kept_versions_cannot_be_written_makes_nothing_to_take_over(env, tmp_path):
    work = tmp_path / "work"
    folder = work / ".orrery-board" / "other"
    (folder / "plan-versions").mkdir(parents=True)
    (folder / "plan-versions").chmod(0o555)
    try:
        result = board(env, "init", "other", "--dir", str(work), "--goal", "first", "--coordinator", "OldChief",
                       "--no-annotate", check=False)
    finally:
        (folder / "plan-versions").chmod(0o755)
    assert result.returncode != 0 and not (folder / "plan.json").exists() and not (folder / "members.json").exists()
    board(env, "init", "other", "--dir", str(work), "--goal", "new", "--coordinator", "NewChief", "--no-annotate")
    assert json.loads((folder / "plan.json").read_text())["goal"] == "new"


def test_a_question_seen_right_after_a_resume_stands_when_the_last_look_cannot_tell(env, tmp_path):
    _work, fake = team(env, tmp_path, live("CoolChief"), stopped("AceAlpha", program="claude-code"), live("BoldBeta"))
    fake.after_resume["AceAlpha"] = {"act_state": "ask"}
    asked = []

    def unknown_at_the_last_look(path):
        if path == "/api/agents":
            asked.append(path)
            if len(asked) == 3:
                fake.rows["AceAlpha"]["act_state"] = None
    fake.on_get = unknown_at_the_last_look
    result = board(env, "resume", "demo", "--only", "AceAlpha", "--from", "CoolChief", check=False)
    assert "question   AceAlpha" in result.stdout and "--to AceAlpha" not in result.stdout


def test_print_gives_the_post_for_whoever_prints_it(env, tmp_path):
    _work, _fake = team(env, tmp_path, live("CoolChief", parent_agent="Owner"), live("AceAlpha"), live("BoldBeta"))
    board(env, "mail-wake", "on")
    board(env, "close", "demo", "--why", "done", "--from", "owner")
    message = json.loads(board(env, "close", "demo", "--print", "--from", "CoolChief").stdout)
    assert message["to"] == ["CoolChief"] and message["wake"] == "none"


def test_plan_apply_tells_when_it_set_anothers_task_status(env, tmp_path):
    _work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"tasks": [{"id": "a", "status": "done"}]}), encoding="utf-8")
    result = board(env, "plan", "demo", "apply", str(spec), "--why", "substitute", "--from", "BoldBeta")
    assert "owned by others" in result.stderr


def test_a_copy_of_a_kept_version_is_not_a_newer_version(env, tmp_path):
    work, _fake = team(env, tmp_path)
    board(env, "plan", "demo", "task", "a", "--title", "A", "--owner", "AceAlpha", "--from", "CoolChief")
    versions = work / ".orrery-board" / "demo" / "plan-versions"
    shutil.copy(str(versions / "v0002.json.gz"), str(versions / "v0009.json.gz.bak"))
    board(env, "plan", "demo", "task", "a", "--status", "working", "--from", "CoolChief")


@pytest.mark.skipif(sys.platform != "darwin", reason="serve --autostart writes a macOS LaunchAgent")
def test_serve_autostart_starts_the_earlier_one_again_when_its_file_could_not_be_rewritten(env, tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    calls = tmp_path / "launchctl.log"
    launchctl = tools / "launchctl"
    launchctl.write_text("#!/bin/sh\necho \"$1\" >> '%s'\nexit 0\n" % calls)
    launchctl.chmod(0o755)
    env["PATH"] = "%s:%s" % (tools, env["PATH"])
    import socket
    with socket.socket() as spare:
        spare.bind(("127.0.0.1", 0))
        port = spare.getsockname()[1]
    agents = Path(env["HOME"]) / "Library" / "LaunchAgents"
    board(env, "serve", "--port", str(port), "--autostart")
    calls.write_text("")
    agents.chmod(0o555)
    try:
        result = board(env, "serve", "--port", str(port), "--with", "Other", "--autostart", check=False)
    finally:
        agents.chmod(0o755)
    assert result.returncode != 0 and calls.read_text().split() == ["bootout", "bootstrap"]


# ── BoardWatcher, as the board sees it: an opt-in patrol whose state the CLI and the viewer only read ──

WATCHED_INSTANCE = "0b0a7c1e-1111-4222-8333-444455556666"  # the ORRERY Mail instance the watcher was enrolled on
OTHER_INSTANCE = "9f9e9d9c-5555-4666-8777-888899990000"  # another Mail (a database made again, another Mac)


def watched_team(env, tmp_path):
    """team() on a dashboard that serves the Mail instance the watcher watches (it works in instance scope only)."""
    work, fake = team(env, tmp_path)
    fake.instance, fake.topic_api = WATCHED_INSTANCE, True  # instance scope, and the topic API (ORRERY API 80)
    for number, row in enumerate(sorted(fake.rows.values(), key=lambda row: row["name"]), start=1):
        # as an instance-scope dashboard gives a member bound to its Mail identity (dashboard/server.py)
        row.setdefault("mail_linked", True)
        row.setdefault("mail_agent_id", number)
        row.setdefault("observation", {"state": "observed", "reason": None})
    return work, fake


def watcher_event(key, code, state, agent="AceAlpha", route="direct", stamp=None, **extra):
    """(filed under, event) as bin/boardwatcher.py keeps an event: filed under the digest of its key and stamp."""
    import hashlib
    event = dict({"id": "0123456789abcdef", "key": key, "code": code, "state": state, "agent": agent, "route": route,
                  "stamp": stamp, "since": time.time() - 60, "action": "look"}, **extra)
    return hashlib.sha256(json.dumps([key, stamp], sort_keys=True).encode()).hexdigest()[:20], event


def watcher_state(env, mode, mark=True, **extra):
    """Write the watcher's own record for board demo as bin/boardwatcher.py keeps it (private: 0700 and 0600; the
    credential is owner.json, not here), and the board's mark of it (watcher.json in the folder team() made). A marked
    board is on the watched Mail instance: a first round records it, and it is written here if the board has none."""
    folder = Path(env["HOME"]) / ".config" / "orrery-board-watcher-v2" / "demo"
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    state = {"version": 3, "scope": "instance", "board": "demo", "mode": mode, "changed": time.time() - 60,
             "interval": 1800, "timeout": 1800, "events": {}, "pending": {}, "history": [],
             "last_ok": time.time() - 30, "failures": 0}
    state.update(extra)
    path = folder / "patrol.json"
    state.setdefault("targets", {"CoolChief": 3})  # the coordinator's Mail number, as watched_team() numbers the rows
    state.setdefault("root", str((Path(env["HOME"]).parent / "work").resolve()))  # the board team() made
    state.setdefault("instance", WATCHED_INSTANCE)
    board_file = Path(env["HOME"]).parent / "work" / ".orrery-board" / "demo" / "board.json"
    record = json.loads(board_file.read_text())
    state.setdefault("created", record["created_at"])
    path.write_text(json.dumps(state))
    path.chmod(0o600)
    if mark:
        if "mail_instance_id" not in record:
            board_file.write_text(json.dumps(dict(record, mail_instance_id=WATCHED_INSTANCE), indent=2))
        (board_file.parent / "watcher.json").write_text(json.dumps(
            {"version": 2, "scope": "instance", "instance": WATCHED_INSTANCE, "mode": mode, "changed": time.time()}))
    return path

def changes_reader(env):
    """The local viewer, including the read time returned on both a 200 and a 304."""
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    url = server.stdout.readline().split()[-1].rstrip("/")

    def read(mark=None, detail=False, tag=None):
        query = {"name": "demo", "since": json.dumps(mark)} if detail else {"since": json.dumps({"demo": mark})}
        request = urllib.request.Request(url + "/api/changes?" + urllib.parse.urlencode(query),
                                         headers={"If-None-Match": tag} if tag else {})
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return json.load(reply)["demo"], float(reply.headers["X-Board-Read-At"]), reply.headers["ETag"]
        except urllib.error.HTTPError as error:
            if error.code != 304:
                raise
            return None, float(error.headers["X-Board-Read-At"]), error.headers["ETag"]
    return server, read


def test_since_check_uses_the_visible_position_counts_once_and_never_asks_mail(env, tmp_path):
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    chief = ("--from", "CoolChief")

    def task(key, *args):
        board(env, "plan", "demo", "task", key, *args, *chief)

    task("was", "--title", "already done", "--status", "done", "--needs", "owner")
    task("work", "--title", "work")
    board(env, "decide", "demo", "--quote", "older", *chief)
    server, read = changes_reader(env)
    try:
        requests = []
        fake.on_get = requests.append
        first, at, tag = read()
        assert first["state"] == "first" and first["counts"] == {} and first["position"]
        assert read()[0] == first and read(tag=tag)[0] is None and read(tag=tag)[1] >= at
        assert not requests
        # These records arrive between reading the page and clicking. Even the same second and an
        # earlier end time count. A retry of the same run, and amending D1, are not new events.
        before = dict(first["position"], at=at)
        stamp = datetime.datetime.fromtimestamp(int(at), datetime.timezone.utc).isoformat()
        one = dict(agent="AceAlpha", at=stamp, ended=stamp, run="one", tail="ALL_DONE exit=0")
        two = dict(one, run="two", exit=1)
        unknown = dict(one, run="three", tail="no final result")
        (folder / "runs.jsonl").write_text("".join(json.dumps(row) + "\n" for row in [one, two, two, unknown]))
        task("work", "--status", "done")
        task("work", "--note", "still done")
        task("was", "--status", "working")
        task("other", "--title", "new", "--needs", "owner")
        task("other", "--note", "more")
        task("closed", "--title", "finished", "--status", "done", "--needs", "owner")
        board(env, "decide", "demo", "--amend", "D1", "--note", "correction", *chief)
        board(env, "decide", "demo", "--quote", "new", *chief)
        requests.clear()
        delta, instant, tag = read(before)
        assert delta["issues"] == {} and delta["counts"] == dict(done=2, owner=2, failed=1, success=1, unknown=1, decisions=1)
        assert read(before)[0] == delta and read(before, tag=tag)[0] is None
        detail = read(before, detail=True)[0]
        assert {item["id"] for item in detail["sources"]["owner"]} == {"was", "other"}
        assert [item["id"] for item in detail["sources"]["decisions"]] == ["D2"]
        assert detail["sources"]["failed"][0]["run"] == "two"
        after = dict(delta["position"], at=instant)
        assert not any(read(after)[0]["counts"].values()) and not requests
        with (folder / "runs.jsonl").open("a") as handle:
            handle.write(json.dumps(two) + "\n")
        assert read(after)[0]["counts"]["failed"] == 0
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_since_check_reaches_beyond_the_last_twenty_decisions_and_sixty_runs(env, tmp_path):
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    server, fetch = viewer(env)
    try:
        api = "/api/changes?name=demo"
        mark = dict(fetch(api)[1]["demo"]["position"], at=1)
        date = "2026-12-12T05:00:00Z"
        decisions = folder / "decisions.jsonl"
        original = [dict(at=date, id="D%d" % i, quote="choice %d" % i) for i in range(1, 24)]
        decisions.write_text("".join(json.dumps(row) + "\n" for row in original))
        (folder / "runs.jsonl").write_text("".join(
            json.dumps(dict(at=date, agent="AceAlpha", run="job%d" % i, exit=0)) + "\n" for i in range(62)))
        reply = fetch(api + "&" + urllib.parse.urlencode({"since": json.dumps(mark)}))[1]["demo"]
        assert reply["counts"]["success"] == 62 and reply["counts"]["decisions"] == 23
        retrieve = lambda source: fetch(api + "&source=" + reply["sources"][source][-1]["ref"])
        assert retrieve("success")[1]["run"] == "job0" and retrieve("decisions")[1]["quote"] == "choice 1"
        original[0]["quote"] = "not the same decision"
        decisions.write_text("".join(json.dumps(row) + "\n" for row in original))
        assert retrieve("decisions")[0] == 404
    finally:
        server.terminate()
        server.wait(timeout=10)


@pytest.mark.parametrize("kind", ["decisions", "runs"])
def test_since_check_distinguishes_still_absent_journals_from_lost_ones(env, tmp_path, kind):
    work, _ = team(env, tmp_path)
    path = work / ".orrery-board" / "demo" / (kind + ".jsonl")
    server, read = changes_reader(env)
    try:
        first, at, _ = read()
        assert first["state"] == "first" and first["issues"] == {"runs": "absent", "decisions": "absent"}
        checked = dict(first["position"], at=at)
        quiet = read(checked)[0]
        path.write_text("")  # even an empty file is distinct from a journal never created
        present, at, _ = read(checked)
        path.unlink()
        lost = read(dict(present["position"], at=at), detail=True)[0]
        assert lost["issues"].get(kind) == "missing" and lost["position"] is None
        unavailable = {"decisions"} if kind == "decisions" else {"failed", "success", "unknown"}
        assert unavailable.isdisjoint(lost["counts"])
        assert quiet["issues"] == {} and quiet["position"] == first["position"]
        assert quiet["counts"] == dict(owner=0, done=0, failed=0, unknown=0, success=0, decisions=0)
        assert present["issues"] == {} and lost["issues"] == {kind: "missing"}
        if shutil.which("node"):
            unchanged, missing = since_script("ja-JP", """
            const render = data => {
              const row = {b:{name:"demo"}, data};
              return [boardCard(row.b, true, row), checkSources(row)];
            };
            console.log(JSON.stringify([render(%s), render(%s)]));
            """ % (json.dumps(quiet), json.dumps(lost)))
            for html in unchanged:
                assert "変化なし" in html and "check-caution" not in html and "記録ファイルなし" not in html
            for html in missing:
                assert "記録が欠けています" in html and "記録ファイルなし" not in html
            assert "分かりません" in missing[0] and "bc-change more" not in missing[0]
            assert "check-caution" in missing[1]  # a warning on the board itself, muted on its card
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_since_check_reports_partial_history_instead_of_zero(env, tmp_path):
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    decisions, runs = folder / "decisions.jsonl", folder / "runs.jsonl"
    server, read = changes_reader(env)
    try:
        first, at, _ = read()
        assert first["issues"] == {"runs": "absent", "decisions": "absent"}
        before = dict(first["position"], at=at)
        original = dict(id="D1", at="2026-12-01T12:00:00Z", quote="A")
        decisions.write_text(json.dumps(original) + "\n")
        runs.write_text(json.dumps(dict(agent="A", at=original["at"], exit=0)) + "\n")
        complete, at, _ = read(before)
        mark = dict(complete["position"], at=at)
        decisions.write_text(json.dumps(dict(original, quote="replacement")) + "\n")
        runs.unlink()
        partial = read(mark)[0]
        assert partial["issues"] == {"runs": "missing", "decisions": "gap"}
        assert partial["counts"] == {"owner": 0, "done": 0} and partial["position"] is None
        runs.write_text("not JSON\n")
        decisions.write_text(json.dumps(dict(original, id="D3")) + "\n")
        history = folder / "plan-history.jsonl"
        history.write_text(history.read_text() + "{")
        broken = read(mark)[0]
        assert broken["counts"] == {} and set(broken["issues"]) == {"plan", "runs", "decisions"}
        history.unlink()
        assert read(mark)[0]["issues"]["plan"] == "missing"
        (folder / "plan.json").write_text('{"tasks":[]}')
        assert read(mark)[0]["issues"]["plan"] == "legacy"
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_since_check_starts_again_after_rebinding_and_omits_closed_boards(env, tmp_path):
    work, fake = team(env, tmp_path)
    path = work / ".orrery-board" / "demo" / "board.json"
    server, read = changes_reader(env)
    try:
        first, at, _ = read()
        mark = dict(first["position"], at=at)
        fake.instance = WATCHED_INSTANCE
        board(env, "rebind", "demo", "--from", "CoolChief")
        moved, at, _ = read(mark)
        assert moved["state"] == "moved" and moved["counts"] == {}
        assert moved["position"]["scope"] != mark["scope"]
        assert read(dict(moved["position"], at=at))[0]["state"] == "ready"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), closed={"at": "2026-12-27T18:30:00Z"})))
        assert read(mark)[0] == {"state": "closed"}
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_since_check_counts_finished_reports_only_on_the_board(env, tmp_path):
    import hashlib
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo" / "reports" / "2026-12-27"
    server, read = changes_reader(env)
    try:
        first, at, _ = read(detail=True)
        mark = dict(first["position"], at=at)
        home, checked, tag = read()
        folder.mkdir(parents=True)
        (folder / "report.md").write_text("# My report\n")
        assert read(mark, detail=True)[0]["counts"]["reports"] == 0
        (folder / "index.html").write_text("page")
        made = dict(title="My report", at="2026-12-27T17:00:00+09:00", sha256=hashlib.sha256(b"page").hexdigest())
        (folder / "made.json").write_text(json.dumps(made))
        os.utime(folder / "made.json", (checked + 2, checked + 2))  # written after a home check, begun before it
        assert read()[0] == home and read(tag=tag)[0] is None
        assert read(dict(home["position"], at=checked), detail=True)[0]["counts"]["reports"] == 1
        assert "report" not in json.dumps(read(mark)[0])
        finished, at, _ = read(mark, detail=True)
        assert finished["counts"]["reports"] == 1 and finished["sources"]["reports"][0]["id"] == folder.name
        assert read(dict(finished["position"], at=at), detail=True)[0]["counts"]["reports"] == 0
        (folder / "index.html").write_text("incomplete")
        assert read(mark, detail=True)[0]["issues"]["reports"] == "unreadable"
        (folder / "index.html").write_text("page")
        (folder / "made.json").write_text("{")
        bad = read(mark, detail=True)[0]
        assert "reports" not in bad["counts"] and "reports" in bad["issues"]
        # Preserved reports_at keeps a report published between two home checks visible when the board opens.
        (folder / "made.json").write_text(json.dumps(made))
        os.utime(folder / "made.json", (checked + 2, checked + 2))
        home_again = dict(home["position"], at=checked + 10, reports_at=checked)
        assert read(home_again, detail=True)[0]["counts"]["reports"] == 1
        assert read(dict(home_again, reports_at="bad"), detail=True)[0]["issues"]["reports"] == "unreadable"
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_archive_skips_live_lookups_and_changes_the_list_tag_in_both_directions(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief", act_state="work"))
    fake.topic_api = True
    fake.messages = post_rows(25, "CoolChief", {"AceAlpha": "to"}, "[demo] [owner] A note", "kept", 1)
    requests = []
    fake.on_get = requests.append
    owner = ("--from", "owner")
    board(env, "archive", "demo", "--open", *owner)
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stdout.readline().split()[-1].rstrip("/")

        def read(path="/api/boards", tag=None):
            request = urllib.request.Request(url + path, headers={"If-None-Match": tag} if tag else {})
            with urllib.request.urlopen(request, timeout=20) as reply:
                return json.load(reply), reply.headers["ETag"]

        data, tag = read()
        item, = data["boards"]
        assert item["archived"]["by"] == "owner" and item["goal"] == "ship it"
        assert not {"home", "live", "owner_calls", "finished"}.intersection(item)
        for path in ("/api/boards?menu=1", "/api/boards?archive=1"):
            assert read(path)[0]["boards"] == [item]
        for path in ("/api/changes?name=demo", "/api/changes?since=" + urllib.parse.quote('{"demo":null}')):
            assert read(path)[0]["demo"] == {"state": "archived"}
        assert not requests and fake.topic_calls == fake.edge_calls == 0
        # Opening a board explicitly still gives its contents. A warm topic avoids a background read.
        assert read("/api/board?name=demo&part=now")[0]["archived"] == item["archived"]
        assert read("/api/board?name=demo&part=record")[0]["plan"]["goal"] == "ship it"
        assert read("/api/posts?name=demo")[0]["posts"][0]["body"] == "kept"
        board(env, "unarchive", "demo", *owner)
        visible, after = read(tag=tag)
        active, = visible["boards"]
        assert after != tag and not active.get("archived") and "home" in active
        assert read("/api/boards?archive=1")[0]["boards"] == []
        assert not read("/api/board?name=demo&part=now")[0].get("archived")
        board(env, "archive", "demo", "--open", *owner)
        requests.clear()
        again, final = read(tag=after)
        assert final != after and again["boards"][0]["archived"] and not requests
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_archive_in_a_mixed_list_skips_the_board_before_mail_activity_or_home(env, tmp_path, monkeypatch):
    work, _ = team(env, tmp_path)
    board(env, "init", "other", "--dir", str(work), "--goal", "new", "--no-annotate")
    board(env, "archive", "demo", "--from", "owner", "--open")
    cli = cli_module()
    monkeypatch.setenv("ORRERY_BOARD_HOME", env["ORRERY_BOARD_HOME"])
    instance, bound, activity = Mock(return_value=(True, None)), Mock(), Mock()
    monkeypatch.setattr(cli, "dashboard_instance", instance)
    monkeypatch.setattr(cli, "bound_instance", bound)
    monkeypatch.setattr(cli, "board_activity", activity)
    live_rows, home, mail = Mock(return_value={}), Mock(return_value={}), Mock()
    visible = cli.board_list(live_rows, mail, home=home)
    assert [(r["name"], bool(r.get("archived"))) for r in visible] == [("demo", True), ("other", False)]
    for operation, board_index in ((bound, 1), (activity, 2), (home, 1)):
        assert operation.call_count == 1 and operation.call_args[0][board_index]["name"] == "other"
    assert cli.board_list(live_rows, mail, home=home, archive_only=True) == [visible[0]]
    assert live_rows.call_count == instance.call_count == 1 and not mail.called


def test_archive_keeps_an_unreadable_board_and_its_error_out_of_the_live_list(env, tmp_path):
    work, fake = team(env, tmp_path)
    path = work / ".orrery-board" / "demo" / "board.json"
    original = path.read_bytes()
    path.unlink()
    server, fetch = viewer(env)
    try:
        error, = fetch("/api/boards")[1]["boards"]
        assert "missing" in error["error"] and not error.get("archived")
        board(env, "archive", "demo", "--from", "owner")
        saved, = fetch("/api/boards")[1]["boards"]
        assert saved["archived"]["by"] == "owner" and saved["error"] == error["error"] and not path.exists()
        assert fetch("/api/boards?archive=1")[1]["boards"] == [saved]
        assert fetch("/api/changes?name=demo")[1]["demo"] == {"state": "archived"}
        assert "[archived]" in board(env, "list").stdout
        path.write_bytes(original)  # now known to be open, and the owner never specified --open
        assert not fetch("/api/boards?menu=1")[1]["boards"][0].get("archived")
        path.write_text("{")
        assert "not valid JSON" in fetch("/api/boards?archive=1")[1]["boards"][0]["error"]
        assert fetch("/api/changes?name=demo")[1]["demo"] == {"state": "archived"}
        board(env, "unarchive", "demo", "--from", "owner")
        assert not fetch("/api/boards")[1]["boards"][0].get("archived")
        assert not fake.topic_calls
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_archive_skips_queued_headings_and_unarchive_reads_on_the_next_refresh(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief", act_state="work"))
    fake.topic_api = True
    started, release, first_end, next_end = (threading.Event() for _ in range(4))
    topics, answer = [], fake.topic

    def read(topic, *args):
        topics.append(topic)
        if topic == "board-a":
            started.set()
            release.wait(20)
        if topic == "board-z":
            first_end.set()
        if topic == "board-zz":
            next_end.set()
        return answer(topic, *args)

    def add(name):
        board(env, "init", name, "--dir", str(work), "--goal", name, "--coordinator", "CoolChief", "--no-annotate")

    # The single reader processes names in order. Sentinels mark the end of each queue without sleeps.
    fake.topic = read
    add("a")
    add("z")
    server, fetch = viewer(env)
    try:
        assert fetch("/api/boards")[0] == 200 and started.wait(10)
        board(env, "archive", "demo", "--from", "owner", "--open")
        release.set()
        assert first_end.wait(10) and topics == ["board-a", "board-z"]
        board(env, "unarchive", "demo", "--from", "owner")
        add("zz")
        assert fetch("/api/boards")[0] == 200 and next_end.wait(10)
        assert topics == ["board-a", "board-z", "board-demo", "board-zz"]
    finally:
        release.set()
        server.terminate()
        server.wait(timeout=10)


def test_archive_reopening_restores_the_live_summary_and_checks(env, tmp_path):
    team(env, tmp_path)
    server, fetch = viewer(env)
    try:
        for stay in (False, True):
            if stay:
                board(env, "archive", "demo", "--open", "--from", "owner")
            board(env, "close", "demo", "--why", "ready", "--from", "CoolChief")
            if not stay:
                board(env, "archive", "demo", "--from", "owner")
            archived, = fetch("/api/boards")[1]["boards"]
            assert archived["archived"]["at"] and archived["closed"]["why"] == "ready"
            board(env, "reopen", "demo", "--from", "CoolChief")
            row, = fetch("/api/boards")[1]["boards"]
            assert bool(row.get("archived")) == stay and ("home" in row) != stay
            assert fetch("/api/changes?name=demo")[1]["demo"]["state"] == ("archived" if stay else "first")
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_home_reads_only_headers_once_behind_the_list_and_rechecks_a_move(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief", act_state="work"))
    folder = work / ".orrery-board" / "demo"
    fake.topic_api, fake.instance, fake.topic_page = True, WATCHED_INSTANCE, 1
    fake.messages = (post_rows(101, "CoolChief", {"AceAlpha": "to"}, "[demo] [OWNER] First", "body", 5)
                     + post_rows(102, "CoolChief", {"AceAlpha": "to"}, "[demo] Another [owner]", "body", 2))
    reached, proceed = threading.Event(), threading.Event()

    def delay(path):
        if path == "/api/mail/topic":
            reached.set()
            proceed.wait(5)

    fake.on_get = delay
    server, fetch = viewer(env)
    try:
        assert "home" not in fetch("/api/boards?menu=1")[1]["boards"][0] and not reached.is_set()
        home = lambda: fetch("/api/boards")[1]["boards"][0]["home"]

        def read():
            for _ in range(50):  # a completed read on this test's fake dashboard
                data = home()
                if data["posts"] is not None:
                    return data
                time.sleep(.02)
            pytest.fail("home did not receive its headings")

        assert home()["posts"] is None and reached.wait(2)
        assert home()["posts"] is None  # another page, while the first fetch is still waiting
        proceed.set()
        ready = read()
        assert ready["generation"] is None and ready["posts"] == [
            {"id": 101, "subject": "[demo] [OWNER] First", "ts_unix": fake.messages[0]["ts_unix"]}]
        assert home() == ready and fake.topic_calls == 2 and not fake.edge_calls
        assert not (folder / "posts.json").exists()
        assert not json.loads((folder / "board.json").read_text()).get("mail_instance_id")
        for instance in (OTHER_INSTANCE, WATCHED_INSTANCE):  # even on returning to the first Mail
            fake.instance = instance
            fake.messages = post_rows(1, "CoolChief", {"AceAlpha": "to"}, "[demo] [owner] New", "body", 1)
            board(env, "rebind", "demo", "--from", "CoolChief")
            assert home()["posts"] is None
            moved = read()
            assert moved["generation"] == json.loads((folder / "board.json").read_text())["rebound"]["id"]
            assert moved["generation"] != ready["generation"] and [p["id"] for p in moved["posts"]] == [1]
            ready = moved
        assert fake.topic_calls == 4 and not fake.edge_calls
    finally:
        proceed.set()
        server.terminate()
        server.wait(timeout=10)


def test_home_uses_kept_mail_and_unchanged_list_has_the_same_tag(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    fake.rows["AceAlpha"]["act_state"] = "work"
    fake.messages = post_rows(40, "CoolChief", {"BoldBeta": "to"}, "[demo] [owner] Hello", "actual post", 3)
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stdout.readline().split()[-1].rstrip("/")
        with urllib.request.urlopen(url + "/api/posts?name=demo", timeout=10) as reply:
            assert json.load(reply)["posts"][0]["body"] == "actual post"
        counts = (fake.topic_calls, fake.edge_calls)
        with urllib.request.urlopen(url + "/api/boards", timeout=10) as reply:
            tag = reply.headers["ETag"]
            h = json.load(reply)["boards"][0]["home"]
            assert h["posts"] == [dict(id=40, ts_unix=fake.messages[0]["ts_unix"], subject="[demo] [owner] Hello")]
        with pytest.raises(urllib.error.HTTPError) as unchanged:
            urllib.request.urlopen(urllib.request.Request(url + "/api/boards", headers={"If-None-Match": tag}), timeout=10)
        assert unchanged.value.code == 304 and (fake.topic_calls, fake.edge_calls) == counts
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_home_keeps_a_failed_read_unknown_and_does_not_retry_each_refresh(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief", act_state="work"))
    fake.topic_api = fake.topic_soft_fail = True
    asked = []
    fake.on_get = lambda path: asked.append(path)
    server, fetch = viewer(env)
    try:
        for _ in range(5):
            assert fetch("/api/boards")[1]["boards"][0]["home"]["posts"] is None
            time.sleep(.03)
        assert asked.count("/api/mail/topic") == 1 and not fake.edge_calls
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_home_keeps_incremental_cursor_across_transient_error_and_seeds_from_kept_mail(env, tmp_path):
    work, fake = team(env, tmp_path, live("CoolChief", act_state="work"))
    fake.topic_api, fake.instance, fake.topic_page = True, WATCHED_INSTANCE, 2
    fake.messages = sum((post_rows(n, "CoolChief", {"AceAlpha": "to"},
                                   "[demo] %sPost %d" % ("[owner] " if n in (1, 6) else "", n), "body", 10 - n)
                         for n in range(1, 7)), [])
    asked, failed_once = [], threading.Event()

    def observe(path):
        asked.append(path)
        if path == "/api/mail/topic" and fake.topic_soft_fail:
            failed_once.set()

    fake.on_get = observe
    # A second, not less: under a full suite a poll can come later than a fifth of a second after the read, find
    # the headings expired and start one more read (12-27: 6 reads where 5 were counted).
    short_env = dict(env, ORRERY_BOARD_HEADINGS_SECONDS="1")

    def wait_posts(fetch):
        for _ in range(50):
            data = fetch("/api/boards")[1]["boards"][0]["home"]["posts"]
            if data is not None:
                return data
            time.sleep(.02)
        pytest.fail("home did not receive its headings")

    # 1) After a transient /api/mail/topic failure, the next refresh continues incrementally (1 page, not all 3).
    server, fetch = viewer(short_env)
    try:
        assert fetch("/api/boards")[1]["boards"][0]["home"]["posts"] is None
        assert [p["id"] for p in wait_posts(fetch)] == [6, 1]
        assert asked.count("/api/mail/topic") == 3
        time.sleep(1.05)
        fake.topic_soft_fail = True
        assert fetch("/api/boards")[1]["boards"][0]["home"]["posts"] is None
        assert failed_once.wait(2)
        time.sleep(.05)
        assert asked.count("/api/mail/topic") == 4 and fetch("/api/boards")[1]["boards"][0]["home"]["posts"] is None
        fake.topic_soft_fail = False
        time.sleep(1.05)
        assert fetch("/api/boards")[1]["boards"][0]["home"]["posts"] is None
        assert [p["id"] for p in wait_posts(fetch)] == [6, 1]
        assert asked.count("/api/mail/topic") == 5  # 1 incremental page, not a full 3-page rescan
    finally:
        server.terminate()
        server.wait(timeout=10)

    # 2) After a warm board's kept posts age past HEADINGS_SECONDS, the cold reader continues from that high-water mark.
    asked.clear()
    server, fetch = viewer(short_env)
    try:
        assert fetch("/api/posts?name=demo")[0] == 200 and asked.count("/api/mail/topic") == 3
        assert [p["id"] for p in fetch("/api/boards")[1]["boards"][0]["home"]["posts"]] == [6, 1]
        assert asked.count("/api/mail/topic") == 3
        time.sleep(1.05)
        assert fetch("/api/boards")[1]["boards"][0]["home"]["posts"] is None
        assert [p["id"] for p in wait_posts(fetch)] == [6, 1]
        assert asked.count("/api/mail/topic") == 4  # 1 incremental page seeded from kept[key], not a full 3-page rescan
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_home_incremental_read_stops_at_the_last_heading(env, tmp_path, monkeypatch):
    work, fake = team(env, tmp_path)
    fake.messages = sum((post_rows(n, "CoolChief", {"AceAlpha": "to"}, "[demo] [owner] News", "body", n)
                         for n in range(1, 7)), [])
    fake.topic_page = 2
    cli = cli_module()
    asked = []

    def topic(path):
        asked.append(path)
        before = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query).get("before_id")
        return fake.topic("board-demo", 200, int(before[0]) if before else None)

    monkeypatch.setattr(cli, "dashboard", topic)
    found = cli.topic_posts({"topic": "board-demo"}, subjects_since=5)
    assert len(asked) == 1 and list(found) == [6] and set(found[6]) == {"id", "subject", "ts_unix"}


def test_home_lists_only_open_calls_and_keeps_the_start_of_the_wait(env, tmp_path):
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    chief = ("--from", "CoolChief")
    board(env, "plan", "demo", "task", "ask", "--title", "Which day?", "--needs", "owner", *chief)
    history = folder / "plan-history.jsonl"
    lines = history.read_text().splitlines()
    lines[-1] = json.dumps(dict(json.loads(lines[-1]), at="2026-12-01T00:00:00+00:00"))
    history.write_text("\n".join(lines) + "\n")
    board(env, "plan", "demo", "task", "ask", "--note", "reminder", *chief)
    server, fetch = viewer(env)
    try:
        listed = lambda: fetch("/api/boards")[1]["boards"][0]
        first = listed()
        assert first["owner_calls"] == 1 and first["home"]["tasks"] == [
            {"id": "ask", "title": "Which day?", "since": datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc).timestamp()}]
        assert first["home"]["watch"] == {"state": "none", "matters": []}
        assert fetch("/api/board?name=demo")[0] == 200 and listed()["home"]["tasks"] == first["home"]["tasks"]
        plan = json.loads((folder / "plan.json").read_text())
        for change in (dict(needs="AceAlpha"), dict(status="done"), dict(status="dropped")):
            (folder / "plan.json").write_text(json.dumps(dict(plan, tasks=[dict(plan["tasks"][0], **change)])))
            item = listed()
            assert item["owner_calls"] == 0 and item["home"]["tasks"] == []
        (folder / "plan.json").write_text(json.dumps(plan))
        record = folder / "board.json"
        record.write_text(json.dumps(dict(json.loads(record.read_text()), closed={"at": "2026-12-20T00:00:00Z"})))
        assert listed()["closed"] and "home" not in listed()
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_home_shows_sticker_matters_until_resolved_and_says_when_a_look_is_missing(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    events = dict([watcher_event("blocked", "blocked", "owner", since=100, action="free text"),
                   watcher_event("second", "not_running", "owner", agent="BoldBeta", since=101),
                   watcher_event("third", "quiet", "detected", route="owner", since=102)])
    path = watcher_state(env, "active", events=events)
    server, fetch = viewer(env)
    try:
        home = lambda: fetch("/api/boards")[1]["boards"][0]["home"]
        w = home()["watch"]
        assert w["state"] == "ok" and w["last"] > 0
        assert w["matters"] == [
            dict(code="blocked", agent="AceAlpha", since=100, limit=False, words="窓口役で片付いていません：AceAlpha 作業が止まっている"),
            dict(code="not_running", agent="BoldBeta", since=101, limit=False, words="BoldBeta が止まっています")]
        assert fetch("/api/board?name=demo")[0] == 200 and home()["watch"] == w
        watcher_state(env, "active", events=events, team_limit={"until": time.time() + 7200})
        held = home()["watch"]
        assert held["state"] == "limit" and held["matters"] == w["matters"][1:]
        (folder / "rounds.json").write_text('{"stopped":true}')
        assert home()["watch"] == {"state": "rest", "matters": []}
        (folder / "rounds.json").unlink()
        watcher_state(env, "active", last_ok=None)
        assert home()["watch"]["state"] == "unknown"
        watcher_state(env, "active", failures=1)
        assert home()["watch"]["state"] == "attention"
        watcher_state(env, "active", last_ok=100)
        assert home()["watch"] == dict(state="stopped", last=100, matters=[])
        watcher_state(env, "active")
        fake.version_down = True
        stale = home()
        assert not stale["dashboard"] and stale["watch"]["state"] == "unknown"
        fake.version_down = False
        path.write_text("{")
        assert home()["watch"] == dict(state="invalid", matters=[])
        watcher_state(env, "active", events=events, instance=OTHER_INSTANCE)
        assert home()["watch"] == dict(state="invalid", matters=[])
    finally:
        server.terminate()
        server.wait(timeout=10)


@pytest.mark.parametrize("reset", ["2090-02-01 14:00 JST", None])
def test_home_waits_for_a_known_or_unknown_quota_reset(env, tmp_path, reset):
    work, fake = watched_team(env, tmp_path)
    watcher_state(env, "active")
    fake.rows["AceAlpha"].update(act_state="stalled", stall_reason_code="usage_limit", stall_reset=reset,
                                 stall_at=time.time() - 5)
    server, fetch = viewer(env)
    try:
        watch = fetch("/api/boards")[1]["boards"][0]["home"]["watch"]
        expected = datetime.datetime(2090, 2, 1, 5, tzinfo=datetime.timezone.utc).timestamp() if reset else None
        assert watch["state"] == "limit" and watch["reset"] == expected
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_home_will_not_call_a_watcher_healthy_on_stale_dashboard_rows(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    fake.rows["AceAlpha"]["stale"] = True
    watcher_state(env, "active")
    server, fetch = viewer(env)
    try:
        data = fetch("/api/boards")[1]["boards"][0]["home"]
        assert not data["dashboard"] and data["watch"]["state"] == "unknown"
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_home_shows_a_limit_prompt_and_a_remembered_stop_but_not_stale_times(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    now = int(time.time())
    fake.rows["AceAlpha"]["act_state"] = "ask"
    event = watcher_event("question", "on_prompt", "owner", limit=True, until=now + 7200)
    stop = {"BoldBeta": dict(at=now - 600, until=now + 3600)}
    watcher_state(env, "active", events=dict([event]), limit_stops=stop)
    server, fetch = viewer(env)
    try:
        watch = lambda: fetch("/api/boards")[1]["boards"][0]["home"]["watch"]
        first = watch()
        assert first["state"] == "limit" and first["reset"] == now + 7200
        assert "利用枠の選択" in first["matters"][0]["words"]
        watcher_state(env, "active", limit_stops=stop)
        assert watch()["reset"] == now + 3600
        watcher_state(env, "active", limit_stops=stop, last_ok=now - 7200)
        assert watch() == dict(state="stopped", last=now - 7200, matters=[])
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_home_shadow_watcher_and_team_limit_grace_are_not_reported_ok(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    now = int(time.time())
    events = dict([watcher_event("down", "not_running", "owner", agent="BoldBeta", since=now - 120)])
    watcher_state(env, "shadow", events=events)
    server, fetch = viewer(env)
    try:
        watch = lambda: fetch("/api/boards")[1]["boards"][0]["home"]["watch"]
        # Shadow mode is rehearsal only: never reported as healthy active ("ok") and never leaks old owner events.
        assert watch() == {"state": "shadow", "matters": []}
        # During team_limit's post-reset grace window, patrol_for_home suppresses follow-on matters, so state stays limit.
        events = dict([watcher_event("stuck", "blocked", "owner", agent="AceAlpha", since=now - 1800),
                       watcher_event("ask", "on_prompt", "owner", agent="BoldBeta", since=now - 1800,
                                     limit=True, until=now - 60)])
        fake.rows["BoldBeta"]["act_state"] = "ask"
        watcher_state(env, "active", events=events, team_limit={"until": now - 60},
                      limit_stops={"AceAlpha": dict(at=now - 3600, until=now - 60)})
        grace = watch()
        assert grace["state"] == "limit" and grace["matters"] == [] and "reset" not in grace
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_manual_status_respects_the_active_watchers_failed_early_return(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    at = time.time()
    quote = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at + 86400))
    row = fake.rows["AceAlpha"]
    row.update(act_state="stalled", stall_reason_code="usage_limit", stall_at=at-900, stall_reset=quote,
               program="claude-code", model="Opus")
    reset = cli_module().limit_reset(row)
    fake.quotas = limits(at-30, resets_at=reset+604800)
    assert codes(status_rows(env)["AceAlpha"]) == ["limit_over"]
    last = dict(provider="claude", reset=reset, stamp=at-1200, windows={"seven_day": reset+604800})
    watcher_state(env, "active", limit_notices={"AceAlpha": last})
    assert codes(status_rows(env)["AceAlpha"]) == ["stalled"]
    review = json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--review", "--json").stdout)
    assert not any(x["code"] == "limit_over" for x in review["items"])
    fake.quotas["providers"][0]["buckets"][1]["resets_at"] += 604800
    assert codes(status_rows(env)["AceAlpha"]) == ["limit_over"]


def test_without_the_watcher_or_in_shadow_the_rounds_are_as_before(env, tmp_path):
    work, _fake = watched_team(env, tmp_path)
    rounds_file = work / ".orrery-board" / "demo" / "rounds.json"
    board(env, "rounds", "demo", "--every", "30m", "--from", "CoolChief")
    assert board(env, "rounds", "demo", "--from", "CoolChief").returncode == 0
    state = json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]
    assert "watcher" not in state and state["every"] == 30 and state["last_by"] == "CoolChief"
    watcher_state(env, "shadow")  # shadow only looks: the coordinator's rounds go on and the board shows them
    before = json.loads(rounds_file.read_text())["last"]
    time.sleep(1.1)
    assert board(env, "rounds", "demo", "--from", "CoolChief").returncode == 0
    assert json.loads(rounds_file.read_text())["last"] != before
    assert "watcher" not in json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]
    watcher_state(env, "off")
    assert board(env, "rounds", "demo", "--from", "CoolChief").returncode == 0


def test_an_active_watcher_refuses_scheduled_rounds_but_not_a_round_by_hand(env, tmp_path):
    work, fake = watched_team(env, tmp_path)  # the dashboard serves the Mail instance the watcher watches
    rounds_file = work / ".orrery-board" / "demo" / "rounds.json"
    board(env, "rounds", "demo", "--every", "30m", "--from", "CoolChief")
    watcher_state(env, "active")
    kept = rounds_file.read_bytes()
    refused = board(env, "rounds", "demo", "--from", "CoolChief", check=False)
    assert refused.returncode != 0 and "BoardWatcher is active" in refused.stderr and "CronDelete" in refused.stderr
    assert "--review" in refused.stderr and rounds_file.read_bytes() == kept  # nothing of the round was kept
    for option, said in ((("--every", "30m"), "no rounds schedule is set"), (("--start",), "no rounds schedule is set"),
                         (("--stop",), "switch it off first")):
        result = board(env, "rounds", "demo", *option, check=False)
        assert result.returncode != 0 and said in result.stderr and rounds_file.read_bytes() == kept
    assert "does not go with" in board(env, "rounds", "demo", "--review", "--every", "30m", check=False).stderr
    # A look by hand records what the coordinator saw: someone else's is refused, as is one through another project.
    stranger = board(env, "rounds", "demo", "--review", "--from", "Stranger", check=False)
    assert stranger.returncode != 0 and "coordinator's (CoolChief) or the owner's" in stranger.stderr
    for instance, project, said in ((OTHER_INSTANCE, None, "serves the Mail instance " + OTHER_INSTANCE),
                                    (None, "/work/demo-project", "serves a Mail in project scope")):
        fake.instance, fake.project = instance, project  # another Mail, or a dashboard not in instance scope
        for option in (("--review",), ("--ack", "AceAlpha", "12")):
            other = board(env, "rounds", "demo", *option, "--from", "CoolChief", check=False)
            assert other.returncode != 0 and "watches the ORRERY Mail instance " + WATCHED_INSTANCE in other.stderr
            assert said in other.stderr
    assert rounds_file.read_bytes() == kept and not (work / ".orrery-board" / "demo" / "acks.json").exists()
    board_file = work / ".orrery-board" / "demo" / "board.json"
    before = board_file.read_bytes()
    assert board(env, "rounds", "demo", "--from", "CoolChief", check=False).returncode != 0
    assert board_file.read_bytes() == before  # refused before the Mail check could touch the board
    fake.instance, fake.project = WATCHED_INSTANCE, None
    # What stays open to the coordinator: an ack, the usage setting, and its own look over the board.
    board(env, "rounds", "demo", "--ack", "AceAlpha", "12", "--from", "CoolChief")
    board(env, "rounds", "demo", "--quota", "off", "--from", "CoolChief")
    looked = json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--review", "--json").stdout)
    saved = json.loads(rounds_file.read_text())
    assert looked["posts_read"] is True and saved.get("posts_read_at") == looked["at"]  # its look is the coordinator's
    assert saved["last_by"] == "CoolChief" and saved["last"] == looked["at"]
    status = board(env, "status", "demo", "--json").stdout
    machine = json.loads(status)["rounds"]["watcher"]
    assert machine["mode"] == "active" and machine["attention"] is False and machine["open"] == 0
    assert "secret" not in status and "token" not in status
    assert "BoardWatcher active: 0 open, 0 uncertain, 0 owner" in board(env, "status", "demo").stdout


def test_notices_the_coordinator_does_not_take_up_need_attention(env, tmp_path):
    watched_team(env, tmp_path)
    now = time.time()

    def machine(mode="active", n=2, first=now - 4000, second=now - 2000, by="CoolChief", **more):
        watcher_state(env, mode, **dict({"unread": {"by": by, "n": n, "first": first, "second": second}, "changed": now - 9000}, **more))
        return json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]["watcher"]
    left = machine()
    assert left["unread"] == 2 and left["attention"] is True
    assert "! BoardWatcher active: 0 open, 0 uncertain, 0 owner, 2 notices in a row not taken up by the coordinator" in board(env, "status", "demo").stdout
    for more in ({"n": 1}, {"second": now - 300}, {"last_ok": now - 1500}, {"untested": ["CoolChief"]}, {"resting": "closed"}, {"unread": None}):
        well = machine(**more)
        assert well["unread"] == 0 and well["attention"] is False, more
    assert "taken up" not in board(env, "status", "demo").stdout
    for bad in ({"n": 0}, {"n": True}, {"n": "2"}, {"second": None}, {"first": "x"}, {"by": 5}, {"unread": [1]}, {"untested": "CoolChief"}, {"untested": [1]}):
        assert machine(**bad)["invalid"] is True, bad


def test_a_watcher_state_that_cannot_be_read_holds_the_rounds_and_says_so(env, tmp_path):
    watched_team(env, tmp_path)
    path = watcher_state(env, "active")
    path.write_text("{not json")
    machine = json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]["watcher"]
    assert machine["invalid"] is True and machine["attention"] is True and machine["overdue"] is True
    refused = board(env, "rounds", "demo", "--from", "CoolChief", check=False)
    assert refused.returncode != 0 and "state cannot be read" in refused.stderr  # unknown: two patrols are worse
    assert "do not delete or recreate" in refused.stderr and "CronDelete" not in refused.stderr
    path = watcher_state(env, "active")
    path.chmod(0o644)  # a record another user could read is not the watcher's own
    assert json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]["watcher"].get("invalid") is True
    mark = tmp_path / "work" / ".orrery-board" / "demo" / "watcher.json"
    mark.write_text("[1]")  # a mark of another shape: active and held, not ignored
    assert json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]["watcher"].get("invalid") is True
    watcher_state(env, "active", last_ok=time.time() - 3 * 1800)  # its last good round is more than two intervals old
    line = board(env, "status", "demo").stdout
    assert "! BoardWatcher active" in line
    watcher_state(env, "active", last_ok=time.time() + 3600)  # written in the future: this Mac's clock went back
    machine = json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]["watcher"]
    assert machine["clock"] is True and machine["overdue"] is True and machine["attention"] is True
    for broken in ({"last_ok": float("nan")}, {"last_ok": "noon"}, {"interval": 0}, {"interval": "1800"},
                   {"changed": None}, {"last_mail": float("nan")}, {"changed": 10 ** 400}, {"last_ok": 10 ** 400},
                   {"last_ok": 0}, {"version": 1}, {"failures": True}, {"pending": []},
                   {"root": "/elsewhere"}, {"instance": OTHER_INSTANCE}, {"instance": ""}, {"scope": "project"},
                   {"version": 2}, {"root": None},
                   {"created": "2026-01-01T00:00:00+00:00"}, {"timeout": 0}, {"history": {}}, {"last_attempt": -1},
                   {"events": {"x": {"id": "a", "code": "run_ended", "state": "sent", "since": 1.0}}},
                   {"events": {"wrong": watcher_event("AceAlpha:run_ended", "run_ended", "detected")[1]}},
                   {"events": dict([watcher_event("AceAlpha:run_ended", "run_ended", "detected", route="elsewhere")])},
                   {"events": dict([watcher_event("AceAlpha:run_ended", "run_ended", "detected", agent=None)])},
                   {"switching": {}}, {"switching": None}, {"switching": {"from": "shadow", "to": "off", "at": 1.0}},
                   {"pending": {"broken": {}}},
                   {"pending": {"bw-1": {"ref": "bw-1", "target": "AceAlpha", "keys": ["nowhere"], "at": time.time()}}},
                   {"project": "/work/demo-project"}, {"targets": {"AceAlpha": 0}}, {"targets": []}, {"targets": {}},
                   {"targets": None}, {"targets": {"CoolChief": 3, "AceAlpha": 3}}, {"targets": {"no name": 3}},
                   {"events": dict([watcher_event("AceAlpha:run_ended", "run_ended", "detected", action=None)])}):
        watcher_state(env, "active", **broken)
        assert json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]["watcher"].get("invalid") is True


def test_the_copys_fingerprint_covers_the_watcher_and_launchd_folders_are_told(tmp_path, monkeypatch):
    cli = cli_module()
    root = tmp_path / "copy"
    (root / "bin").mkdir(parents=True)
    (root / "viewer").mkdir()
    (root / "bin" / "orrery-board").write_text("cli")
    (root / "viewer" / "index.html").write_text("page")
    without = cli.copy_fingerprint(root)
    (root / "bin" / "boardwatcher.py").write_text("watcher 1")
    first = cli.copy_fingerprint(root)
    (root / "bin" / "boardwatcher.py").write_text("watcher 2")
    assert len({without, first, cli.copy_fingerprint(root)}) == 3
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home" / "Documents" / "work").mkdir(parents=True)
    (tmp_path / "home" / "Projects").mkdir()
    inside = tmp_path / "home" / "Documents" / "work" / "orrery-board"
    link = tmp_path / "home" / "Projects" / "board"
    link.symlink_to(inside)  # by where it leads
    assert cli.launchd_unreadable(tmp_path / "home" / "Projects", inside) == str(inside)
    assert cli.launchd_unreadable(link) == str(link)
    assert cli.launchd_unreadable(tmp_path / "home" / "Documents") == str(tmp_path / "home" / "Documents")
    assert cli.launchd_unreadable(tmp_path / "home" / "Projects", tmp_path / "home" / "Documentsx") is None


def test_a_watcher_look_and_a_round_see_the_same_flags(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    fake.health.update(watcher_running=True, signal_sessions_known=True)  # ORRERY's mail watcher runs
    fake.topic_api = True  # the watcher reads the posts in full from the topic (ORRERY API 80)
    rounds_file = work / ".orrery-board" / "demo" / "rounds.json"
    board(env, "rounds", "demo", "--every", "30m", "--from", "CoolChief")
    log = tmp_path / "run.log"
    log.write_text("ALL_DONE exit=7\n")
    old = time.time() - 3600
    os.utime(log, (old, old))
    board(env, "set", "demo", "AceAlpha", "--status", "blocked", "--running", "test", "--log", str(log))
    kept = rounds_file.read_bytes()
    seen = json.loads(board(env, "watcher", "preview", "demo").stdout)
    assert seen["result"] == "preview" and rounds_file.read_bytes() == kept  # the watcher's look keeps nothing of a round
    assert not (Path(env["HOME"]) / ".config" / "orrery-board-watcher-v2" / "demo").exists()  # nor any state of its own
    looked = json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--json").stdout)
    assert {(flag["agent"], flag["code"], flag["key"]) for flag in seen["flags"]} == {
        (item["agent"], item["code"], item["key"]) for item in looked["items"]}
    assert "blocked" in {flag["code"] for flag in seen["flags"]}
    fake.health["watcher_running"] = False  # who can be reached is unknown: the look stops instead of guessing
    stopped = board(env, "watcher", "preview", "demo", check=False)
    assert stopped.returncode == 2 and json.loads(stopped.stdout)["reason"] == "mail-delivery-health"


def test_the_watchers_look_needs_the_whole_topic(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    fake.health.update(watcher_running=True, signal_sessions_known=True)
    board(env, "rounds", "demo", "--every", "30m", "--from", "CoolChief")
    fake.topic_api = False  # before ORRERY API 80: posts only in pairs of 200, so a look could miss some
    stopped = board(env, "watcher", "preview", "demo", check=False)
    assert stopped.returncode == 2 and json.loads(stopped.stdout)["reason"] == "incomplete-board-scan"
    assert json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--json").stdout)["posts_read"] is True  # a round by hand still reads the pairs
    fake.topic_api = True
    assert json.loads(board(env, "watcher", "preview", "demo").stdout)["result"] == "preview"


def test_answers_of_another_shape_are_unknown_not_empty(env, tmp_path):
    work, fake = team(env, tmp_path)
    rounds_file = work / ".orrery-board" / "demo" / "rounds.json"
    fake.messages = post_rows(1401, "CoolChief", {"AceAlpha": "to", "BoldBeta": "to"}, "[demo] @AceAlpha @BoldBeta start",
                              "go", 40)
    fake.edge_soft_fail = True  # a failure answered with 200: the posts are unread, not none
    looked = json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--json").stdout)
    assert looked["live"] is True and looked["posts_read"] is False
    assert json.loads(rounds_file.read_text()).get("posts_read_at") is None  # not marked read
    fake.edge_soft_fail = False
    looked = json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--json").stdout)
    assert looked["posts_read"] is True and {item["code"] for item in looked["items"]} >= {"unanswered"}
    fake.agents_broken = True  # no agent list: no roster, not an empty one in which every member is gone
    looked = json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--json").stdout)
    assert looked["live"] is False and not {"not_listed", "not_running"} & {item["code"] for item in looked["items"]}
    fake.agents_broken = "listed"  # an error beside an empty list is an error, not a team with nobody in it
    looked = json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--json").stdout)
    assert looked["live"] is False and not {"not_listed", "not_running"} & {item["code"] for item in looked["items"]}
    fake.agents_broken = False
    board(env, "rounds", "demo", "--quota", "on", "--from", "CoolChief")
    for broken in ({"ok": False, "error": "busy"}, {"ok": False, "error": "busy", "providers": []}):
        fake.quotas = broken  # a reading of another shape, or one that says it failed, is no reading
        assert "usage left: the dashboard did not answer" in board(env, "rounds", "demo", "--from", "CoolChief").stdout


def test_a_scan_that_records_nothing_leaves_the_board_unbound(env, tmp_path, monkeypatch):
    work, fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    fake.instance = "f91e8050-0000-4000-8000-000000000000"  # the dashboard serves an instance-scope Mail
    cli = cli_module()
    board_file = work / ".orrery-board" / "demo" / "board.json"
    directory, record, members, plan = cli.load("demo")
    items, rows, live, read, _ = cli.scan_rounds("demo", "CoolChief", directory, record, members, plan,
                                                 cli.read_rounds(directory), record=False)
    assert live is not None and read is True
    assert "mail_instance_id" not in json.loads(board_file.read_text())  # neither the roster nor the posts recorded it
    assert not (work / ".orrery-board" / "demo" / "posts.json").exists()  # and the posts it read were not kept
    cli.scan_rounds("demo", "CoolChief", directory, record, members, plan, cli.read_rounds(directory))
    assert json.loads(board_file.read_text())["mail_instance_id"] == fake.instance  # a round records it, as before


def test_the_roster_says_which_mail_it_serves_for_that_call_only(env, tmp_path, monkeypatch):
    _, fake = team(env, tmp_path)
    cli = cli_module()
    monkeypatch.setenv("ORRERY_BOARD_DASHBOARD", fake.url)
    fake.project = "/work/demo-project"
    assert cli.live_states() is not None
    assert cli.ROSTER == {"answered": True, "instance": None, "scope": "project", "project": "/work/demo-project"}
    fake.agents_broken = True
    assert cli.live_states() is None  # a failed call leaves nothing of the one before
    assert cli.ROSTER == {"answered": False, "instance": None, "scope": None, "project": None}
    fake.agents_broken, fake.project, fake.instance = False, None, "f91e8050-0000-4000-8000-000000000000"
    assert cli.live_states() is not None and cli.ROSTER["scope"] == "instance" and cli.ROSTER["project"] is None


def test_a_row_names_the_post_its_member_left_unanswered_even_while_it_works(env, tmp_path):
    _, fake = team(env, tmp_path)
    fake.messages = post_rows(1401, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] @AceAlpha start", "go", 40)

    def row(agent):
        return next(item for item in json.loads(board(env, "status", "demo", "--json").stdout)["members"]
                    if item["agent"] == agent)

    waiting = row("AceAlpha")
    assert [flag["code"] for flag in waiting["flags"]] == ["unanswered"] and waiting["missed"]["id"] == 1401
    fake.rows["AceAlpha"]["act_state"] = "work"  # in a turn: the flag waits, the post is still unanswered
    working = row("AceAlpha")
    assert "unanswered" not in [flag["code"] for flag in working["flags"]] and working["missed"]["id"] == 1401
    assert row("BoldBeta")["missed"] is None  # a copy (bcc) asks nothing of it


def test_a_failed_runs_item_says_when_it_ended_and_a_strict_rounds_reader_sees_damage(env, tmp_path, monkeypatch):
    team(env, tmp_path)  # round_items looks at the board's folder (overlapping files)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    members = {"members": {"AceAlpha": {"desired": "active"}}}
    rows = [{"agent": "AceAlpha", "turn": False,
             "flags": [{"code": "run_failed", "exit": 3, "when": "12-21 10:00", "at": 1766300000, "run": "fit"}]}]
    item = cli.round_items("demo", "CoolChief", members, rows, [], set())[0]
    assert item["at"] == 1766300000 and item["key"] == "AceAlpha:run_failed:fit"  # the board's key stays as it was
    folder = tmp_path / "board"
    folder.mkdir()
    assert cli.read_rounds(folder, strict=True) == {}  # no record yet is no damage
    (folder / "rounds.json").write_text("{damaged")
    with pytest.raises(ValueError):
        cli.read_rounds(folder, strict=True)
    assert cli.read_rounds(folder) == {}  # the board's own commands start it again, so --stop and close still work


def test_a_board_without_the_mark_never_reads_the_watchers_folder(env, tmp_path):
    work, _fake = watched_team(env, tmp_path)
    path = watcher_state(env, "active", mark=False)  # an active record of another board "demo" (another registry, say)
    base = path.parent.parent
    base.chmod(0)  # and a sandbox that keeps ~/.config from the agent
    try:
        assert board(env, "rounds", "demo", "--from", "CoolChief").returncode == 0
        assert "watcher" not in (json.loads(board(env, "status", "demo", "--json").stdout).get("rounds") or {})
    finally:
        base.chmod(0o700)


def test_the_watchers_record_is_summed_up_for_its_guard_even_when_off(env, tmp_path, monkeypatch):
    team(env, tmp_path)
    monkeypatch.setenv("HOME", env["HOME"])
    cli = cli_module()
    assert cli.watcher_patrol_summary("demo") is None  # no record
    folder = tmp_path / "work" / ".orrery-board" / "demo"
    record = json.loads((folder / "board.json").read_text())
    (folder / "board.json").write_text(json.dumps(dict(record, mail_instance_id=WATCHED_INSTANCE)))  # on the watched Mail
    cli.set_watcher_mark(folder, "shadow", WATCHED_INSTANCE)
    assert "watcher.json" in (folder / ".gitignore").read_text().splitlines()  # this machine's, not the project's
    mark = json.loads((folder / "watcher.json").read_text())
    assert (mark["version"], mark["scope"], mark["instance"], mark["mode"]) == (2, "instance", WATCHED_INSTANCE, "shadow")
    for mode, instance in (("paused", WATCHED_INSTANCE), ("shadow", ""), ("shadow", None)):
        with pytest.raises(ValueError):
            cli.set_watcher_mark(folder, mode, instance)
    filed, event = watcher_event("AceAlpha:run_ended", "run_ended", "sent", mid=7, target="AceAlpha", ref="bw-0123456789abcdef")
    watcher_state(env, "off", events={filed: event},
                  pending={"bw-0123456789abcdef": {"ref": "bw-0123456789abcdef", "target": "AceAlpha", "keys": [filed],
                                                   "at": time.time() - 30, "counts": {"run_ended": 1}}})
    off = cli.watcher_patrol_summary("demo")
    assert off["mode"] == "off" and off["pending"] == 1 and off["attention"] is True  # a send of unknown outcome
    assert cli.watcher_summary(tmp_path / "work" / ".orrery-board" / "demo") is None  # the board's own commands: off
    watcher_state(env, "off", events=dict([watcher_event("AceAlpha:on_prompt", "on_prompt", "owner", route="owner")]))
    assert cli.watcher_patrol_summary("demo")["attention"] is False  # off: an old owner event alone is no alarm


def test_failures_answered_with_200_by_the_topic_and_version_apis_are_failures(env, tmp_path, monkeypatch):
    work, fake = team(env, tmp_path)
    fake.topic_api = True
    fake.messages = post_rows(1401, "CoolChief", {"AceAlpha": "to", "BoldBeta": "to"}, "[demo] @AceAlpha start", "go", 40)
    assert json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--json").stdout)["posts_read"] is True
    fake.topic_soft_fail = True  # the endpoint is there and failed: the posts are unread, not gathered pair by pair
    edge_calls = fake.edge_calls
    looked = json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--json").stdout)
    assert looked["posts_read"] is False and fake.edge_calls == edge_calls  # no fallback to the pairs
    fake.topic_soft_fail = False
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    assert cli.dashboard_instance() == (True, None)
    fake.version_soft_fail = True
    assert cli.dashboard_instance() == (None, None)  # an error answered with 200 says nothing of the Mail


def test_the_mail_health_handed_in_is_used_as_it_is(tmp_path, monkeypatch):
    monkeypatch.setenv("ORRERY_BOARD_DASHBOARD", "http://127.0.0.1:9")  # nothing answers there
    cli = cli_module()
    health = {"stuck_recipients": ["AceAlpha"], "blocked_recipients": [], "stalled_recipients": ["BoldBeta"]}
    assert set(cli.mail_blocked(only=["AceAlpha", "CoolChief"], health=health)) == {"AceAlpha"}
    assert set(cli.mail_blocked(health=health)) == {"AceAlpha", "BoldBeta"}


def test_a_gone_run_is_kept_once_and_not_for_a_closed_board(env, tmp_path, monkeypatch):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    sleeper = subprocess.Popen(["sleep", "60"])
    board(env, "set", "demo", "AceAlpha", "--running", "batch", "--pid", str(sleeper.pid))
    sleeper.kill()
    sleeper.wait()
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    assert len(cli.note_runs(folder)) == 1
    members_file = folder / "members.json"
    roster = json.loads(members_file.read_text())  # the roster's mark lost (its save failed after the history line)
    for run in [roster["members"]["AceAlpha"]] + list((roster["members"]["AceAlpha"].get("runs") or {}).values()):
        run.pop("end_logged", None)
    members_file.write_text(json.dumps(roster))
    assert cli.note_runs(folder) == []  # the same run is not kept twice
    assert len([line for line in (folder / "runs.jsonl").read_text().splitlines() if line.strip()]) == 1
    roster = json.loads(members_file.read_text())
    roster["members"]["AceAlpha"].pop("end_logged", None)
    members_file.write_text(json.dumps(roster))
    record = json.loads((folder / "board.json").read_text())
    record["closed"] = {"at": "2026-12-21T00:00:00+00:00", "by": "CoolChief", "why": "done"}
    (folder / "board.json").write_text(json.dumps(record))
    before = members_file.read_bytes()
    assert cli.note_runs(folder) == [] and members_file.read_bytes() == before  # a closed board is a record


def test_items_say_what_they_stand_for_and_unknown_is_not_absent(env, tmp_path, monkeypatch):
    work, fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    quotas = [{"provider": "codex", "label": "Codex", "users": ["AceAlpha"], "balance": None,
               "buckets": [{"id": "weekly", "remaining_percent": 2}, {"id": "5h", "remaining_percent": 3}]}]
    first = cli.quota_items(quotas, set())[0]
    quotas[0]["buckets"].reverse()  # what is left changes order, the set of low limits does not
    again = cli.quota_items(quotas, set())[0]
    assert first["key"] == again["key"] == "quota:codex:5h,weekly" and first["buckets"] == ["5h", "weekly"]
    assert first["provider"] == "codex"
    members = json.loads((work / ".orrery-board" / "demo" / "members.json").read_text())
    items = cli.round_items("demo", "CoolChief", members, [], [{"id": 101}, {"id": 102}], set())
    assert items[0]["code"] == "outside" and items[0]["ids"] == [101, 102]
    # A record that cannot be read is not known to hold no summary.
    assert cli.compactions({"harness_kind": "claude", "transcript_path": str(tmp_path / "nowhere.jsonl")}, 0) is None
    (tmp_path / "plain.jsonl").write_text('{"type": "user"}\n')
    assert cli.compactions({"harness_kind": "claude", "transcript_path": str(tmp_path / "plain.jsonl")}, 0) == []
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    (hidden / "run.log").write_text("step 1\n")
    hidden.chmod(0)
    try:
        assert cli.log_unreadable({"log": str(hidden / "run.log")}) is True
        assert cli.log_unreadable({"log": str(tmp_path / "no-such.log")}) is False
    finally:
        hidden.chmod(0o700)
    folder = tmp_path / "rounds-board"
    folder.mkdir()
    (folder / "rounds.json").write_text(json.dumps({"stopped": []}))  # a switch of another type is damage to a strict reader
    with pytest.raises(ValueError):
        cli.read_rounds(folder, strict=True)


def test_a_round_that_could_not_read_the_roster_does_not_move_the_summaries_base(env, tmp_path):
    work, fake = team(env, tmp_path)
    rounds_file = work / ".orrery-board" / "demo" / "rounds.json"
    board(env, "rounds", "demo", "--from", "CoolChief")
    base = json.loads(rounds_file.read_text())["roster_read_at"]
    time.sleep(1.1)
    fake.agents_broken = True  # this round saw no roster, so no summary either
    board(env, "rounds", "demo", "--from", "CoolChief")
    saved = json.loads(rounds_file.read_text())
    assert saved["roster_read_at"] == base and saved["last"] != base
    fake.agents_broken = False
    time.sleep(1.1)
    board(env, "rounds", "demo", "--from", "CoolChief")
    assert json.loads(rounds_file.read_text())["roster_read_at"] != base


def test_a_look_by_hand_keeps_nothing_if_the_dashboard_turns_to_another_mail(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    watcher_state(env, "active")
    rounds_file = work / ".orrery-board" / "demo" / "rounds.json"
    board(env, "rounds", "demo", "--quota", "off", "--from", "CoolChief")
    kept = rounds_file.read_bytes()
    fake.messages = post_rows(999, "CoolChief", {"AceAlpha": "to", "BoldBeta": "to"}, "[demo] elsewhere", "go", 40)
    calls = {"agents": 0}

    def turn(path):  # the gate's look sees the watched Mail; the round's own look, another one
        if path == "/api/agents":
            calls["agents"] += 1
            fake.instance = WATCHED_INSTANCE if calls["agents"] == 1 else OTHER_INSTANCE
    fake.on_get = turn
    refused = board(env, "rounds", "demo", "--review", "--from", "CoolChief", check=False)
    # Refused by the board itself (its record names the watched Mail) or by the watched look: nothing kept either way.
    assert refused.returncode != 0 and ("nothing was recorded" in refused.stderr
                                        or "belongs to ORRERY Mail instance " + WATCHED_INSTANCE in refused.stderr)
    looked = {key: value for key, value in json.loads(rounds_file.read_text()).items() if key != "generation"}
    assert looked == {key: value for key, value in json.loads(kept).items() if key != "generation"}  # nothing it read
    assert not (work / ".orrery-board" / "demo" / "posts.json").exists()
    fake.on_get, fake.instance = None, WATCHED_INSTANCE
    assert board(env, "rounds", "demo", "--review", "--from", "CoolChief").returncode == 0
    assert not (work / ".orrery-board" / "demo" / "posts.json").exists()  # a look by hand while active keeps no posts


def test_a_schedule_change_keeps_nothing_if_the_watcher_went_active_meanwhile(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    watcher_state(env, "shadow")
    rounds_file = work / ".orrery-board" / "demo" / "rounds.json"
    board(env, "rounds", "demo", "--every", "30m", "--from", "CoolChief")
    kept = rounds_file.read_bytes()
    fake.on_get = lambda path: watcher_state(env, "active") if path == "/api/version" else None  # the owner switches
    refused = board(env, "rounds", "demo", "--every", "1h", "--from", "CoolChief", check=False)
    assert refused.returncode != 0 and "went active meanwhile" in refused.stderr and rounds_file.read_bytes() == kept


def test_a_log_that_cannot_be_read_is_told_and_a_record_not_bound_is_not_known(env, tmp_path, monkeypatch):
    work, fake = team(env, tmp_path)
    log = tmp_path / "run.log"
    log.write_text("ALL_DONE exit=7\n")
    board(env, "set", "demo", "AceAlpha", "--running", "batch", "--log", str(log))
    log.chmod(0)  # the file itself, in a folder that can be read
    try:
        rows = json.loads(board(env, "status", "demo", "--json").stdout)["members"]
        flags = next(row for row in rows if row["agent"] == "AceAlpha")["flags"]
        assert [flag["code"] for flag in flags] == ["log_unreadable"]
    finally:
        log.chmod(0o644)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    assert cli.compactions({"harness_kind": "claude", "transcript_path": None}, 0) is None
    assert cli.compactions({"harness_kind": "codex-cli", "transcript_path": None}, 0) == []  # not read for Codex
    del fake.rows["BoldBeta"]  # not listed now
    rows = json.loads(board(env, "status", "demo", "--json").stdout)["members"]
    assert next(row for row in rows if row["agent"] == "BoldBeta")["compactions_known"] is False


def test_while_active_an_ack_is_the_named_coordinators_and_no_mail_is_recorded(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    watcher_state(env, "active")
    folder = work / ".orrery-board" / "demo"
    for who in (("--from", "Stranger"), ()):  # someone else, and nobody named (the coordinator is not assumed)
        refused = board(env, "rounds", "demo", "--ack", "AceAlpha", "12", *who, check=False)
        assert refused.returncode != 0 and "the coordinator's (CoolChief) or the owner's" in refused.stderr
    assert not (folder / "acks.json").exists()
    board_file = folder / "board.json"
    before = board_file.read_bytes()
    fake.instance = OTHER_INSTANCE  # the dashboard turns to another Mail
    assert board(env, "rounds", "demo", "--quota", "on", "--from", "CoolChief").returncode == 0  # a setting, kept
    assert board_file.read_bytes() == before  # and the watcher's board is not moved to that Mail


def test_a_switch_in_progress_and_a_mark_git_would_take_need_attention(env, tmp_path, monkeypatch):
    work, fake = watched_team(env, tmp_path)
    watcher_state(env, "active", switching={"from": "shadow", "to": "active", "at": time.time()})
    machine = json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]["watcher"]
    assert machine["switching"] is True and machine["attention"] is True
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    folder = work / ".orrery-board" / "demo"
    assert cli.watcher_mark_ignored(folder) is None  # no git here
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    assert cli.watcher_mark_ignored(folder) is True  # the board's own .gitignore lists it
    older = "\n".join(line for line in (folder / ".gitignore").read_text().splitlines() if line != "watcher.json") + "\n"
    (folder / ".gitignore").write_text(older)  # as an older orrery-board wrote it, before the watcher
    assert cli.watcher_mark_ignored(folder) is True and "watcher.json" in (folder / ".gitignore").read_text().splitlines()
    (folder / ".gitignore").write_text("# the project's own rules\nmembers.json\n")
    with pytest.raises(ValueError):
        cli.set_watcher_mark(folder, "shadow", WATCHED_INSTANCE)  # git would take it: not written


def test_a_watcher_does_not_follow_a_board_to_another_mail(env, tmp_path, monkeypatch):
    work, fake = watched_team(env, tmp_path)
    board(env, "rounds", "demo", "--every", "30m", "--from", "CoolChief")  # the board records the watched Mail
    folder = work / ".orrery-board" / "demo"
    watcher_state(env, "shadow")
    fake.instance = OTHER_INSTANCE  # the dashboard is on another Mail now
    refused = board(env, "rebind", "demo", "--from", "CoolChief", check=False)
    assert refused.returncode != 0 and "watcher mode demo off" in refused.stderr
    assert json.loads((folder / "board.json").read_text())["mail_instance_id"] == WATCHED_INSTANCE  # not moved
    watcher_state(env, "off")  # off: the board may move, and the watcher stays behind (it cannot go shadow there)
    board(env, "rebind", "demo", "--from", "CoolChief")
    assert json.loads((folder / "board.json").read_text())["mail_instance_id"] == OTHER_INSTANCE
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    watcher_state(env, "active")  # a mark of the old Mail on the moved board: held as active, not trusted
    machine = cli.watcher_summary(folder)
    assert machine["mode"] == "active" and machine["invalid"] is True and machine["instance"] == WATCHED_INSTANCE
    refused = board(env, "rounds", "demo", "--from", "CoolChief", check=False)
    assert refused.returncode != 0 and "state cannot be read" in refused.stderr


def test_a_dashboard_that_names_its_mail_oddly_is_not_taken_at_its_word(env, tmp_path, monkeypatch):
    team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    replies = iter([{"api": 85, "scope_mode": "instance", "mail_instance_id": 7},
                    {"api": 85, "scope_mode": "project", "mail_instance_id": " "},
                    {"api": 85, "scope_mode": "project", "mail_instance_id": WATCHED_INSTANCE},  # contradicts itself
                    {"api": 85, "scope_mode": "elsewhere", "mail_instance_id": WATCHED_INSTANCE},
                    {"api": 85, "scope_mode": "instance", "mail_instance_id": WATCHED_INSTANCE},
                    {"api": 85, "scope_mode": "project"}])
    monkeypatch.setattr(cli, "dashboard", lambda path: next(replies))
    for _ in range(4):
        assert cli.dashboard_instance() == (None, None)
    assert cli.dashboard_instance() == (True, WATCHED_INSTANCE)
    assert cli.dashboard_instance() == (True, None)  # project scope, as before


def test_a_stale_reading_of_a_provider_is_not_known_now(env, tmp_path, monkeypatch):
    team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    members = {"members": {"AceAlpha": {"desired": "active"}, "BoldBeta": {"desired": "active"}}}
    live = {"AceAlpha": {"name": "AceAlpha", "harness_kind": "claude", "provider": "claude"},
            "BoldBeta": {"name": "BoldBeta", "harness_kind": "dsh", "provider": "deepseek"}}
    monkeypatch.setattr(cli, "quota_of", lambda item: (item or {}).get("provider"))
    data = {"providers": [
        {"provider": "claude", "status": "stale", "degraded": True, "buckets": [{"id": "5h", "remaining_percent": 80}]},
        {"provider": "deepseek", "status": "stale", "measurement_kind": "balance", "buckets": [],
         "balance": {"is_available": True, "total_balance": 3}}]}
    quotas = {quota["provider"]: quota for quota in cli.board_quotas(members, live, data)}
    assert quotas["claude"]["unknown"] == ["5h"] and quotas["deepseek"]["unknown"] == ["balance"]  # an old cache
    data["providers"][0]["status"] = data["providers"][1]["status"] = "ok"
    data["providers"][1]["balance"]["value_status"] = "previous"
    quotas = {quota["provider"]: quota for quota in cli.board_quotas(members, live, data)}
    assert quotas["claude"]["unknown"] == [] and quotas["deepseek"]["unknown"] == ["balance"]


def test_a_last_page_that_names_its_last_post_is_the_end(env, tmp_path, monkeypatch):
    team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()

    def pages(total):  # as dashboard/server.py pages a topic: every page with posts names its last one
        def reply(path):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            before = int(query["before_id"][0]) if "before_id" in query else None
            rest = [number for number in range(total, 0, -1) if before is None or number < before]
            page = rest[:cli.TOPIC_PAGE]
            return dict({"ok": True, "topic": "demo", "order": "newest_first", "count": len(page),
                         "has_more": len(rest) > len(page),
                         "messages": [{"id": number, "ts_unix": number, "sender": "CoolChief", "recipients": []} for number in page]},
                        **({"next_before_id": page[-1]} if page else {}))
        return reply
    for total in (0, 199, 200, 201, 400):  # a board of exactly 200 or 400 posts ends on a full page
        monkeypatch.setattr(cli, "dashboard", pages(total))
        assert len(cli.topic_posts({"topic": "demo"})) == total
    base = {"ok": True, "topic": "demo", "messages": [{"id": number, "ts_unix": number, "sender": "CoolChief", "recipients": []}
                                                       for number in (3, 2, 1)]}
    for broken in ({}, {"has_more": "no"}, {"has_more": True}, {"has_more": True, "next_before_id": 2},
                   {"has_more": True, "next_before_id": "1"}, {"has_more": True, "next_before_id": 1},
                   {"has_more": False, "messages": [{"ts_unix": 1, "sender": "CoolChief", "recipients": []}]}):
        monkeypatch.setattr(cli, "dashboard", lambda path, broken=broken: dict(base, **broken))
        with pytest.raises(ValueError):  # unsaid, no way on, a way that does not go on, the same page again
            cli.topic_posts({"topic": "demo"})


def test_while_active_a_look_by_hand_reads_every_post_or_keeps_nothing(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    watcher_state(env, "active")
    rounds_file = work / ".orrery-board" / "demo" / "rounds.json"
    board(env, "rounds", "demo", "--quota", "off", "--from", "CoolChief")
    kept = {key: value for key, value in json.loads(rounds_file.read_text()).items() if key != "generation"}
    fake.topic_api = False  # the posts only in pairs of 200: a post the coordinator was to read could be left out
    refused = board(env, "rounds", "demo", "--review", "--from", "CoolChief", check=False)
    assert refused.returncode != 0 and "could not read every post" in refused.stderr
    assert {key: value for key, value in json.loads(rounds_file.read_text()).items() if key != "generation"} == kept
    fake.topic_api = True
    assert board(env, "rounds", "demo", "--review", "--from", "CoolChief").returncode == 0


def test_a_row_that_does_not_say_its_program_has_unknown_summaries(env, tmp_path, monkeypatch):
    team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    assert cli.compactions({"transcript_path": None}, 0) is None and cli.compactions({}, 0) is None
    assert cli.compactions({"harness_kind": "codex-cli"}, 0) == []  # a program whose records are not read


def test_a_switch_that_stopped_halfway_holds_the_rounds_and_their_records(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    watcher_state(env, "active", switching={"from": "active", "to": "shadow", "at": time.time()})
    folder = work / ".orrery-board" / "demo"
    for option in ((), ("--review",), ("--ack", "AceAlpha", "12")):
        refused = board(env, "rounds", "demo", *option, "--from", "CoolChief", check=False)
        assert refused.returncode != 0 and "between modes" in refused.stderr and "CronDelete" not in refused.stderr
    assert not (folder / "acks.json").exists()
    assert board(env, "rounds", "demo", "--quota", "on", "--from", "CoolChief").returncode == 0  # a setting, kept


def test_git_that_cannot_tell_keeps_the_mark_out(env, tmp_path, monkeypatch):
    work, _fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    folder = work / ".orrery-board" / "demo"
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    real = subprocess.run

    def slow_check(argv, *args, **kwargs):
        if "check-ignore" in argv:
            raise subprocess.TimeoutExpired(argv, 10)
        return real(argv, *args, **kwargs)
    monkeypatch.setattr(cli.subprocess, "run", slow_check)
    assert cli.watcher_mark_ignored(folder) is False  # in git, and git did not answer: as if it would take it
    with pytest.raises(ValueError):
        cli.set_watcher_mark(folder, "shadow", WATCHED_INSTANCE)
    assert not (folder / "watcher.json").exists()


def test_an_ack_or_a_look_that_meets_a_switch_or_a_move_keeps_nothing(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    board(env, "rounds", "demo", "--quota", "off", "--from", "CoolChief")
    watcher_state(env, "active")
    folder = work / ".orrery-board" / "demo"
    rounds_file = folder / "rounds.json"
    kept = {key: value for key, value in json.loads(rounds_file.read_text()).items() if key != "generation"}
    switch = {"from": "active", "to": "off", "at": time.time()}
    for option in (("--ack", "AceAlpha", "12"), ("--review",)):
        # the owner begins a switch right after the gate let the command in
        fake.on_get = lambda path: watcher_state(env, "active", switching=switch) if path == "/api/version" else None
        refused = board(env, "rounds", "demo", *option, "--from", "CoolChief", check=False)
        fake.on_get = None
        watcher_state(env, "active")
        assert refused.returncode != 0
    assert not (folder / "acks.json").exists()
    assert {key: value for key, value in json.loads(rounds_file.read_text()).items() if key != "generation"} == kept

    def move(path):  # switched off, and the board moved to another Mail, while the ack waited
        if path == "/api/version":
            watcher_state(env, "off")
            record = json.loads((folder / "board.json").read_text())
            (folder / "board.json").write_text(json.dumps(dict(record, mail_instance_id=OTHER_INSTANCE), indent=2))
    fake.on_get = move
    refused = board(env, "rounds", "demo", "--ack", "AceAlpha", "12", "--from", "CoolChief", check=False)
    fake.on_get = None
    # refused by the board's own Mail check (its record now names the other Mail), or under the lock
    assert refused.returncode != 0 and ("moved to another Mail meanwhile" in refused.stderr
                                        or "belongs to ORRERY Mail instance " + OTHER_INSTANCE in refused.stderr)
    assert not (folder / "acks.json").exists()


def test_an_ack_keeps_to_the_mail_the_board_was_on_when_it_began(env, tmp_path, monkeypatch):
    work, fake = watched_team(env, tmp_path)
    board(env, "rounds", "demo", "--quota", "off", "--from", "CoolChief")  # the board records the watched Mail
    folder = work / ".orrery-board" / "demo"
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    real, moved = cli.locked, []

    @contextlib.contextmanager
    def moved_meanwhile(directory, *args, **kwargs):  # a rebind lands just as the ack takes the lock
        if not moved and any(frame.name == "cmd_rounds" for frame in traceback.extract_stack()):
            record = json.loads((folder / "board.json").read_text())
            (folder / "board.json").write_text(json.dumps(dict(record, mail_instance_id=OTHER_INSTANCE), indent=2))
            moved.append(True)
        with real(directory, *args, **kwargs) as held:
            yield held
    monkeypatch.setattr(cli, "locked", moved_meanwhile)
    with pytest.raises(SystemExit) as stop:
        cli.main(["rounds", "demo", "--ack", "AceAlpha", "12", "--from", "CoolChief"])
    assert moved and "moved to another Mail meanwhile" in str(stop.value)
    assert not (folder / "acks.json").exists()


def test_a_watcher_clock_that_ran_ahead_in_any_of_its_times_is_told(env, tmp_path):
    watched_team(env, tmp_path)
    for stamp in ("last_attempt", "last_scan"):
        watcher_state(env, "active", **{stamp: time.time() + 3600})
        machine = json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]["watcher"]
        assert machine["clock"] is True and machine["attention"] is True


def test_a_rebind_checks_again_under_the_lock_and_a_mark_keeps_to_the_boards_mail(env, tmp_path, monkeypatch):
    work, fake = watched_team(env, tmp_path)
    board(env, "rounds", "demo", "--quota", "off", "--from", "CoolChief")  # the board records the watched Mail
    folder = work / ".orrery-board" / "demo"
    watcher_state(env, "off")
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    with pytest.raises(ValueError):  # a mark that says a watcher looks names the Mail the board is on
        cli.set_watcher_mark(folder, "shadow", OTHER_INSTANCE)
    fake.instance = OTHER_INSTANCE
    real, went = cli.locked, []

    @contextlib.contextmanager
    def went_shadow(directory, *args, **kwargs):  # the watcher goes back on while the rebind waited on the dashboard
        if not went and any(frame.name == "cmd_rebind" for frame in traceback.extract_stack()):
            watcher_state(env, "shadow")
            went.append(True)
        with real(directory, *args, **kwargs) as held:
            yield held
    monkeypatch.setattr(cli, "locked", went_shadow)
    with pytest.raises(SystemExit) as stop:
        cli.main(["rebind", "demo", "--from", "CoolChief"])
    assert went and "changed while the dashboard was asked" in str(stop.value)
    assert json.loads((folder / "board.json").read_text())["mail_instance_id"] == WATCHED_INSTANCE


def test_an_ack_keeps_to_the_board_the_command_found(env, tmp_path, monkeypatch):
    work, fake = watched_team(env, tmp_path)
    board(env, "rounds", "demo", "--quota", "off", "--from", "CoolChief")
    folder = work / ".orrery-board" / "demo"
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()

    def moved(args):  # off and a rebind land between the command's first look and its own work
        record = json.loads((folder / "board.json").read_text())
        (folder / "board.json").write_text(json.dumps(dict(record, mail_instance_id=OTHER_INSTANCE), indent=2))
    monkeypatch.setattr(cli, "check_mail_first", moved)
    with pytest.raises(SystemExit) as stop:
        cli.main(["rounds", "demo", "--ack", "AceAlpha", "12", "--from", "CoolChief"])
    assert "moved to another Mail meanwhile" in str(stop.value) and not (folder / "acks.json").exists()


def test_a_watched_look_checks_every_row_it_reads(env, tmp_path):
    work, fake = watched_team(env, tmp_path)
    watcher_state(env, "active", targets={"CoolChief": fake.rows["CoolChief"]["mail_agent_id"],
                                          "AceAlpha": fake.rows["AceAlpha"]["mail_agent_id"]})
    rounds_file = work / ".orrery-board" / "demo" / "rounds.json"
    board(env, "rounds", "demo", "--quota", "off", "--from", "CoolChief")
    kept = {key: value for key, value in json.loads(rounds_file.read_text()).items() if key != "generation"}
    rows = {agent: dict(row) for agent, row in fake.rows.items()}
    for agent, change, said in (("BoldBeta", {"mail_agent_id": rows["AceAlpha"]["mail_agent_id"]}, "not its own"),
                                ("AceAlpha", {"mail_agent_id": 99}, "than the watcher enrolled"),
                                ("AceAlpha", {"mail_instance_id": OTHER_INSTANCE}, "row of another Mail"),
                                ("BoldBeta", {"project_key": "/work/demo-project"}, "names a Mail project in the row of BoldBeta")):
        fake.rows[agent] = dict(rows[agent], **change)  # a namesake bound to another identity, or another Mail
        for option in (("--review",), ("--ack", "AceAlpha", "12")):
            refused = board(env, "rounds", "demo", *option, "--from", "CoolChief", check=False)
            assert refused.returncode != 0 and said in refused.stderr, (option, change)
        fake.rows[agent] = dict(rows[agent])
    fake.project = "/work/demo-project"  # a roster naming a project too is no instance-scope answer
    for option in (("--review",), ("--ack", "AceAlpha", "12")):
        refused = board(env, "rounds", "demo", *option, "--from", "CoolChief", check=False)
        assert refused.returncode != 0 and "project" in refused.stderr
    fake.project = None
    assert {key: value for key, value in json.loads(rounds_file.read_text()).items() if key != "generation"} == kept
    assert not (rounds_file.parent / "acks.json").exists()
    assert board(env, "rounds", "demo", "--review", "--from", "CoolChief").returncode == 0


def test_a_topic_page_of_another_topic_or_out_of_order_is_unread(env, tmp_path, monkeypatch):
    team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    page = lambda numbers, **extra: dict({"ok": True, "topic": "demo", "order": "newest_first", "count": len(numbers),
                                          "has_more": False, "next_before_id": numbers[-1],
                                          "messages": [{"id": n, "ts_unix": n, "sender": "CoolChief", "recipients": []}
                                                       for n in numbers]},
                                         **extra)
    for reply in (page([3, 2, 1], topic="other"), page([1, 2, 3]), page([3, 3, 1]), page([3, 2, 1], count=5),
                  page([3, 2, 1], order="oldest_first")):
        monkeypatch.setattr(cli, "dashboard", lambda path, reply=reply: reply)
        with pytest.raises(ValueError):
            cli.topic_posts({"topic": "demo"})
    first = page([6, 5, 4], has_more=True)
    monkeypatch.setattr(cli, "dashboard", lambda path: first if "before_id" not in path else page([6, 5, 4]))
    with pytest.raises(ValueError):  # the first page again, said to be the last
        cli.topic_posts({"topic": "demo"})


def test_an_ended_run_whose_log_cannot_be_read_says_so(env, tmp_path, monkeypatch):
    team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    log = tmp_path / "run.log"
    log.write_text("ALL_DONE exit=7\n")
    monkeypatch.setattr(cli, "run_alive", lambda run: False)  # its process has gone (ps cannot run in this sandbox)
    run = {"running": True, "pid": 4242, "log": str(log), "running_since": "2026-12-21T10:00:00+00:00"}
    log.chmod(0)
    try:
        codes = [flag["code"] for flag in cli.one_run_flags(run, time.time())]
        assert codes[0] in ("run_ended", "run_just_ended") and "log_unreadable" in codes  # ended, how is not known
    finally:
        log.chmod(0o644)
    assert "log_unreadable" not in [flag["code"] for flag in cli.one_run_flags(run, time.time())]


def test_a_try_keeps_no_working_times_and_old_limits_are_no_flags(env, tmp_path, monkeypatch):
    work, fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    folder = work / ".orrery-board" / "demo"
    live = {"AceAlpha": {"name": "AceAlpha", "running": True, "act_state": "work"}}
    members = {"members": {"AceAlpha": {"desired": "active"}}}
    assert cli.seen_working(folder, members, live, save=False) and not (folder / "seen.json").exists()
    assert cli.seen_working(folder, members, live) and (folder / "seen.json").exists()
    quota = {"provider": "codex", "label": "Codex", "users": ["AceAlpha"], "unknown": ["5h"],
             "buckets": [{"id": "5h", "remaining_percent": 2}, {"id": "week", "remaining_percent": 80}]}
    assert cli.quota_items([quota], ()) == []  # 2 % is an earlier value: shown in the lines, not a flag now
    quota["unknown"] = []
    assert [item["buckets"] for item in cli.quota_items([quota], ())] == [["5h"]]


def test_git_that_fails_to_tell_is_not_outside_git(env, tmp_path, monkeypatch):
    work, _fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    folder = work / ".orrery-board" / "demo"
    broken = subprocess.CompletedProcess(["git"], 128, "", "fatal: bad config line 1 in file .git/config\n")
    outside = subprocess.CompletedProcess(["git"], 128, "", "fatal: not a git repository (or any of the parent directories)\n")
    monkeypatch.setattr(cli.subprocess, "run", lambda *args, **kwargs: broken)
    assert cli.watcher_mark_ignored(folder) is False
    monkeypatch.setattr(cli.subprocess, "run", lambda *args, **kwargs: outside)
    assert cli.watcher_mark_ignored(folder) is None


def test_a_mark_is_written_only_over_the_watchers_own(env, tmp_path, monkeypatch):
    work, fake = watched_team(env, tmp_path)
    board(env, "rounds", "demo", "--quota", "off", "--from", "CoolChief")  # the board records the watched Mail
    folder = work / ".orrery-board" / "demo"
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    mark = folder / "watcher.json"
    mark.write_text(json.dumps({"version": 2, "scope": "instance", "instance": OTHER_INSTANCE, "mode": "shadow",
                                "changed": time.time()}))
    for mode in ("off", "retired", "shadow"):
        with pytest.raises(ValueError):  # another watcher's mark, put there after this one looked
            cli.set_watcher_mark(folder, mode, WATCHED_INSTANCE)
    for odd in ("{damaged", "null", json.dumps({"version": 2, "scope": "instance", "instance": WATCHED_INSTANCE,
                                                "mode": "paused", "changed": time.time()})):
        mark.write_text(odd)  # damaged, a mark that says nothing, a mode no watcher writes: not written over
        with pytest.raises(ValueError):
            cli.set_watcher_mark(folder, "off", WATCHED_INSTANCE)
    mark.unlink()
    with pytest.raises(ValueError):  # no mark, and the board on another Mail: none is written there
        cli.set_watcher_mark(folder, "off", OTHER_INSTANCE)
    cli.set_watcher_mark(folder, "shadow", WATCHED_INSTANCE)
    record = json.loads((folder / "board.json").read_text())
    (folder / "board.json").write_text(json.dumps(dict(record, mail_instance_id=OTHER_INSTANCE)))  # moved by rebind
    with pytest.raises(ValueError):
        cli.set_watcher_mark(folder, "active", WATCHED_INSTANCE)
    cli.set_watcher_mark(folder, "off", WATCHED_INSTANCE)  # its own mark on a moved board: stopped, still
    assert json.loads(mark.read_text())["mode"] == "off"


def test_a_gone_run_waits_for_its_log_and_an_unobserved_row_has_unknown_summaries(env, tmp_path, monkeypatch):
    work, fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    folder = work / ".orrery-board" / "demo"
    log = tmp_path / "run.log"
    log.write_text("ALL_DONE exit=7\n")
    members = json.loads((folder / "members.json").read_text())
    members["members"]["AceAlpha"].update(running="batch", log=str(log), pid=4242, running_since="2026-12-21T10:00:00+00:00")
    (folder / "members.json").write_text(json.dumps(members))
    monkeypatch.setattr(cli, "process_table", lambda: {1: {"pid": 1}})  # ps works; 4242 is gone
    monkeypatch.setattr(cli, "table_alive", lambda table, run: False)
    log.chmod(0)
    try:
        assert cli.note_runs(folder) == []  # how it ended cannot be read yet: nothing kept, the run still marked
    finally:
        log.chmod(0o644)
    assert not json.loads((folder / "members.json").read_text())["members"]["AceAlpha"].get("end_logged")
    logged = cli.note_runs(folder)
    assert len(logged) == 1 and logged[0].get("exit") == 7  # once it reads, kept with its end
    row = {"harness_kind": "claude", "transcript_path": str(log), "observation": {"state": "unknown", "reason": "unobserved"}}
    assert cli.compactions(row, 0) is None


def test_rebuilt_and_reprinted_posts_check_the_final_roster(env, tmp_path, monkeypatch, capsys):
    team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli, chief = cli_module(), ["--from", "CoolChief"]
    board(env, "decide", "demo", "--quote", "go", *chief)
    real = cli.live_states
    changes = iter(zip(("AceAlpha", "NewNova", "FinalFinch", "ZenZeta", "QuietQuark"),
                       ("NewNova", "FinalFinch", "ZenZeta", "QuietQuark", "CalmCrow")))

    def live():
        board(env, "handover", "demo", *next(changes), "--no-annotate", *chief)
        return real()

    monkeypatch.setattr(cli, "live_states", live)
    for post in (["members", "demo", "--subject", "go", "--to", "all"],
                 ["decide", "demo", "--print", "D1", "--to", "FinalFinch"],
                 ["decide", "demo", "--dry-run", "--quote", "wait", "--to", "ZenZeta"],
                 ["decide", "demo", "--dry-run", "--amend", "D1", "--note", "wait", "--to", "QuietQuark"]):
        with pytest.raises(SystemExit, match="roster"):
            cli.main(post + chief)
        assert capsys.readouterr().out == ""


def test_a_post_or_a_decision_follows_a_hand_over_or_a_close_made_while_the_command_ran(env, tmp_path, monkeypatch, capsys):
    """O03 of the overall review (12-24): while members read its body, AceAlpha handed over; the post still woke
    AceAlpha, who had left, and decide kept a decision for such a post. The body is read first now, and what came in
    while the command asked the dashboard (here: right then) is seen before the post is given or the decision kept."""
    work, fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    real, folder, body = cli.live_states, work / ".orrery-board" / "demo", tmp_path / "body.md"
    body.write_text("@AceAlpha @BoldBeta please look\n")

    def meanwhile(*command):  # the first look at the dashboard: another command comes just then
        calls = []

        def live():
            if not calls:
                board(env, *command)
            calls.append(1)
            return real()
        monkeypatch.setattr(cli, "live_states", live)
    meanwhile("handover", "demo", "AceAlpha", "NewNova", "--no-annotate", "--from", "CoolChief")
    cli.main(["members", "demo", "--from", "CoolChief", "--to", "all", "--subject", "all hands", "--body-file", str(body)])
    out = capsys.readouterr()
    assert json.loads(out.out)["to"] == ["BoldBeta", "NewNova"] and "worked out again" in out.err
    meanwhile("handover", "demo", "NewNova", "ZenZeta", "--no-annotate", "--from", "CoolChief")
    with pytest.raises(SystemExit) as stopped:
        cli.main(["members", "demo", "--from", "CoolChief", "--to", "NewNova", "--subject", "@NewNova look", "--body-file", str(body)])
    assert "not on board demo: NewNova" in str(stopped.value) and capsys.readouterr().out == ""
    quote = tmp_path / "quote.md"
    quote.write_text("go with plan B\n")
    meanwhile("handover", "demo", "ZenZeta", "QuietQuark", "--no-annotate", "--from", "CoolChief")
    with pytest.raises(SystemExit) as stopped:
        cli.main(["decide", "demo", "--from", "CoolChief", "--to", "BoldBeta", "--quote-file", str(quote)])
    assert "changed while this command ran" in str(stopped.value) and capsys.readouterr().out == ""
    assert not (folder / "decisions.jsonl").exists() or not (folder / "decisions.jsonl").read_text().strip()
    meanwhile("close", "demo", "--why", "done", "--from", "CoolChief")
    with pytest.raises(SystemExit) as stopped:
        cli.main(["members", "demo", "--from", "CoolChief", "--to", "BoldBeta", "--subject", "@BoldBeta look", "--body-file", str(body)])
    assert "the board was closed meanwhile: nothing to post" in str(stopped.value) and capsys.readouterr().out == ""


def test_every_command_that_makes_a_post_follows_a_hand_over_made_meanwhile(env, tmp_path, monkeypatch, capsys):
    """As members and decide do: a decision's correction, the board's last post, a plan change told, a mail taken in."""
    work, fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    folder, body, chief = work / ".orrery-board" / "demo", tmp_path / "body.md", ("--from", "CoolChief")
    body.write_text("words\n")
    board(env, "decide", "demo", "--quote", "go", "--note", "x", *chief)

    def meanwhile(function, old, new, *command):
        cli, calls = cli_module(), []
        real = getattr(cli, function)

        def slow(*args, **more):
            if not calls:
                calls.append(1)
                board(env, "handover", "demo", old, new, "--no-annotate", *chief)
            return real(*args, **more)
        monkeypatch.setattr(cli, function, slow)
        if command[0] == "adopt":
            monkeypatch.setattr(cli, "board_mail", lambda *args, **more: slow(*args, **more) and {"outside": [{"id": 5, "sender": "BoldBeta", "body": "b"}]})
        capsys.readouterr()
        try:
            cli.main([command[0], "demo", *command[1:], *chief])
        except SystemExit as stopped:
            return str(stopped)
        post = json.loads(capsys.readouterr().out.splitlines()[-1])
        return post["to"], post["bcc"]
    assert "nothing was kept. Run it again" in meanwhile("live_states", "AceAlpha", "NewNova", "decide", "--amend", "D1", "--note", "y")
    assert len((folder / "decisions.jsonl").read_text().splitlines()) == 1
    assert meanwhile("live_states", "NewNova", "ZenZeta", "plan", "task", "a", "--title", "A", "--owner", "NewNova", "--why", "w", "--announce") == ([], ["BoldBeta", "ZenZeta"])
    assert meanwhile("board_mail", "ZenZeta", "QuietQuark", "adopt", "5") == ([], ["BoldBeta", "QuietQuark"])
    assert "it stays open. Run it again" in meanwhile("text_from", "QuietQuark", "LastLight", "close", "--why", "done", "--body-file", str(body))
    assert not json.loads((folder / "board.json").read_text()).get("closed")


def test_a_run_begun_after_a_round_read_ps_is_not_found_gone(env, tmp_path, monkeypatch):
    """O04 of the overall review (12-24): a round read ps, then a run was launched before it read the roster. The new
    process was not in the table, so the round kept a run that was going as gone, and its end was never read again."""
    work, fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    folder, real, started = work / ".orrery-board" / "demo", cli.process_table, []

    def stale():  # the table first, then the run begins and goes on the roster: the round has not read it yet
        table = real()
        process = subprocess.Popen(["sleep", "30"])
        started.append(process)
        board(env, "set", "demo", "AceAlpha", "--run", "new", "--running", "fit", "--pid", str(process.pid))
        return table
    monkeypatch.setattr(cli, "process_table", stale)
    try:
        assert cli.note_runs(folder) == []
        run = json.loads((folder / "members.json").read_text())["members"]["AceAlpha"]["runs"]["new"]
        assert run["pid"] == started[0].pid and not run.get("end_logged")
        # What a page or a command asks within PROCESS_SECONDS of an earlier ps call: not gone either.
        cli._recent_ps.update(table=real(), at=time.monotonic(), taken=time.time() - 0.5)
        process = subprocess.Popen(["sleep", "30"])
        started.append(process)
        later = {"pid": process.pid, "pid_started": cli.process_start(process.pid), "running": "next"}
        cli._recent_ps["table"].pop(process.pid, None)
        assert cli.run_alive(later) is True
        members = {"members": {"AceAlpha": {"runs": {"next": later}}}}
        assert "alive" not in cli.runs_now(members)[0]
        monkeypatch.setattr(cli, "process_table", real)
        started[0].kill()
        started[0].wait()
        logged = cli.note_runs(folder)  # once it is gone, the next round tells
        assert [(entry["run"], entry["how"]) for entry in logged] == [("new", "gone")]
    finally:
        cli._recent_ps.update(at=None)  # no other test reads this table
        for process in started:
            process.kill()
            process.wait()


def test_launch_starts_no_run_on_a_log_another_run_follows_and_ends_it_on_a_line_of_its_own(env, tmp_path):
    """O02 of the overall review (12-24): two runs launched one after the other on one log (the first failed, the second
    began before a round had read the first's end) were both kept and taken off as ok, as each read the last line of the
    log as its own end. And output that did not end its last line swallowed the end line: loss=4ALL_DONE exit=7."""
    work, fake = team(env, tmp_path)
    folder, ace = work / ".orrery-board" / "demo", dict(env, AGENT_NAME="AceAlpha")
    log, runs = tmp_path / "batch.log", lambda: json.loads((folder / "members.json").read_text())["members"]["AceAlpha"].get("runs") or {}
    board(ace, "launch", "demo", "AceAlpha", "--run", "fit", "--log", str(log), "--", "sh", "-c", "printf loss=4; exit 7")
    for _ in range(100):
        if "ALL_DONE" in log.read_text():
            break
        time.sleep(0.1)
    assert log.read_text().splitlines()[-2:] == ["loss=4", "ALL_DONE exit=7"]
    refused = board(ace, "launch", "demo", "AceAlpha", "--run", "opt", "--log", str(log), "--", "true", check=False)
    assert refused.returncode != 0 and "AceAlpha's run fit (sh -c 'printf loss=4; exit 7') follows" in refused.stderr
    assert "Nothing was started" in refused.stderr and sorted(runs()) == ["fit"]
    assert log.read_text().splitlines()[-1] == "ALL_DONE exit=7"  # nothing ran on it
    other = board(env, "launch", "demo", "BoldBeta", "--log", str(tmp_path / "." / "batch.log"), "--", "true", check=False)
    assert other.returncode != 0 and "follows" in other.stderr  # another member's run on the log, by another path, too
    board(ace, "set", "demo", "AceAlpha", "--run", "fit", "--running", "")  # once it is off the roster, the log is free
    history = lambda: [(entry["run"], entry["exit"]) for entry in map(json.loads, (folder / "runs.jsonl").read_text().splitlines())]
    assert history() == [("fit", 7)]
    board(dict(ace, log="mine"), "launch", "demo", "AceAlpha", "--run", "opt", "--log", str(log), "--", "sh", "-c", "echo log=$log; sleep 30")
    assert sorted(runs()) == ["opt"]
    # The same name takes the same log, but not while the run it replaces goes on: that one would still write its end there.
    again = board(ace, "launch", "demo", "AceAlpha", "--run", "opt", "--log", str(log), "--", "true", check=False)
    assert again.returncode != 0 and "stop that run first (its process %d still writes there)" % runs()["opt"]["pid"] in again.stderr
    os.link(str(log), str(tmp_path / "second-name.log"))
    assert "follows" in board(ace, "launch", "demo", "AceAlpha", "--run", "new", "--log", str(tmp_path / "second-name.log"), "--", "true", check=False).stderr
    assert "log=mine" in log.read_text()  # a variable of the caller's own named log is left alone
    os.killpg(runs()["opt"]["pid"], signal.SIGKILL)


def test_a_stopped_launch_never_inherits_an_earlier_success(env, tmp_path):
    work, _ = team(env, tmp_path)
    cli, folder, log = cli_module(), work / ".orrery-board" / "demo", tmp_path / "fit.log"
    log.write_text("ALL_DONE exit=0\n")
    board(env, "launch", "demo", "AceAlpha", "--run", "fit", "--log", str(log), "--", "sleep", "5")
    run = roster_of(work)["AceAlpha"]["runs"]["fit"]
    pid = run["pid"]
    assert pid > 1 and os.getpgid(pid) == pid
    os.killpg(pid, signal.SIGTERM)
    for _ in range(100):
        if cli.pid_alive(run) is False:
            break
        time.sleep(.02)
    assert cli.pid_alive(run) is False
    os.utime(log, None)  # old last line, but too close in time to rule it out by mtime
    assert log.read_text() == "ALL_DONE exit=0\n"
    [entry] = cli.note_runs(folder)
    assert "exit" not in entry and not cli.own_line(run)
    board(dict(env, AGENT_NAME="AceAlpha"), "members", "demo", "--subject", "done", "--to", "CoolChief")
    assert "fit" in roster_of(work)["AceAlpha"]["runs"]
    log.write_text("ALL_DONE exit=0\nALL_DONE exit=7\n")
    assert cli.own_line(run) == "ALL_DONE exit=7"
    log.rename(tmp_path / "old.log")
    log.write_text("ALL_DONE exit=0\nALL_DONE exit=0\n")
    assert not cli.own_line(run)


def test_a_launched_runs_end_outlives_a_restart_an_exfat_disk_and_a_log_begun_again(env, tmp_path, monkeypatch):
    """Review 25: a volume's device number is another after a restart of the Mac; a new log on an exFAT disk gets another file
    number with its first byte; and the program may itself begin the log it was given again (tee, >)."""
    work, _ = team(env, tmp_path)
    cli, real, first = cli_module(), os.fstat, "ALL_DONE exit=0\n"
    for name, before, command in (("again", first, "exit 3"), ("new", "", "exit 3"),
                                  ("shorter", "a line of the first time\n" * 9 + first, 'echo step > "$0"; exit 3'),
                                  ("longer", first, 'echo step > "$0"; exit 3')):
        log = tmp_path / (name + ".log")
        log.write_text(before)
        board(env, "launch", "demo", "AceAlpha", "--run", name, "--log", str(log), "--", "sh", "-c", command, str(log))
        for _ in range(100):
            if "exit=3" in log.read_text():
                break
            time.sleep(.02)
        run = roster_of(work)["AceAlpha"]["runs"][name]
        with monkeypatch.context() as m:
            m.setattr(os, "fstat", lambda fd: SimpleNamespace(st_dev=real(fd).st_dev + 3, st_size=real(fd).st_size,
                                                              st_ino=real(fd).st_ino + (name == "new")))
            assert cli.own_line(run) == "ALL_DONE exit=3", name


def test_a_run_that_was_only_announced_leaves_no_history_when_it_is_launched(env, tmp_path):
    work, _ = team(env, tmp_path)
    board(env, "set", "demo", "AceAlpha", "--running", "getting the fit ready", "--for", "")
    board(env, "launch", "demo", "AceAlpha", "--log", str(tmp_path / "fit.log"), "--", "true")
    assert roster_of(work)["AceAlpha"]["pid"] and not (work / ".orrery-board" / "demo" / "runs.jsonl").read_text()


def test_set_after_a_local_exit_keeps_its_code_and_drops_the_old_pid(env, tmp_path):
    work, _ = team(env, tmp_path)
    folder, cli = work / ".orrery-board" / "demo", cli_module()
    opts = ("demo", "AceAlpha", "--run", "fit")
    fit = lambda: roster_of(work)["AceAlpha"]["runs"]["fit"]
    a, b = tmp_path / "a.log", tmp_path / "b.log"
    board(env, "launch", *opts, "--log", str(a), "--", "sh", "-c", "exit 7")
    for _ in range(100):
        if cli.pid_alive(fit()) is False:
            break
        time.sleep(.02)
    assert cli.pid_alive(fit()) is False and not fit().get("end_logged")
    board(env, "set", *opts, "--running", "slurm job 99", "--log", str(b))
    assert fit()["log"] == str(b) and not ({"pid", "pid_started", "log_origin", "end_logged"} & fit().keys())
    [entry] = (folder / "runs.jsonl").read_text().splitlines()
    assert json.loads(entry)["exit"] == 7
    board(env, "set", *opts, "--running", "local", "--pid", str(os.getpid()))
    board(env, "set", *opts, "--running", "better label")
    assert fit()["pid"] == os.getpid()
    tried = board(env, "set", *opts, "--log", str(a), "--running", "other", check=False)
    assert tried.returncode and fit()["log"] == str(b) and fit()["pid"] == os.getpid()


def test_launch_leaves_an_unreadable_predecessors_result_for_a_retry(env, tmp_path):
    work, _ = team(env, tmp_path)
    log = tmp_path / "fit.log"
    log.write_text("ALL_DONE exit=7\n")
    options = ("demo", "AceAlpha", "--run", "fit", "--log", str(log))
    with subprocess.Popen(["sleep", "20"]) as previous:
        try:
            board(env, "set", *options, "--running", "first", "--pid", str(previous.pid))
        finally:
            previous.terminate()
    log.chmod(0o200)  # append is possible, but reading the earlier end is not
    try:
        refused = board(env, "launch", *options, "--", "true", check=False)
    finally:
        log.chmod(0o600)
    assert refused.returncode and "nothing was started" in refused.stderr
    assert roster_of(work)["AceAlpha"]["runs"]["fit"]["running"] == "first"
    board(env, "launch", *options, "--", "true")
    [entry] = (work / ".orrery-board" / "demo" / "runs.jsonl").read_text().splitlines()
    assert json.loads(entry)["exit"] == 7


def test_launch_freezes_a_predecessor_that_ended_while_waiting(env, tmp_path, monkeypatch):
    work, _ = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli, folder = cli_module(), work / ".orrery-board" / "demo"
    note, put = cli.note_ends, cli.set_member
    for name in ("with_pid", "without_pid"):
        log = tmp_path / name
        log.touch()
        opts = ["demo", "AceAlpha", "--run", name, "--log", str(log)]
        with subprocess.Popen(["sleep", "20"]) as first:
            try:
                board(env, "set", *opts, "--running", name, *(["--pid", str(first.pid)] if name == "with_pid" else []))

                def end(*args):
                    note(*args)
                    log.write_text("ALL_DONE exit=7\n")
                    first.terminate()
                    first.wait()

                def late(*args):
                    for _ in range(100):
                        if "ALL_DONE exit=0" in log.read_text():
                            return put(*args)
                        time.sleep(.02)
                    pytest.fail("second run did not finish")

                monkeypatch.setattr(cli, "note_ends", end)
                monkeypatch.setattr(cli, "set_member", late)
                cli.main(["launch", *opts, "--running", "next", "--", "true"])
            finally:
                first.terminate()
        history = [json.loads(line) for line in (folder / "runs.jsonl").read_text().splitlines()]
        assert [(r["what"], r.get("exit")) for r in history if r["run"] == name] == [(name, 7)]


def test_how_a_run_ended_is_read_before_another_writes_to_its_log(env, tmp_path, monkeypatch):
    """A run that failed, started again under its name on its log (the usual way), was kept as ok when the new one was
    quick: its end was read once the new one had written its own. So were two runs put on one log with set --pid."""
    work, fake = team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    folder, log = work / ".orrery-board" / "demo", tmp_path / "run.log"
    history = lambda: [(entry["what"], entry.get("exit")) for entry in map(json.loads, (folder / "runs.jsonl").read_text().splitlines())]

    def written(times):
        for _ in range(100):
            if log.exists() and log.read_text().count("ALL_DONE") == times:
                return
            time.sleep(0.05)
    cli = cli_module()
    real, times = cli.set_member, []

    def late(*args):  # the roster comes after the start: by then this run is over, and says so in the log
        times.append(1)
        written(len(times))
        return real(*args)
    monkeypatch.setattr(cli, "set_member", late)
    for what, code in (("one", "7"), ("two", "0")):
        cli.main(["launch", "demo", "AceAlpha", "--run", "fit", "--running", what, "--log", str(log), "--", "sh", "-c", "exit " + code])
    assert history() == [("one", 7)]
    for name, code in (("three", "7"), ("four", "0")):
        process = subprocess.Popen(["sh", "-c", "sleep 1.1; echo ALL_DONE exit=%s >> %s" % (code, log)])
        board(env, "set", "demo", "BoldBeta", "--run", name, "--running", name, "--pid", str(process.pid), "--log", str(log))
        process.wait()
    cli.note_runs(folder)
    assert history() == [("one", 7), ("two", 0), ("three", 7), ("four", 0)]


def test_a_start_that_ps_tells_a_second_early_is_no_run_from_before(env):
    """On Linux ps reckons a start from a boot time that may be a second off."""
    cli, taken = cli_module(), 1797934700.95
    run = lambda at: {"pid": 1, "pid_started": time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(at))}
    assert cli.began_since(run(1797934700 - 1), taken) and not cli.began_since(run(1797934700 - 60), taken)


def test_a_last_page_naming_the_cursor_and_a_time_read_late_are_not_taken_at_their_word(env, tmp_path, monkeypatch):
    team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    first = {"ok": True, "topic": "demo", "has_more": True, "next_before_id": 4,
             "messages": [{"id": n, "ts_unix": n, "sender": "CoolChief", "recipients": []} for n in (6, 5, 4)]}
    last = {"ok": True, "topic": "demo", "has_more": False, "next_before_id": 4,  # the cursor, not its own last post
            "messages": [{"id": n, "ts_unix": n, "sender": "CoolChief", "recipients": []} for n in (3, 2, 1)]}
    monkeypatch.setattr(cli, "dashboard", lambda path: first if "before_id" not in path else last)
    with pytest.raises(ValueError):
        cli.topic_posts({"topic": "demo"})
    for odd in (True, 1.0, "1"):  # the right number, not as a number
        monkeypatch.setattr(cli, "dashboard", lambda path, odd=odd: first if "before_id" not in path
                            else dict(last, next_before_id=odd))
        with pytest.raises(ValueError):
            cli.topic_posts({"topic": "demo"})
    monkeypatch.setattr(cli, "dashboard", lambda path: first if "before_id" not in path
                        else dict(last, messages=[], next_before_id=4))
    with pytest.raises(ValueError):  # no posts, yet a last one named
        cli.topic_posts({"topic": "demo"})
    monkeypatch.setattr(cli, "dashboard", lambda path: first if "before_id" not in path else dict(last, next_before_id=1))
    assert sorted(cli.topic_posts({"topic": "demo"})) == [1, 2, 3, 4, 5, 6]
    log = tmp_path / "run.log"
    log.write_text("working\n")
    real, failures = cli.os.path.getmtime, []

    def flaky(path):  # the log's time cannot be read, once
        if not failures:
            failures.append(path)
            raise OSError(5, "Input/output error")
        return real(path)
    monkeypatch.setattr(cli.os.path, "getmtime", flaky)
    run = {"running": True, "log": str(log), "running_since": "2026-12-21T10:00:00+00:00"}
    codes = [flag["code"] for flag in cli.one_run_flags(run, time.time())]
    assert failures and "log_missing" not in codes  # read again, it is there: not missing
    monkeypatch.setattr(cli.os.path, "getmtime", lambda path: (_ for _ in ()).throw(OSError(5, "Input/output error")))
    assert [flag["code"] for flag in cli.one_run_flags(run, time.time())] == ["log_unreadable"]  # there, time unknown


def test_a_look_by_hand_refused_at_its_saving_writes_no_run_history(env, tmp_path, monkeypatch):
    work, fake = watched_team(env, tmp_path)
    watcher_state(env, "active")
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    calls = []
    monkeypatch.setattr(cli, "note_runs", lambda directory, *args, **kwargs: calls.append(directory) or [])
    real = cli.locked

    @contextlib.contextmanager
    def switching_at_saving(directory, *args, **kwargs):  # a switch begins just as the look saves
        if not args and not kwargs and any(frame.name == "cmd_rounds" for frame in traceback.extract_stack()):
            watcher_state(env, "active", switching={"from": "active", "to": "shadow", "at": time.time()})
        with real(directory, *args, **kwargs) as held:
            yield held
    monkeypatch.setattr(cli, "locked", switching_at_saving)
    with pytest.raises(SystemExit):
        cli.main(["rounds", "demo", "--review", "--from", "CoolChief"])
    assert calls == []  # nothing of the refused look, not even the run history
    monkeypatch.setattr(cli, "locked", real)
    watcher_state(env, "active")
    cli.main(["rounds", "demo", "--review", "--from", "CoolChief"])
    assert len(calls) == 1  # a kept look writes it


def test_a_log_time_that_fails_once_is_read_again_wherever_it_is_read(env, tmp_path, monkeypatch):
    team(env, tmp_path)
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    log = tmp_path / "run.log"
    log.write_text("ALL_DONE exit=7\n")
    old = time.time() - 3600
    os.utime(log, (old, old))
    real, failures = cli.os.path.getmtime, []

    def once(path):
        if not failures:
            failures.append(path)
            raise OSError(5, "Input/output error")
        return real(path)
    monkeypatch.setattr(cli.os.path, "getmtime", once)
    assert cli.log_minutes({"log": str(log)}, time.time()) == 60 and failures  # the expected-time check reads it too
    assert cli.log_minutes({"log": str(tmp_path / "none.log")}, time.time()) is None  # missing is missing


def test_a_complete_gathering_reads_no_kept_posts_and_no_pairs(env, tmp_path, monkeypatch):
    work, fake = team(env, tmp_path)
    fake.messages = post_rows(1401, "CoolChief", {"AceAlpha": "to", "BoldBeta": "to"}, "[demo] start", "go", 40)
    board(env, "status", "demo", "--json")  # an ordinary look keeps the posts it read (posts.json)
    folder = work / ".orrery-board" / "demo"
    assert (folder / "posts.json").exists()
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli = cli_module()
    directory, record, members, plan = cli.load("demo")
    with pytest.raises(ValueError):  # no topic API on this dashboard: the pairs would not be complete
        cli.board_mail("demo", live={}, record=False, keep=False, complete=True)
    fake.topic_api = True
    fake.messages = []  # the dashboard now has none: a complete gathering does not bring back the kept #1401
    mail = cli.board_mail("demo", live={}, record=False, keep=False, complete=True)
    assert mail["posts"] == {} or 1401 not in mail["posts"]
    fake.version_soft_fail = True
    with pytest.raises(ValueError):
        cli.board_mail("demo", live={}, record=False, keep=False, complete=True)


def test_limits_read_with_no_value_or_an_earlier_one_are_unknown(tmp_path):
    cli = cli_module()
    members = {"members": {"AceAlpha": {"desired": "active"}}}
    live = {"AceAlpha": {"name": "AceAlpha", "running": True, "harness": "codex-cli", "program": "codex"}}
    data = {"providers": [{"provider": "codex", "status": "ok", "partial": True, "degraded": True, "buckets": [
        {"id": "weekly", "value_status": "unknown"}, {"id": "5h", "remaining_percent": 74, "value_status": "previous"},
        {"id": "spark", "remaining_percent": 6, "value_status": "current"}]}]}
    quotas = cli.board_quotas(members, live, data)
    assert quotas and quotas[0]["partial"] is True and quotas[0]["unknown"] == ["5h", "weekly"]  # it draws on codex


def since_script(language, run):
    """Exercise the real click handler and comparison rendering against a fixed clock and browser-local storage."""
    if not shutil.which("node"):
        pytest.skip("node runs the page's own functions here")
    page = (ROOT / "viewer" / "index.html").read_text(encoding="utf-8")
    script = "const navigator = {language: %s};\n" % json.dumps(language)
    script += page[page.index("const T = {"):page.index("// Only the owner can clear")]
    script += re.search(r"const esc = .*", page)[0] + "\n"
    script += page[page.index("const store = {"):page.index("let current =")]
    script += page[page.index("const tagged ="):page.index("// A name in the address")]
    script += page[page.index("// ── since the last explicit check"):page.index("// What was searched")]
    for name in ("ago", "stamp", "hashParts"):
        script += re.search(r"function %s\(.*?\n\}" % name, page, re.S)[0] + "\n"
    script += """
    const drawn = {}, memory = new Map(), toastLog = [], toast = msg => toastLog.push(msg);
    const location = {hash:""}, requests = [], paths = [], flashes = [], flash = el => flashes.push(el.id);
    const read = 1800000000, button = {closest: () => button, isConnected:true};
    const icon = () => "", face = () => "", setTimeout = () => 1, clearTimeout = () => {};
    const hasExit = row => row.exit != null, exitWords = n => "exit " + n;
    const makeBox = id => ({id, hidden:true, isConnected:true, scrollIntoView() {}, replaceChildren(){this.innerHTML="";},
      querySelector(q) { return q === ".check-action" ? button : null; }});
    const boxes = {index:makeBox("index"), boardChanges:makeBox("boardChanges")}, $ = id => boxes[id];
    boxes.index.hidden = false;
    Object.defineProperty(boxes.index, "innerHTML", {
      get(){return this.html;}, set(value){
        this.html = value;
        if (boxes.checkAll) boxes.checkAll.isConnected = false;
        boxes.checkAll = value.includes('id="checkAll"') ? {isConnected:true} : null;
      }
    });
    const localStorage = {getItem:k => memory.get(k) ?? null, setItem:(k,v) => memory.set(k,v)};
    Date.now = () => (read + 28800) * 1000;
    let revision = 1, current = null, lastBoard = null;
    const reads = [], replies = new Map();
    let offline = false;
    const fetch = async (path, opts) => {
      const q = new URL(path, "http://example.invalid").searchParams, name = q.get("name");
      reads.push(path);
      if (offline) throw Error("offline");
      if (q.has("source")) {
        paths.push([name,q.get("source"),q.get("generation")]);
        return {ok:true, headers:{get:() => null}, json:async () => ({quote:"the original decision"})};
      }
      const marks = JSON.parse(q.get("since")), result = {};
      for (const [key, previous] of Object.entries(name ? {[name]:marks} : marks)) {
        const position = {scope:key, plan:revision};
        if (name) position.reports = ["2026-12-26"];
        result[key] = replies.get(key) || {position, state:previous ? "ready" : "first", issues:{},
          counts:previous ? {done:revision - previous.plan,owner:0,failed:0,success:0,unknown:0,decisions:0} : {}, sources:{}};
      }
      requests.push(marks);
      const tag = JSON.stringify(result);
      return {ok:true,status:opts.headers["If-None-Match"] === tag ? 304 : 200,
        headers:{get:k => k === "ETag" ? tag : String(read + revision - 1)}, json:async () => result};
    };
    const click = async box => {
      if (box === boxes.index) $("checkAll").onclick();
      else box.onclick({target:button});
      await new Promise(r => setImmediate(r));
    };
    (async () => {
    """ + run + "\n})().catch(e => {console.error(e); process.exitCode = 1;});"
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)


@pytest.mark.parametrize("language", ["ja-JP", "en-US"])
def test_home_card_totals_and_title_include_every_journal_outcome_and_link_to_board_changes(language):
    result = since_script(language, """
    const list = [{name:"demo"}], mark = {scope:"demo", plan:1, at:read, reports:["private"]};
    store.set(checkKey("demo"), JSON.stringify(mark));
    const counts = {success:1, failed:2, unknown:3, owner:4, done:5, decisions:6};
    // Even a response with report data must keep it off the home page, including its tooltip.
    const data = {state:"ready", position:{scope:"demo",plan:2}, counts:{...counts,reports:700},
      issues:{reports:"missing"}, sources:{reports:[{id:"2026-12-01", title:"private report", at:"2026-12-01"}]}};
    replies.set("demo",data);
    await refreshChanges(list,false);
    const html = $("index").innerHTML;
    location.hash = html.match(/href="(#[^"]+)"/)[1];
    current = hashParts()[0];
    replies.set("demo",{...data,issues:{}});
    await refreshChanges(list,true);
    await refreshChanges(list,true);
    console.log(JSON.stringify({html, when:checkTime(read), breakdown:checkCounts(counts), flashes, current,
      detail:$("boardChanges").innerHTML, requests, mark:checkRow(list[0]).mark}));
    """)
    ja, html = language.startswith("ja"), result["html"]
    label = "前回から 21 件" if ja else "21 changes since last check"
    assert html.count(label) == 1 and 'href="#demo/changes"' in html and "bc-change more" in html
    title = re.search(r'class="bc-change more" title="([^"]+)"', html)[1]
    assert result["when"] in title and result["breakdown"] in title
    words = (["計算 6", "成功 1", "失敗 2", "成否不明 3", "判断待ち 4", "済み 5", "決定 6"] if ja else
             ["Runs 6", "Succeeded 1", "Failed 2", "Outcome unknown 3", "New decisions needed 4", "Done 5", "Decisions 6"])
    assert all(s in title for s in words)
    assert all(s not in html for s in ("レポート", "Reports", "700", "private", "homeChanges", "check-details", "ix-inbox"))
    assert "reports" not in result["requests"][0]["demo"] and result["mark"]["reports"] == ["private"]
    assert result["current"] == "demo" and result["flashes"] == ["boardChanges"]
    assert "check-details" in result["detail"] and "private report" in result["detail"]
    assert ("ここまで確認した" if ja else "Mark as checked") in result["detail"]


@pytest.mark.parametrize("language", ["ja-JP", "en-US"])
def test_home_card_distinguishes_first_quiet_and_unavailable_even_with_partial_counts(language):
    result = since_script(language, """
    const zeros = {failed:0,success:0,unknown:0,owner:0,done:0,decisions:0}, b = {name:"demo"};
    function show(state, counts, issues = {}) {
      const mark = state === "first" ? null : {at:read};
      return boardCard(b, true, {data:{state, counts, issues}, mark});
    }
    const quiet = show("ready", {...zeros, reports:4}), first = show("first", {}, {runs:"absent", decisions:"absent"});
    const problems = [show("ready", {...zeros, done:3}, {runs:"missing"}), show("ready", zeros, {plan:"gap"}),
      show("moved",{}), show("lost",{}), show("ready", zeros, {decisions:"unreadable"}), show("unavailable",{}),
      show("ready", {...zeros, success:null})];
    console.log(JSON.stringify({quiet,first,problems,when:checkTime(read)}));
    """)
    ja = language.startswith("ja")
    assert ("まだ確認していません" if ja else "Not checked yet") in result["first"]
    assert ("前回から変化なし" if ja else "No changes since last check") in result["quiet"]
    assert result["when"] in result["quiet"]
    for html in [result["first"], result["quiet"], *result["problems"]]:
        assert 'href="#demo"' in html and 'class="bc-change"' in html
        assert all(t not in html for t in ("0 件", "0 changes", "bc-change more", "check-caution", "Reports", "レポート"))
    reasons = (["記録が欠けています", "記録が入れ替わり", "Mail 移転", "前回の確認記録を読めません", "記録が不完全", "差分を取得", "差分を取得"]
               if ja else ["Missing history", "History replaced", "Mail or board changed", "Could not read the last check",
                           "Incomplete or unreadable", "Changes unavailable", "Changes unavailable"])
    assert len(result["problems"]) == len(reasons)
    for html, why in zip(result["problems"], reasons):
        assert ("分かりません" if ja else "Changes since last check unknown") in html
        title = re.search(r'class="bc-change" title="([^"]+)"', html)[1]
        assert why in title and result["when"] in title


def test_home_card_one_button_checks_only_visible_open_boards_in_batches_and_respects_other_tabs():
    result = since_script("ja-JP", """
    const active = Array.from({length:13}, (_,i) => ({name:"b"+i}));
    const other = [{name:"past",closed:{at:"2026-12-01"}},{name:"damaged",error:"bad file"},{name:"away",archived:{by:"owner"}}];
    const list = active.concat(other);
    await refreshChanges(other,false);
    const noOpen = [$("index").innerHTML, reads.length];
    await refreshChanges(list,false);
    const first = $("index").innerHTML, initialReads = requests.slice();
    // Same HTML, different positions. The button must use the latest displayed snapshot.
    revision++;
    await refreshChanges(list,false);
    const identical = first === $("index").innerHTML;
    const newer = {scope:"b0",plan:2,at:read+999};
    store.set(checkKey("b0"), JSON.stringify(newer));
    await click($("index"));
    const marks = list.map(b => checkRow(b).mark);
    const quiet = $("index").innerHTML;
    renderIndex(list);
    console.log(JSON.stringify({noOpen,first,initialReads,identical,marks,quiet,redrawn:$("index").innerHTML,
      toast:toastLog.pop(),newer,reads}));
    """)
    no_open, reads = result["noOpen"]
    assert "checkAll" not in no_open and "bc-change" not in no_open and reads == 0
    assert "past" in no_open and "bad file" in no_open and "away" not in no_open
    html = result["first"]
    assert html.count("まだ確認していません") == 13 and html.count("ここまで確認した") == 1 and "homeChanges" not in html
    assert re.search(r'<section class="ix-sec open"><h2>[^<]+<span class="tag">13</span>.*?id="checkAll".*?</h2>', html)
    assert [len(r) for r in result["initialReads"]] == [12, 1]
    assert [key for batch in result["initialReads"] for key in batch] == ["b%d" % i for i in range(13)]
    assert result["identical"] and result["marks"][0] == result["newer"] and "別の画面" in result["toast"]
    assert all(m["plan"] == 2 and m["at"] == 1800000001 for m in result["marks"][1:13])
    assert result["marks"][13:] == [None] * 3
    assert result["quiet"] == result["redrawn"] and result["quiet"].count("前回から変化なし") == 13
    assert len(result["reads"]) == 6 and all(p.startswith("/api/changes?") for p in result["reads"])


def test_home_card_redraw_immediately_after_the_press_keeps_the_check_and_updates_the_new_cards():
    result = since_script("ja-JP", """
    const b = {name:"only"}, list = [b];
    await refreshChanges(list,false);
    const old = $("checkAll");
    old.onclick();
    const saved = checkRow(b).mark;
    b.goal = "updated";
    renderIndex(list);  // replace the button before the queued comparison runs
    const stayedDisabled = $("checkAll").disabled;
    await new Promise(resolve => setImmediate(resolve));
    const quiet = $("index").innerHTML;
    renderIndex(list,false);
    const offlineCard = $("index").innerHTML, disabled = $("checkAll").disabled;
    replies.set(b.name, {state:"archived"});  // archived while a comparison is in flight
    await refreshChanges(list,false);
    const archived = $("index").innerHTML;
    renderIndex(list,false);  // expiring an old list must not bring the archived card back
    console.log(JSON.stringify({saved, stayedDisabled, quiet, offlineCard, disabled, when:checkTime(read), archived, expired:$("index").innerHTML,
      kept:checkRow(b).mark, replaced:!old.isConnected}));
    """)
    assert result["replaced"] and result["stayedDisabled"] and result["saved"] == result["kept"] and result["kept"]["plan"] == 1
    assert "前回から変化なし" in result["quiet"] and "updated" in result["quiet"]
    assert result["disabled"] and result["when"] in result["offlineCard"] and "分かりません" in result["offlineCard"]
    assert "差分を取得できません" in result["offlineCard"] and "変化なし" not in result["offlineCard"]
    for html in (result["archived"], result["expired"]):
        assert 'href="#only"' not in html and "checkAll" not in html and "bc-change" not in html


def test_archive_check_saves_the_displayed_boards_immediately_even_offline():
    result = since_script("ja-JP", """
    const home = $("index"), detail = $("boardChanges"), mark = name => checkRow({name}).mark;
    const all = [{name:"other"}, {name:"hidden"}, {name:"changed"}];
    for (const b of all) store.set(checkKey(b.name), JSON.stringify({scope:b.name, plan:1, at:read}));
    const before = mark("hidden");
    all[1].archived = {by:"owner"};
    await refreshChanges(all, false);
    const quiet = home.innerHTML;
    revision++;
    await refreshChanges(all, false);
    const delta = home.innerHTML;
    const queries = requests.slice();
    all[2].archived = {by:"owner"};  // "changed" was on screen when the owner read this panel
    revision++;
    offline = true;
    reads.length = 0;
    $("checkAll").onclick();
    const states = [mark("hidden"),mark("changed"),mark("other")];
    const immediate = [reads.length, toastLog.at(-1)];
    await new Promise(resolve => setImmediate(resolve));
    const after = [mark("hidden"),mark("changed"),mark("other")];
    offline = false;
    await refreshChanges([all[1]], true);
    const skipped = detail.hidden && !detail.onclick && !detail.innerHTML;
    await refreshChanges([all[0]], true);
    await refreshChanges([{...all[0], archived:{by:"owner"}}], true);
    const cleared = detail.hidden && !detail.onclick && !detail.innerHTML;
    console.log(JSON.stringify({before, quiet, delta, queries, states, immediate, after, reads, skipped, cleared}));
    """)
    assert result["quiet"].count("前回から変化なし") == 2 and result["delta"].count("前回から 1 件") == 2
    assert "hidden" not in result["delta"] and all("hidden" not in r for r in result["queries"])
    assert result["immediate"] == [0, "確認しました"] and result["states"] == result["after"]
    assert result["states"][0] == result["before"] and result["before"]["plan"] == 1
    assert [(s["plan"], s["at"]) for s in result["states"][1:]] == [(2, 1800000001)] * 2
    assert result["skipped"] and result["cleared"] and all(p.startswith("/api/changes?") for p in result["reads"])


def test_a_check_is_saved_before_an_immediate_redraw_or_navigation():
    result = since_script("ja-JP", """
    const list = [{name:"a"}], taps = [];
    for (const [id, left] of [["index", false], ["index", true], ["boardChanges", false], ["boardChanges", true]]) {
      const box = $(id), detail = id === "boardChanges";
      Object.assign(box, {hidden:detail, isConnected:true});
      button.isConnected = true;
      await refreshChanges(list, detail);
      const shown = revision, count = reads.length;
      revision++;
      const action = detail ? button : $("checkAll");
      if (detail) box.onclick({target:action}); else action.onclick();
      const immediate = [checkRow(list[0]).mark?.plan, reads.length - count, toastLog.pop()];
      action.isConnected = false;
      if (left) Object.assign(box, {hidden:true, isConnected:detail});
      else await refreshChanges(list, detail);  // a newer position is drawn, never checked by itself
      await new Promise(resolve => setImmediate(resolve));
      taps.push([shown, immediate, checkRow(list[0]).mark?.plan]);
    }
    console.log(JSON.stringify({taps, reads}));
    """)
    assert result["taps"] == [[n, [n, 0, "確認しました"], n] for n in range(1, 5)]
    assert all(p.startswith("/api/changes?") for p in result["reads"])


def test_since_button_saves_only_the_screen_snapshot_and_never_progresses_on_refresh():
    data = since_script("ja-JP", """
    const list = [{name:"a"}, {name:"b"}, {name:"old", closed:{}}, {name:"broken",error:"unknown"}];
    const home = $("index"), detail = $("boardChanges"), mark = name => checkRow({name}).mark;
    await refreshChanges(list,false); await refreshChanges(list,false);
    const first = home.innerHTML, empty = memory.size;
    revision++;
    await click(home);
    const checked = [mark("a"),mark("b"),mark("old"),mark("broken")], changed = home.innerHTML;
    await refreshChanges(list,false); await refreshChanges(list,false);
    const repeat = home.innerHTML === changed && JSON.stringify(mark("a")) === JSON.stringify(checked[0]);
    await refreshChanges([{name:"a"}],true);
    await click(detail);
    await refreshChanges(list,false);
    console.log(JSON.stringify({empty, first, checked, changed, repeat, single:mark("a"), other:mark("b"),
      last:home.innerHTML, request:requests[requests.length-1], keys:[...memory.keys()]}));
    """)
    assert data["empty"] == 0 and data["first"].count("まだ確認していません") == 2 and "済み" not in data["first"]
    assert data["checked"][2:] == [None, None] and data["repeat"]
    assert all(x["at"] == 1800000000 and x["plan"] == 1 for x in data["checked"][:2])
    assert data["changed"].count("前回から 1 件") == data["changed"].count("済み 1") == 2 and "8 時間前" in data["changed"]
    assert data["single"]["plan"] == 2 and data["other"] == data["checked"][1]
    assert data["last"].count("前回から変化なし") == 1 and '#b/changes' in data["last"] and '#a/changes' not in data["last"]
    assert "reports" not in data["request"]["a"] and "レポート" not in data["last"]
    assert data["keys"] == ["orrery-board.checked.a", "orrery-board.checked.b"]


def test_since_panel_shows_failures_first_and_jumps_to_the_originals():
    data = since_script("en-US", """
    const at = "2026-12-27T12:00:00Z", fail = {agent:"AceAlpha",what:"<slow>",at,exit:1};
    const call = {id:"a",title:"day",at}, choice = {id:"D2",title:"yes",at}, report = {id:"2026-12-27",at};
    const sources = {failed:[fail],success:[{agent:"B",at}],owner:[call],decisions:[choice],reports:[report]};
    const data = {sources,state:"ready",issues:{},counts:{failed:1,unknown:0,success:1,owner:1,decisions:1,reports:1}};
    const html = checkPanel({b:{name:"a"},mark:{at:read},data,next:{}});
    globalThis.document = {getElementById:id => (paths.push(id),true),querySelectorAll:q => [{
      closest:() => ({}),scrollIntoView:() => paths.push(q)}]};
    globalThis.goToTask = id => paths.push(id);
    globalThis.openReport = id => paths.push(id);
    globalThis.showTab = x => paths.push(x);
    current = "a"; lastBoard = {board:{name:"a"}, decisions:[choice], runs_history:[fail]};
    for (const k of ["failed","owner","decisions","reports"]) showChangeSource(k,sources[k][0]);
    console.log(JSON.stringify({html,paths}));
    """)
    assert data["html"].index("Failed 1") < data["html"].index("Succeeded 1")
    assert "8 h ago" in data["html"] and "&lt;slow&gt;" in data["html"] and "Reports 1" in data["html"]
    assert data["paths"] == ["runs", "#runs details .run-row", "task-a", "a", "plan", "#plan .decision", "2026-12-27"]


def test_since_panel_opens_an_older_record_on_demand():
    result = since_script("en-US", """
    current = "demo";
    globalThis.document = {createElement:() => ({scrollIntoView(){}})};
    const row = {ref:"decisions.1.xy"}, target = {isConnected:true, querySelector:()=>null,
        append:el => paths.push(el.textContent)};
    await showEarlierRecord(target, row, "after-move");
    console.log(JSON.stringify(paths));
    """)
    assert result == [["demo", "decisions.1.xy", "after-move"], "the original decision"]


def test_since_panel_refuses_stale_tabs_and_failed_writes_and_distinguishes_unknown_counts():
    data = since_script("ja-JP", """
    const old = checkRow({name:"a"}); old.next = {at:read};
    store.set(checkKey("a"),"newer");
    const conflict = saveChecks([old]);
    localStorage.setItem = () => { throw Error("unavailable"); };
    const failed = saveChecks([{...checkRow({name:"b"}),next:{at:read}}]);
    const issue = boardCard({name:"unknown"},true,{data:{state:"ready",counts:{},issues:{runs:"missing"}}});
    const moved = checkPanel({b:{name:"a"},data:{state:"moved",counts:{}},next:{}});
    console.log(JSON.stringify({conflict,failed,kept:store.get(checkKey("a")),issue,moved}));
    """)
    assert data["kept"] == "newer" and "別の画面" in data["conflict"] and "保存できません" in data["failed"]
    assert "欠けています" in data["issue"] and "変化なし" not in data["issue"] and "計算 0" not in data["issue"]
    assert "移転" in data["moved"] and "変化なし" not in data["moved"]


def test_since_home_check_preserves_report_baseline_without_sending_it():
    data = since_script("ja-JP", """
    const list = [{name:"a"}, {name:"b"}];
    const home = $("index"), detail = $("boardChanges"), mark = name => checkRow({name}).mark;
    await refreshChanges(list, false);
    await click(home);  // first home check: a & b both record at=1800000000
    revision++;
    await refreshChanges([{name:"a"}], true);
    await click(detail);  // board check on a records reports=["2026-12-26"]
    revision++;
    await refreshChanges(list, false);
    await click(home);  // second home check must keep a's reports and b's earlier reports_at without sending them
    await refreshChanges(list, false);
    console.log(JSON.stringify({a:mark("a"), b:mark("b"), lastReq:requests[requests.length - 1]}));
    """)
    assert data["a"]["reports"] == ["2026-12-26"] and "reports_at" not in data["a"]
    assert data["b"]["reports_at"] == 1800000000 and data["b"]["at"] == 1800000002
    assert "reports" not in data["lastReq"]["a"] and "reports_at" not in data["lastReq"]["a"]
    assert "reports" not in data["lastReq"]["b"] and "reports_at" not in data["lastReq"]["b"]


def test_since_panel_jumps_to_unnamed_runs_without_pid_and_render_index_keeps_home_changes():
    data = since_script("en-US", """
    const at = "2026-12-27T12:00:00Z";
    const apiRun = {agent:"AceAlpha", run:null, what:"sim", began:"2026-12-27T11:55:00Z", pid:null, at, exit:1, ref:"runs.1.x"};
    const histRun = {agent:"AceAlpha", what:"sim", began:"2026-12-27T11:55:00Z", ended:at, exit:1};
    globalThis.document = {querySelectorAll:q => [{closest:() => ({open:false}), scrollIntoView:() => paths.push(q)}]};
    globalThis.showTab = x => paths.push(x);
    current = "gamma"; lastBoard = {board:{name:"gamma"}, decisions:[], runs_history:[histRun]};
    showChangeSource("failed", apiRun, {}, null);
    console.log(JSON.stringify({paths}));
    """)
    assert data["paths"] == ["runs", "#runs details .run-row"]

    # Keep a working button and the displayed position when the cards redraw before the next fetch.
    result = since_script("en-US", """
    const b = {name:"beta", created_at:null, home:{generation:null}}, home = $("index");
    await refreshChanges([b], false);
    const first = $("checkAll");
    b.goal = "updated";
    renderIndex([b]);
    const visible = !first.isConnected && !$("checkAll").disabled && home.innerHTML.includes("Not checked yet");
    revision++;
    await click(home);
    const mark = checkRow(b).mark;
    const delta = home.innerHTML;
    renderIndex([{...b, home:{generation:"moved"}}]);
    console.log(JSON.stringify({visible, mark, delta, disabled:$("checkAll").disabled, moved:home.innerHTML}));
    """)
    assert result["visible"] and result["mark"]["plan"] == 1
    assert "updated" in result["delta"] and "1 change since last check" in result["delta"]
    assert result["disabled"] and "#beta/changes" not in result["moved"]


def home_page_script(language, run):
    """Run the viewer's summary, cards and the board's own For you shelf with a small DOM stand-in."""
    if not shutil.which("node"):
        pytest.skip("node runs the page's own functions here")
    page = (ROOT / "viewer" / "index.html").read_text(encoding="utf-8")
    script = "const navigator = {language: %s};\n" % json.dumps(language)
    script += page[page.index("const T = {"):page.index("// Only the owner can clear")]
    script += re.search(r"const esc = .*", page)[0] + "\n"
    script += page[page.index("function subjectParts("):page.index("function markForYouSeen(")]
    for name in ("forOwner", "seenKey", "stamp", "ago", "hashParts", "markForYouSeen", "paintForYou", "followHomeLink", "renderBoardMenu"):
        script += re.search(r"function %s\(.*?\n\}" % name, page, re.S)[0] + "\n"
    script += page[page.index("// ── since the last explicit check"):page.index("// What was searched")]
    script += """
    const store = new Map(), drawn = {}, screen = {}, icon = () => "", face = () => "";
    const nodes = {index:screen, boardMenu:screen, search:{value:""}, forYouShelf:{}, forYouCount:{}, forYou:{}};
    const $ = id => nodes[id], isFresh = () => true, kindOf = () => "overview", when = () => "now";
    const setTimeout = () => 1, clearTimeout = () => {}, location = {hash: ""};
    let current = null, lastBoard = null, followed = "";
    const reports = [{at:"2026-12-01", title:"In-board report"}], posts = [];
    const calls = [], goToTask = id => calls.push("task " + id), goToMember = s => calls.push(s);
    const CSS = {escape: s => s}, goToPost = n => { calls.push(n); return true; }, toast = () => calls.push("unavailable");
    const board = (name, state = "ok") => ({name, home: {tasks:[], posts:[], dashboard:true, watch:{state, matters:[]}}});
    const now = Date.now() / 1000, post = (id, ts_unix) => ({id, ts_unix, subject:"[demo] [owner] question " + id});
    """ + run
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)


def test_archive_navigation_and_back_use_the_real_hash_listener_and_hide_the_board_check():
    if not shutil.which("node"):
        pytest.skip("node runs the page's own functions here")
    page = (ROOT / "viewer" / "index.html").read_text(encoding="utf-8")
    script = """
    const navigator = {language:"ja-JP"}, location = {hash:""}, events = {}, elements = {}, calls = [];
    Date.prototype.toTimeString = () => "19:00:00 GMT+0900";  // compare two home pages without a minute boundary
    const skip = () => {}, classList = {add:skip, remove:skip, toggle:skip};
    const window = {addEventListener:(k, f) => events[k] = f, scrollTo:skip};
    const document = {documentElement:{classList}, getElementById:id => elements[id] ??= {
      id, hidden:true, classList, isConnected:true, replaceChildren(){this.innerHTML = "";},
      querySelector:() => ({})}};
    const tabScroll = {}, forYouOpened = new Set(), face = skip, showReport = skip, renderUsage = skip,
      closeKarte = skip, closeUsage = skip, renderStrip = skip, renderMembers = skip, renderPlan = skip,
      renderRuns = skip, renderReports = skip, renderPosts = skip, paintForYou = skip, renderForYou = skip,
      renderKarte = skip, refreshQuotas = skip, followHomeLink = skip, setTimeout = skip;
    let followed, forYouAll, forYouSince;
    const saved = {name:"archive", goal:"archive is a valid name", archived:{at:"2026-12-27", by:"owner"}}, broken = [];
    const fetch = async path => {
      calls.push(path);
      if (path.includes("name=broken")) return {ok:false, json:async () => ({error:"damaged"}), headers:{get:skip}};
      const data = path.startsWith("/api/boards") ? {boards:[{...saved}, ...broken]} :
        path.includes("part=now") ? {board:{name:saved.name}, archived:saved.archived} :
        path.includes("part=record") ? {plan:{goal:saved.goal}} :
        path.startsWith("/api/changes") ? {archive:{state:"first",counts:{},position:{scope:"x"}}} : {posts:[]};
      return {ok:true, json:async () => data, headers:{get:k => k === "X-Board-Read-At" ? "123" : null}};
    };
    """
    script += page[page.index("const T = {"):page.index("// Only the owner can clear")]
    script += page[page.index("const $ = "):page.index('// "How long ago" changes')]
    for name in ("showBoardName", "seenKey", "stamp", "ago"):
        script += re.search(r"function %s\(.*?\n\}" % name, page, re.S)[0] + "\n"
    script += page[page.index("// ── loading ──"):page.index('$("t-project").textContent')]
    script += page[page.index('window.addEventListener("hashchange"'):page.index('document.addEventListener("visibilitychange"')]
    script += """
    (async () => {
      const settle = () => new Promise(resolve => setImmediate(resolve));
      const visit = async hash => { location.hash = hash; await events.hashchange(); await settle(); };
      await loadBoards(); await refresh();
      const home = $("index").innerHTML;
      await visit("#@archive");
      const list = $("index").innerHTML;
      await visit("#archive");
      const note = $("archiveNote").innerHTML;
      const detail = [current, drawnBoard, $("index").hidden, !$("archiveNote").hidden, $("boardChanges").hidden];
      await visit("#@archive");
      const back = !current && !$("index").hidden && $("index").innerHTML === list;
      await visit("");
      const top = !current && !$("index").hidden && $("index").innerHTML === home;
      const requests = calls.slice();
      location.hash = "#archive";
      $("archiveNote").hidden = true;
      await loadBoards();  // a bookmark should show the command even before posts arrive
      const direct = current === "archive" && !$("archiveNote").hidden;
      delete saved.archived;
      await refresh(); await settle();
      const restored = $("archiveNote").hidden && !$("boardChanges").hidden;
      saved.archived = {at:"2026-12-27", by:"owner"};
      await refresh(); await settle();
      const again = !$("archiveNote").hidden && $("boardChanges").hidden && !$("boardChanges").innerHTML;
      broken.push({name:"broken", error:"damaged"});
      await visit("#broken");  // not the board before it under this address
      const why = [current, $("loadText").textContent, $("archiveNote").hidden];
      console.log(JSON.stringify({home,list,note,detail,back,top,requests,direct,restored,again,why}));
    })().catch(e => {console.error(e); process.exitCode = 1;});
    """
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout)
    assert 'href="#@archive"' in result["home"] and 'href="#archive"' in result["list"]
    assert "アーカイブ済み" in result["note"] and "orrery-board unarchive archive --from owner" in result["note"]
    assert result["detail"] == ["archive", "archive", True, True, True] and result["back"] and result["top"]
    assert "/api/boards?archive=1" in result["requests"] and not any("/api/changes" in p for p in result["requests"])
    assert result["direct"] and result["restored"] and result["again"]
    assert result["why"] == ["broken", "Could not load broken: damaged", True]


@pytest.mark.parametrize("language", ["ja-JP", "en-US"])
def test_archive_page_keeps_hidden_boards_out_of_all_home_counts_links_and_the_menu(language):
    result = home_page_script(language, """
    let boards = [board("archive"), board("stored","attention"), board("complete"), board("gone")];
    const [visible, saved, closed, broken] = boards;
    for (const b of boards.slice(1)) b.archived = {at:"2026-12-27T12:00:00Z",by:"owner"};
    saved.goal = "goal <not markup>" + "longgoal".repeat(50);
    saved.owner_calls = 3;
    saved.home.tasks.push({id:"gone",title:"Urgent"});
    saved.home.watch.matters.push({agent:"AceAlpha",code:"quiet",since:now,words:"Review me"});
    saved.home.posts = [post(100,now)];
    closed.closed = {why:"Finished & done",at:"2026-12-21T01:00:00Z"};
    broken.error = "<missing> " + "unbroken".repeat(50);
    renderIndex(boards);
    const home = screen.innerHTML;
    renderBoardMenu();
    const menu = screen.innerHTML;
    renderArchive(boards);
    const archive = screen.innerHTML;
    renderIndex(boards.slice(1));
    const none = screen.innerHTML;
    renderArchive([]);
    const empty = screen.innerHTML;
    boards = [visible];  // nothing put away: the page is as it was before there was an archive
    renderIndex(boards);
    const plain = [screen.innerHTML];
    renderBoardMenu();
    plain.push(screen.innerHTML);
    console.log(JSON.stringify({home, menu, archive, none, empty, plain}));
    """)
    home, menu, archive = (result[k] for k in ("home", "menu", "archive"))
    ja = language.startswith("ja")
    label = "アーカイブ 3 枚" if ja else "Archive · 3 boards"
    assert home.count(label) == menu.count(label) == archive.count(label) == 1
    assert home.index('href="#archive"') < home.index('href="#@archive"')
    assert menu.index('data-board="archive"') < menu.index('data-home="archive"')
    assert home.count('class="bcard') == 1 and "1 open · 0 closed" in home
    assert ("正常 1" if ja else "OK 1") in home and "ix-watch" in home
    assert all(s not in home for s in ("あなたへ", "For you", "1 枚を確認", "1 checked at", "ix-inbox"))
    for s in ("stored", "complete", "gone", "Urgent", "Review me", "question 100", "ix-issues", "bc-call", "unbroken"):
        assert s not in home and s not in menu
    assert all(s in archive for s in ('href="#stored"', 'href="#complete"', 'href="#"', "goal &lt;not markup&gt;",
                                      "2026-12-21", "Finished &amp; done", "2026-12-27", "&lt;missing&gt;",
                                      "orrery-board unarchive gone --from owner"))
    assert all(s not in archive for s in ('href="#gone"', 'href="#archive"', "homeChanges", "checkAll", "bc-change", "bc-watch", "ix-for", "ix-watch"))
    assert home.count('id="checkAll"') == 1 and home.count('class="bc-change') == 1
    assert label in result["none"] and all(s not in result["none"] for s in ("homeChanges", "checkAll", "bcard"))
    assert ("アーカイブした掲示板はありません" if ja else "No archived boards") in result["empty"]
    assert all('data-home="archive"' not in p and "#@archive" not in p for p in result["plain"])


def test_home_page_omits_owner_items_and_keeps_the_board_shelf_badge_and_seen_key():
    result = home_page_script("ja-JP", """
    const a = board("alpha"), b = board("beta"), shut = board("old");
    shut.closed = {at: "2026-12-01"};
    shut.home.tasks.push({id:"gone", title:"closed item", since:1});
    a.home.tasks.push({id:"call", title:"choose <one>", since:now - 7200});
    a.owner_calls = 1;
    b.finished = true;
    b.home.watch.matters.push({agent:"AceAlpha", code:"blocked", since:now - 9000, words:"AceAlpha 作業が止まっている"});
    a.home.posts = [post(80, now), post(81, now - 100)];
    b.home.posts = [post(1, now - 20)];
    b.home.generation = "new";
    store.set("seen.alpha", "80"); store.set("seen.beta", "500");
    renderIndex([a,b,shut]);
    const html = screen.innerHTML, before = [...store];
    current = "beta"; lastBoard = {board:{name:current, rebound:{id:"new", to:"elsewhere"}}};
    posts.push(post(1, now - 20), post(2, now));
    renderForYou(); paintForYou();
    const shelf = $("forYouShelf").innerHTML, badge = $("forYouCount").textContent;
    location.hash = "#beta/post/1/previous";
    followHomeLink({generation:"new"});
    const old = [...store];
    location.hash = "#beta/post/1/new";
    followHomeLink({generation:"new"});
    followHomeLink({generation:"new"});
    const left = [$("forYouCount").textContent, $("forYouShelf").innerHTML];
    location.hash = "#beta/member/AceAlpha";
    followHomeLink({});
    location.hash = "#alpha/task/call"; current = "alpha";
    followHomeLink({});
    console.log(JSON.stringify({html, before, old, after:[...store], calls, shelf, badge, left}));
    """)
    html = result["html"]
    assert all(t not in html for t in ("あなたへ", "ix-inbox", "ix-link", "AceAlpha", "choose", "closed item",
                                       "In-board report", "question ", "/task/", "/post/", "/member/"))
    assert "bc-call" in html and "bc-done" in html and html.count('class="bcard') == 3
    shelf = result["shelf"]
    assert "For you" in shelf and shelf.index("In-board report") < shelf.index("question 2") < shelf.index("question 1")
    assert result["badge"] == 3 and result["left"][0] == 2
    assert 'class="fy-row new" data-post="2"' in result["left"][1] and 'class="fy-row" data-post="1"' in result["left"][1]
    assert result["old"] == result["before"] == [["seen.alpha", "80"], ["seen.beta", "500"]]
    assert result["after"] == result["before"] + [["seen.beta.new", "1"]]
    assert result["calls"] == ["unavailable", 1, '.agent[data-agent="AceAlpha"]', "task call"]


@pytest.mark.parametrize("language", ["ja-JP", "en-US"])
def test_home_page_says_what_it_could_not_check_and_drops_a_stale_all_clear(language):
    output = home_page_script(language, """
    const a = board("a"), b = board("b", "none"), c = board("c", "stopped"), d = board("d", "limit");
    const e = board("e", "rest"), f = board("f", "invalid");
    renderIndex([]);
    const first = screen.innerHTML;
    renderIndex([a,b]);
    const empty = screen.innerHTML;
    c.home.watch.last = now - 86400;
    d.home.watch.reset = null;
    b.home.posts = null;
    a.home.dashboard = false; a.home.watch.state = "unknown";
    renderIndex([a,b,c,d,e,f,{name:"g",error:"missing"}]);
    const partial = screen.innerHTML;
    d.home.watch.reset = now + 86400;
    d.home.watch.matters.push({agent:"AceAlpha",code:"quiet",since:now,words:"AceAlpha 作業中のまま動きがない"});
    renderIndex([d]);
    const reset = screen.innerHTML;
    renderIndex([board("a")], false);
    console.log(JSON.stringify({first, empty, partial, reset, offline:screen.innerHTML}));
    """)
    ja = language.startswith("ja")
    clear, ok = ("あなたへの用件はありません", "正常 1") if ja else ("Nothing for you", "OK 1")
    for html in output.values():
        assert all(t not in html for t in (clear, "あなたへ", "For you", "枚を確認", "checked at", "ix-inbox"))
    assert "ix-watch" not in output["first"] and "ix-issues" not in output["first"]
    assert ok in output["empty"] and "ix-issues" not in output["empty"]
    assert "ix-issues" in output["partial"] and ok not in output["partial"]
    terms = (["見回りなし", "投稿未取得（b）", "ダッシュボード未確認（a）", "最後 ", "休眠", "記録を読めません", "戻る時刻は不明", "掲示板を読めません（g）"]
             if ja else ["No watcher", "Posts not yet fetched (b)", "Dashboard unavailable (a)", "last look ", "At rest",
                         "record unreadable", "reset time unknown", "Board unreadable (g)"])
    assert all(term in output["partial"] for term in terms)
    assert ("に戻る見込み" if ja else "resets at") in output["reset"]
    assert all(t not in output["reset"] for t in ("作業中のまま動きがない", "no activity while working", "AceAlpha"))
    assert "bc-watch" in output["reset"] and ("利用枠の戻り待ち" if ja else "Waiting for quota") in output["reset"]
    assert clear not in output["offline"] and ok not in output["offline"] and ("最新の状態は不明" if ja else "Current status unknown") in output["offline"]


@pytest.mark.parametrize("language", ["ja-JP", "en-US"])
def test_home_page_does_not_give_all_clear_for_stopped_or_attention_watchers_and_marks_shadow(language):
    output = home_page_script(language, """
    const stopped = board("beta", "stopped");
    stopped.home.watch.last = now - 7200;
    renderIndex([stopped]);
    const onlyStopped = screen.innerHTML;
    renderIndex([board("vvc", "attention")]);
    const onlyAttn = screen.innerHTML;
    renderIndex([board("alpha", "ok"), stopped]);
    const mixed = screen.innerHTML;
    renderIndex([board("rehearsal", "shadow")]);
    const shadow = screen.innerHTML;
    console.log(JSON.stringify({onlyStopped, onlyAttn, mixed, shadow}));
    """)
    ja = language.startswith("ja")
    clear, ok = ("あなたへの用件はありません", "正常 1") if ja else ("Nothing for you", "OK 1")
    assert clear not in output["onlyStopped"] and "ix-issues" in output["onlyStopped"]
    assert ("停止中 1" if ja else "Stopped 1") in output["onlyStopped"] and "bc-watch warn" in output["onlyStopped"]
    assert clear not in output["onlyAttn"] and "ix-issues" in output["onlyAttn"] and "vvc" in output["onlyAttn"]
    assert ("見回りの確認が必要 1" if ja else "Check watcher 1") in output["onlyAttn"]
    assert clear not in output["mixed"] and ok in output["mixed"] and "ix-issues" in output["mixed"]
    assert all("枚を確認" not in s and "checked at" not in s and "ix-inbox" not in s for s in output.values())
    assert ok not in output["shadow"] and ("見回り試し中" if ja else "Shadow watcher") in output["shadow"]


def test_home_page_go_to_member_opens_retired_fold():
    if not shutil.which("node"):
        pytest.skip("node runs the page's own functions here")
    page = (ROOT / "viewer" / "index.html").read_text(encoding="utf-8")
    fn = re.search(r"function goToMember\(.*?\n\}", page, re.S)[0]
    script = fn + """
    const fold = { open: false, parentElement: { closest: () => null } };
    let openAtScroll = false, flashed = false, tabbed = null;
    const tile = { closest: s => s === "details" ? fold : null, scrollIntoView: () => { openAtScroll = fold.open; } };
    const document = { querySelector: () => tile };
    function showTab(t) { tabbed = t; }
    function flash() { flashed = true; }
    goToMember('.agent[data-agent="RetiredBot"]');
    console.log(JSON.stringify({tabbed, open: fold.open, openAtScroll, flashed}));
    """
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert out == {"tabbed": "members", "open": True, "openAtScroll": True, "flashed": True}


def test_seen_key_changes_on_the_first_explicit_rebind():
    if not shutil.which("node"):
        pytest.skip("node runs the page's own lines here")
    page = (ROOT / "viewer" / "index.html").read_text(encoding="utf-8")
    key = re.search(r"function seenKey\(\) \{.*?\n\}", page, re.S)[0]
    update = re.search(r"  const board = Object.assign\(\{\}, record, now,.*?(?=  if \(found !== postsFound)", page, re.S)[0]
    script = key + """
    const current = "demo", store = new Map([["seen.demo", 500]]);
    let lastBoard = {board: {name: current}}, forYouSince = 500, forYouAll = true;
    let closed = 0, readingFrame = {remove() { closed++; }};
    const forYouOpened = new Set([1]), expanded = new Set([1]), drawn = {};
    function refresh(now, record = {}) {
    """ + update + """
      return [seenKey(), forYouSince ?? store.get(seenKey()) ?? 0, forYouOpened.has(1), closed, readingFrame === null];
    }
    console.log(JSON.stringify([refresh({board: {name: current, mail_instance_id: "old"}}),
      refresh({board: {name: current, rebound: {from: null, to: "new"}}}),
      refresh({board: {name: current, rebound: {from: "new", to: "later"}}}),
      refresh({board: {name: current, rebound: {id: "another-move", from: "new", to: "later"}}})]));
    """
    shown = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert shown == [["seen.demo", 500, True, 0, False], ["seen.demo.new", 0, False, 1, True],
                     ["seen.demo.later", 0, False, 1, True], ["seen.demo.another-move", 0, False, 1, True]]


def test_the_page_quotes_a_runs_name_as_the_board_does():
    """O20: the member's page still showed set --run fit 2 --running '', two words to a shell."""
    if not shutil.which("node"):
        pytest.skip("node runs the page's own lines here")
    page, cli = (ROOT / "viewer" / "index.html").read_text(encoding="utf-8"), cli_module()
    lines = re.search(r"\n    const run = .*?\n    const fix = [^\n]*\n", page)[0]
    names = ["fit", "fit 2", "a'b", "x/$&1", "-fit", "-fit 2's", ""]
    script = "const T = {fx_run_ended: \"clear the run (set --running '').\"}; console.log(JSON.stringify(%s.map((name) => { const f = {code: 'run_ended', run: name}; %s return fix; })));" % (json.dumps(names), lines)
    shown = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert shown == ["clear the run (set%s --running '')." % cli.run_option(name) for name in names]


def test_an_earlier_reading_of_a_limit_is_told_apart_from_what_is_left_now(monkeypatch):
    """O18 of the overall review (12-24): what was read before stands with its time, after what is known, and is not the
    least left; the page goes by the same rule (test_the_page_shows_an_earlier_reading_apart)."""
    cli = cli_module()
    members = {"members": {"AceAlpha": {"desired": "active"}, "BoldBeta": {"desired": "active"}, "CoolChief": {"desired": "active"}}}
    live = {"AceAlpha": {"program": "codex"}, "BoldBeta": {"program": "claude-code"}, "CoolChief": {"harness_kind": "dsh", "provider": "deepseek"}}
    seen = 1797934700
    data = {"providers": [
        {"provider": "codex", "status": "ok", "observed_at": seen, "buckets": [
            {"id": "weekly", "label": "Weekly", "remaining_percent": 6, "value_status": "previous"}, {"id": "5h", "label": "5h", "remaining_percent": 74, "value_status": "current"}]},
        {"provider": "claude", "status": "ok", "buckets": [{"id": "w", "label": "Weekly", "remaining_percent": 40, "value_status": "current"}]},
        {"provider": "dsh", "status": "stale", "observed_at": seen, "measurement_kind": "balance", "balance": {"currency": "USD", "total_balance": 0, "is_available": False}}]}
    quotas = cli.board_quotas(members, live, data)
    at = cli.shown_time(seen)[5:16]
    assert cli.quota_lines(quotas) == ["Claude (BoldBeta): Weekly 40% left", "Codex (AceAlpha): 5h 74%% left; not known now (Weekly 6%% left, read %s)" % at,
                                       "DeepSeek (CoolChief): not known now (USD 0 left (used up: the provider refuses new requests), read %s)" % at]
    assert cli.quota_items(quotas, []) == []


def test_limits_the_dashboard_no_longer_gives_are_marked_old_with_their_time(env, tmp_path):
    """O18: the dashboard stopped, and for as long as it was down the page showed 90 % left as if read now."""
    work, fake = team(env, tmp_path)
    fake.quotas = {"providers": [{"provider": "claude", "buckets": [{"id": "5h", "remaining_percent": 90}]}]}
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0"], env=dict(env, ORRERY_BOARD_QUOTA_SECONDS="0"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stdout.readline().split()[-1].rstrip("/")

        def asked():
            with urllib.request.urlopen(url + "/api/quotas", timeout=10) as response:
                return json.loads(response.read())
        read = time.time()
        assert asked() == fake.quotas
        good, fake.quotas = fake.quotas, {"ok": False, "error": "busy"}  # an error answered with 200 is no reading either
        old = asked()
        assert old["providers"] == good["providers"] and old["stale"] is True and old["stale_seconds"] >= 0 and abs(old["read_at"] - read) <= 5
        fake.quotas = good
        assert asked() == good  # it answers again
        fake.on_get = lambda path: (_ for _ in ()).throw(OSError("gone")) if path == "/api/quotas" else None
        assert asked()["stale"] is True
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_the_page_shows_an_earlier_reading_apart():
    """O18: the page coloured its warning by any number there was. What is known now leads and gives the colour; an earlier
    reading is shown with its time, and is no warning."""
    if not shutil.which("node"):
        pytest.skip("node runs the page's own function here")
    page = (ROOT / "viewer" / "index.html").read_text(encoding="utf-8")
    functions = "\n".join(re.search(pattern, page, re.S)[0] for pattern in (
        r"\nconst QUOTA_LABEL = .*?;\n", r"\nfunction quotaOf\(.*?\n}\n", r"\nfunction leftOf\(.*?\n}\n", r"\nconst THIRD_PARTY = .*?;\n", r"\nfunction bucketWanted\(.*?\n}\n",
        r"\nfunction boardQuotas\(.*?\n}\n", r"\nconst readAt = .*?;\n", r"\nfunction balanceText\(.*?\n}\n", r"\nfunction usageHtml\(.*?\n}\n", r"\nfunction renderUsage\(.*?\n}\n"))
    script = """const T = new Proxy({u_old: "old {t}", u_resets: "resets {t}", u_member: "1", u_balance: "{v} left", u_balance_out: "{v} out"}, {get: (t, k) => t[k] || String(k)});
const esc = String, CLOSE_GLYPH = "", stamp = (ms) => "@" + ms / 1000, resetIn = () => "-", drawn = {}, parts = {};
const $ = (id) => parts[id] = parts[id] || {classList: {on: {}, toggle(name, on) { this.on[name] = on; }}, hidden: false};
let current = "demo", drawnBoard = "demo", quotaData, lastBoard = {members: [{agent: "A", live: {program: "codex"}}, {agent: "B", live: {program: "claude-code"}}, {agent: "C", live: {harness_kind: "dsh", provider: "deepseek"}}]};
%s
const show = (data) => { quotaData = data; const list = boardQuotas(); renderUsage(); const html = usageHtml(list);
  return {order: list.map((q) => q.label), pct: $("usagePct").textContent, hot: $("usageChip").classList.on.hot, crit: $("usageChip").classList.on.crit, warm: (html.match(/meter (hot|warm)/g) || []).length,
          old: (html.match(/old @\\d+/g) || []), rows: (html.match(/class="u-pct">\\d+%%/g) || []).length, note: html.includes("u_stale")}; };
const bucket = (id, left, status) => ({id, remaining_percent: left, value_status: status || "current"});
const codex = (status) => ({provider: "codex", observed_at: 7, buckets: [bucket("weekly", 6, status), bucket("5h", 74)]}), claude = {provider: "claude", buckets: [bucket("w", 40)]};
const money = (status) => ({provider: "dsh", status, observed_at: 9, measurement_kind: "balance", balance: {currency: "USD", total_balance: 0, is_available: false}});
console.log(JSON.stringify([show({providers: [codex(), claude]}), show({providers: [codex("previous"), claude, money("stale")]}), show({providers: [codex(), claude], stale: true, read_at: 5}),
                            show({providers: [{...codex(), status: "unavailable"}]}), show({providers: [money("ok")]})]));""" % functions
    now, earlier, stale, alone, spent = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert (now["order"], now["pct"], now["crit"], now["old"], now["note"]) == (["Codex", "Claude"], "6%", True, [], False)
    assert (earlier["order"], earlier["pct"], earlier["hot"], earlier["crit"], earlier["old"]) == (["Claude", "Codex", "DeepSeek"], "40%", False, False, ["old @7", "old @9"])
    assert (stale["pct"], stale["hot"], stale["crit"], stale["warm"], stale["old"], stale["note"], stale["rows"]) == ("–", False, False, 0, ["old @7", "old @7", "old @5"], True, 3)
    assert (alone["pct"], alone["crit"], alone["old"]) == ("–", False, ["old @7", "old @7"]) and (spent["pct"], spent["crit"], spent["old"]) == ("0%", True, [])


# ── 2026-12-22: a fresh reading (Opus 5.6) ──

def test_every_current_claude_model_has_its_price(tmp_path):
    cli = cli_module()
    million = dict.fromkeys(cli.TOKENS, 1_000_000)
    for model, dollars in (("claude-opus-5-6", 4 + 5 + 8 + 0.2 + 20), ("claude-sonnet-5-6", 2 + 2.5 + 4 + 0.1 + 10),
                           ("claude-sonnet-5-5", 2 + 2.5 + 4 + 0.1 + 10), ("claude-fable-5-2", 8 + 10 + 16 + 0.2 + 40),
                           ("claude-opus-5-6-20261215", 4 + 5 + 8 + 0.2 + 20)):
        assert cli.cost(cli.PRICES, model, million) == pytest.approx(dollars)
    assert cli.cost(cli.PRICES, "claude-next", million) is None


def finished_plan(env, tmp_path, count):
    """Board demo with ``count`` finished tasks in two threads, three open ones, and seven members who left."""
    work, fake = team(env, tmp_path)
    tasks = [{"id": "d%d" % n, "title": "finished %d" % n, "owner": "AceAlpha" if n % 2 else "BoldBeta", "status": "done",
              "thread": "old" if n < count - 2 else "ui"} for n in range(count)]
    tasks += [{"id": "o1", "title": "open one", "owner": "AceAlpha", "status": "working", "thread": "ui"},
              {"id": "o2", "title": "open two", "after": ["d1"]}, {"id": "o3", "title": "open three", "after": ["o1"]}]
    spec = tmp_path / "plan.json"
    spec.write_text(json.dumps({"threads": [{"id": "old", "title": "Foundations"}, {"id": "ui", "title": "Slides", "goal": "a deck"}],
                                "tasks": tasks}))
    board(env, "plan", "demo", "apply", str(spec), "--why", "start", "--from", "CoolChief")
    for n in range(7):
        board(env, "add", "demo", "Gone%s" % "ABCDEFG"[n], "--role", "helper", "--task", "a line of its own", "--no-annotate")
        board(env, "set", "demo", "Gone%s" % "ABCDEFG"[n], "--desired", "left")
    return work, fake


def test_finished_work_folds_away_once_there_is_a_lot_of_it(env, tmp_path):
    finished_plan(env, tmp_path, 40)
    text = board(env, "status", "demo").stdout
    assert "plan v2: 40/43 tasks done" in text and "[done]" not in text and "- finished: old [38/38]" in text
    assert "ui Slides [2/3]: a deck" in text and "o1 open one" in text and "(40 finished tasks not shown: orrery-board plan demo --all)" in text
    assert "o3 open three {waits for o1 [working]}" in text and "o2 open two\n" in text  # d1 is done, folded or not
    assert "- left (7): GoneA, GoneB, GoneC, GoneD, GoneE, GoneF, GoneG" in text and "a line of its own" not in text
    assert len(text) < 2000 and text.index("- CoolChief") > text.index("o1 open one")
    whole = board(env, "status", "demo", "--all").stdout
    assert whole.count("[done]") == 40 and "a line of its own" in whole and "not shown" not in whole and "- left (" not in whole
    # The plan itself still names each finished task: one looked up with grep is not taken for missing.
    shown = board(env, "plan", "demo").stdout
    assert "[done]" not in shown and "(40 finished tasks by their ids alone: orrery-board plan demo --all)" in shown
    assert "- old Foundations [38/38] finished: d0, d1, d2, " in shown and "  - finished: d38, d39\n" in shown
    named = set(re.findall(r"\bd\d+\b", shown))
    assert named == {"d%d" % n for n in range(40)}
    # A change shows what is open and the task it changed, finished or not.
    changed = board(env, "plan", "demo", "task", "o1", "--status", "done", "--from", "AceAlpha").stdout
    assert "- [done] o1 open one (AceAlpha)" in changed and changed.count("[done]") == 1 and "(40 finished tasks not shown" in changed
    board(env, "plan", "demo", "task", "d3", "--status", "dropped", "--why", "no use", "--from", "CoolChief")
    board(env, "plan", "demo", "task", "loose", "--title", "outside", "--status", "done", "--from", "CoolChief")
    shown = board(env, "plan", "demo").stdout
    assert "d3 (dropped), d4" in shown and "- (no thread)\n  - [todo] o2 open two\n" in shown and "  - finished: loose\n" in shown
    board(env, "plan", "demo", "task", "o1", "--status", "working", "--from", "AceAlpha")
    assert board(env, "plan", "demo", "--all").stdout.count("[done]") == 40  # d3 dropped, the loose one done
    assert board(env, "plan", "demo", "show", "--version", "2", "--all").stdout.count("[done]") == 40
    assert "[done]" not in board(env, "plan", "demo", "show", "--version", "2").stdout
    assert len(json.loads(board(env, "plan", "demo", "--json").stdout)["tasks"]) == 44  # as data it is always whole
    assert len(json.loads(board(env, "status", "demo", "--json").stdout)["plan"]["tasks"]) == 44


def test_a_small_plan_and_a_few_who_left_show_as_before(env, tmp_path):
    finished_plan(env, tmp_path, 20)
    board(env, "add", "demo", "GoneA", "--role", "helper", "--no-annotate")
    board(env, "add", "demo", "GoneB", "--role", "helper", "--no-annotate")
    text = board(env, "status", "demo").stdout
    assert text.count("[done]") == 20 and "not shown" not in text and text.count("a line of its own") == 7 and "- left (" not in text


def test_a_brief_names_the_open_tasks_and_what_its_member_finished_last(env, tmp_path):
    work, _fake = finished_plan(env, tmp_path, 60)
    plan_file = work / ".orrery-board" / "demo" / "plan.json"
    plan = json.loads(plan_file.read_text())
    for task in plan["tasks"]:  # finished one after another
        if task["id"].startswith("d"):
            task["updated_at"] = "2026-12-01T00:%02d:00+09:00" % int(task["id"][1:])
    plan_file.write_text(json.dumps(plan))
    text = board(env, "brief", "demo", "AceAlpha").stdout
    named = re.findall(r"- \[done\] (d\d+) ", text)
    assert named == ["d%d" % n for n in range(41, 60, 2)]  # its ten last ones, not BoldBeta's
    assert "o1 open one (AceAlpha) <-" in text and "o2 open two" in text
    assert "済んだ作業 50 件は省きました" in text and "orrery-board plan demo --all" in text


def test_a_context_of_unknown_length_shows_its_share_alone(env, tmp_path):
    team(env, tmp_path, live("CoolChief", ctx_used=55, ctx_window="", ctx_window_tokens=None),
         live("AceAlpha", ctx_used=7, ctx_window=1000000), live("BoldBeta"))
    text = board(env, "status", "demo").stdout
    assert "context: 55%\n" in text and "context: 7% of 1000000\n" in text and "None" not in text


def test_a_watcher_at_rest_asks_nothing_and_a_failed_look_says_why(env, tmp_path, monkeypatch):
    work, _fake = watched_team(env, tmp_path)
    prompt = dict([watcher_event("AceAlpha:on_prompt", "on_prompt", "owner", route="owner")])
    watcher_state(env, "active", events=prompt)
    monkeypatch.setenv("HOME", env["HOME"])
    cli = cli_module()
    assert cli.watcher_patrol_summary("demo")["attention"] is True
    watcher_state(env, "active", events=prompt, resting="board-closed-or-rounds-stopped")
    resting = cli.watcher_patrol_summary("demo")
    assert resting["resting"] is True and resting["attention"] is False and resting["owner"] == 1
    assert "BoardWatcher active, at rest" in board(env, "status", "demo").stdout
    guard = board(env, "watcher", "guard", "demo")
    assert json.loads(guard.stdout)["resting"] is True
    # A send of unknown outcome still needs a person, whatever the board does now.
    filed, event = watcher_event("AceAlpha:run_ended", "run_ended", "detected", stamp=[None, None, None])
    batch = {"ref": "bw-0123456789abcdef", "target": "CoolChief", "at": time.time(), "keys": [filed], "counts": {"run_ended": 1}}
    watcher_state(env, "active", events={filed: event}, pending={batch["ref"]: batch}, resting="closed")
    assert cli.watcher_patrol_summary("demo")["attention"] is True
    watcher_state(env, "active", failures=2, error="mail-http-503")
    failed = board(env, "watcher", "guard", "demo", check=False)
    assert failed.returncode == 4 and json.loads(failed.stdout)["error"] == "mail-http-503"
    watcher_state(env, "active", error="old news")
    assert cli.watcher_patrol_summary("demo")["error"] is None  # of a look that has succeeded since
    for broken in ({"resting": 1}, {"error": ["x"]}):
        watcher_state(env, "active", **broken)
        assert cli.watcher_patrol_summary("demo").get("invalid") is True


def test_whoever_ends_or_hands_over_a_board_hears_of_its_watcher(env, tmp_path):
    work, _fake = watched_team(env, tmp_path)
    chief = ("--from", "CoolChief")
    quiet = board(env, "rounds", "demo", "--stop", "--force", *chief)
    assert "BoardWatcher" not in quiet.stdout + quiet.stderr
    board(env, "rounds", "demo", "--start", *chief)
    watcher_state(env, "shadow")
    stopped = board(env, "rounds", "demo", "--stop", "--force", *chief)
    assert "a BoardWatcher (shadow) is still on for board demo" in stopped.stderr and "watcher mode demo off" in stopped.stderr
    board(env, "rounds", "demo", "--start", *chief)
    closed = board(env, "close", "demo", "--why", "done", *chief)
    assert "rests while the board is closed" in closed.stderr and json.loads(closed.stdout)["topic"] == "board-demo"
    board(env, "reopen", "demo", *chief)
    assert "BoardWatcher" not in board(env, "handover", "demo", "BoldBeta", "AceAlpha", *chief, "--no-annotate").stderr
    handed = board(env, "handover", "demo", "CoolChief", "AceAlpha", *chief, "--no-annotate")
    assert "enrolled with CoolChief as the coordinator" in handed.stderr and "enroll it again for AceAlpha" in handed.stderr


def test_a_watched_board_without_rounds_of_its_own_waits_for_start_once_opened_again(env, tmp_path):
    work, _fake = watched_team(env, tmp_path)
    chief, rounds_file = ("--from", "CoolChief"), work / ".orrery-board" / "demo" / "rounds.json"
    board(env, "close", "demo", "--why", "done", *chief)
    board(env, "reopen", "demo", *chief)
    assert not rounds_file.exists()  # a board with neither rounds nor a watcher gets none
    watcher_state(env, "active")
    board(env, "close", "demo", "--why", "done", *chief)
    board(env, "reopen", "demo", *chief)
    assert json.loads(rounds_file.read_text())["stopped"] is True
    assert "BoardWatcher goes round itself" in board(env, "rounds", "demo", "--start", *chief).stdout
    assert json.loads(rounds_file.read_text())["stopped"] is False


def test_a_watched_board_that_was_closed_goes_on_after_it_is_opened_again(env, tmp_path):
    work, _fake = watched_team(env, tmp_path)
    chief, rounds_file = ("--from", "CoolChief"), work / ".orrery-board" / "demo" / "rounds.json"
    board(env, "rounds", "demo", "--every", "45m", *chief)
    watcher_state(env, "active")
    for option in (("--start",), ("--every", "30m"), ("--start", "--every", "30m")):  # not stopped: the watcher's own
        assert board(env, "rounds", "demo", *option, *chief, check=False).returncode != 0
    board(env, "close", "demo", "--why", "done", *chief)
    board(env, "reopen", "demo", *chief)
    assert json.loads(rounds_file.read_text())["stopped"] is True
    assert board(env, "rounds", "demo", "--start", "--every", "30m", *chief, check=False).returncode != 0
    result = board(env, "rounds", "demo", "--start", *chief)
    assert "BoardWatcher goes round itself, so make no rounds schedule" in result.stdout and "CronCreate" not in result.stdout
    saved = json.loads(rounds_file.read_text())
    assert saved["stopped"] is False and saved["every"] == 45
    assert board(env, "rounds", "demo", "--start", *chief, check=False).returncode != 0  # once is enough
    board(env, "close", "demo", "--why", "done", *chief)
    board(env, "reopen", "demo", *chief)
    path = watcher_state(env, "active")
    path.write_text("{not json")  # how it watches is not known: nothing is changed
    assert "state cannot be read" in board(env, "rounds", "demo", "--start", *chief, check=False).stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="serve --autostart writes a macOS LaunchAgent")
def test_the_viewers_copy_stays_while_a_watcher_runs_from_it(env, tmp_path):
    import plistlib
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "launchctl").write_text("#!/bin/sh\nexit 0\n")
    (tools / "launchctl").chmod(0o755)
    env["PATH"] = "%s:%s" % (tools, env["PATH"])
    import socket
    with socket.socket() as spare:
        spare.bind(("127.0.0.1", 0))
        port = spare.getsockname()[1]
    agents = Path(env["HOME"]) / "Library" / "LaunchAgents"
    copy = Path(env["HOME"]) / "Library" / "Application Support" / "orrery-board" / "autostart"
    job = agents / "local.orrery-board.watcher.demo.guard.plist"

    def argv(program):
        return plistlib.dumps({"Label": job.stem, "ProgramArguments": ["/usr/bin/python3", str(program), "watcher", "guard", "demo"]})
    for content, stays in ((argv(copy / "bin" / "orrery-board"), True), (b"not a plist", True),
                           (argv("/opt/board/bin/orrery-board"), False)):
        board(env, "serve", "--port", str(port), "--autostart")
        job.write_bytes(content)
        result = board(env, "serve", "--no-autostart")
        assert "autostart removed" in result.stdout and not (agents / "local.orrery-board.viewer.plist").exists()
        assert (copy / "bin" / "boardwatcher.py").exists() is stays
        assert ("BoardWatcher runs from it (local.orrery-board.watcher.demo.guard)" in result.stderr) is stays
    board(env, "serve", "--port", str(port), "--autostart")
    job.write_bytes(argv(copy / "bin" / "orrery-board"))
    board(env, "serve", "--no-autostart")
    job.unlink()  # the watcher's jobs are gone: run again, it removes the copy
    assert "was not set" in board(env, "serve", "--no-autostart").stdout and not copy.exists()


def test_the_viewer_sends_what_moves_apart_from_what_hardly_does(env, tmp_path):
    work, fake = finished_plan(env, tmp_path, 40)
    brief = tmp_path / "brief.md"
    brief.write_text("the first task, at length\n" * 200)
    board(env, "set", "demo", "AceAlpha", "--brief-file", str(brief))
    server, fetch = viewer(env)
    try:
        whole, now, record = (fetch("/api/board?name=demo" + part)[1] for part in ("", "&part=now", "&part=record"))
        assert set(record) == {"plan", "plan_history", "decisions", "runs_history", "reports", "drafts"} and record["reports"] == record["drafts"] == []
        assert set(now) == {"board", "goal", "members", "overlaps", "rounds", "runs_now", "standstill", "finished"}
        assert set(whole) == set(now) | set(record)  # a page from before the two were apart still gets it all
        assert whole["plan"] == record["plan"] and len(record["plan"]["tasks"]) == 43
        has = {member["agent"]: member["brief"] for member in now["members"]}
        assert has["AceAlpha"] is True and has["BoldBeta"] is False
        assert next(m for m in whole["members"] if m["agent"] == "AceAlpha")["brief"].startswith("the first task")
        assert len(json.dumps(now)) < len(json.dumps(whole)) / 3
        assert fetch("/api/brief?name=demo&agent=AceAlpha")[1] == {"agent": "AceAlpha", "brief": brief.read_text()}
        assert fetch("/api/brief?name=demo&agent=BoldBeta")[1]["brief"] is None
        for bad in ("agent=Stranger", "agent=../plan", "agent=", ""):
            assert fetch("/api/brief?name=demo&" + bad)[0] == 404
        assert fetch("/api/board?name=demo&part=other")[0] == 404 and fetch("/api/board?name=nosuch&part=record")[0] == 404
        fake.rows["AceAlpha"]["last_active_rel"] = "now"  # a busy member moves one half alone
        assert fetch("/api/board?name=demo&part=record")[1] == record
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_a_waiting_post_does_not_send_every_post_anew_each_minute(env, tmp_path):
    _work, fake = team(env, tmp_path)
    fake.messages = post_rows(971, "CoolChief", {"AceAlpha": "to", "BoldBeta": "bcc"}, "[demo] @AceAlpha look", "please", 45)
    server, fetch = viewer(env)
    try:
        waiting = fetch("/api/posts?name=demo")[1]["unanswered"]["AceAlpha"]
        assert set(waiting) == {"id", "subject", "ts_unix"} and abs(time.time() - 45 * 60 - waiting["ts_unix"]) < 60
        flag = next(m for m in fetch("/api/board?name=demo&part=now")[1]["members"] if m["agent"] == "AceAlpha")["flags"][0]
        assert flag["code"] == "unanswered" and flag["minutes"] == 45
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_the_viewers_help_marks_are_the_commands_owner_marks(tmp_path):
    cli, page = cli_module(), (ROOT / "viewer" / "index.html").read_text()
    marks = lambda name: set(re.findall(r'"([a-z_]+)"', re.search(r"const %s = new Set\(\[(.*?)\]" % name, page, re.S)[1]))
    owners = {code for code, (kind, _action) in cli.ROUND_ACTIONS.items() if kind == "owner"}
    assert marks("HARD") == owners - {"log_unreadable"}  # nothing waits at a terminal for that one
    assert marks("NOTE") == set(cli.NOTE_FLAGS)
    words = set(re.findall(r"\bf_([a-z_]+):", page))
    assert set(cli.FLAG_TEXT) <= words


def test_a_plan_file_with_values_of_another_kind_changes_nothing(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder, spec, chief = work / ".orrery-board" / "demo", tmp_path / "plan.json", ("--from", "CoolChief", "--why", "x")
    spec.write_text(json.dumps({"threads": [{"id": "ui", "title": "Slides"}], "tasks": [{"id": "a", "title": "one", "thread": "ui"}]}))
    board(env, "plan", "demo", "apply", str(spec), *chief)
    kept = {path.name: path.read_bytes() for path in (folder / "plan.json", folder / "plan-history.jsonl")}
    versions = sorted(path.name for path in (folder / "plan-versions").iterdir())
    for wrong in ({"goal": 5}, {"goal": ["x"]}, {"goal": {"title": "x"}}, {"tasks": {"a": {}}}, {"threads": "ui"}, [1], 5,
                  {"tasks": ["a"]}, {"tasks": [{"id": 7, "title": "x"}]}, {"threads": [{"id": "ui", "title": ["x"]}]},
                  {"threads": [{"id": "ui", "goal": 3}]}, {"tasks": [{"id": "a", "title": 5}]},
                  {"tasks": [{"id": "a", "eta": 5}]}, {"tasks": [{"id": "a", "note": {"k": 1}}]},
                  {"tasks": [{"id": "a", "+note": 3}]}, {"tasks": [{"id": "a", "evidence": {"f": 1}}]},
                  {"tasks": [{"id": "a", "+after": [["b"]]}]}, {"tasks": [{"id": "a", "runs": [None]}]},
                  {"goal": "new", "tasks": [{"id": "a", "owner": 5}]}):
        spec.write_text(json.dumps(wrong))
        for option in (("--dry-run",), ()):
            result = board(env, "plan", "demo", "apply", str(spec), *option, *chief, check=False)
            assert result.returncode == 1 and "Traceback" not in result.stderr and "plan file" in result.stderr, (wrong, result.stderr)
    spec.write_text('{"goal": ')
    assert "is not valid JSON" in board(env, "plan", "demo", "apply", str(spec), *chief, check=False).stderr
    assert kept == {path.name: path.read_bytes() for path in (folder / "plan.json", folder / "plan-history.jsonl")}
    assert versions == sorted(path.name for path in (folder / "plan-versions").iterdir())
    # A job number may be given as a number, and null leaves a field alone.
    spec.write_text(json.dumps({"goal": None, "tasks": [{"id": "a", "runs": [3890, "3891"], "note": None, "+evidence": "out/a.txt"}]}))
    board(env, "plan", "demo", "apply", str(spec), *chief)
    task = json.loads(board(env, "plan", "demo", "--json").stdout)["tasks"][0]
    assert task["runs"] == ["3890", "3891"] and task["evidence"] == ["out/a.txt"] and task["title"] == "one"


def test_a_board_closed_while_the_dashboard_was_asked_exits_and_resumes_nobody(env, tmp_path):
    work, fake = team(env, tmp_path)
    board_file = work / ".orrery-board" / "demo" / "board.json"
    for agent in ("AceAlpha", "BoldBeta"):
        board(env, "set", "demo", agent, "--desired", "paused")
    opened = json.loads(board_file.read_text())

    def end_at(look, **change):  # another command's write, as the ``look``-th list of agents is asked for
        asked = [0]
        board_file.write_text(json.dumps(opened))

        def on_get(path):
            if path == "/api/agents":
                asked[0] += 1
                if asked[0] == look:
                    board_file.write_text(json.dumps(dict(opened, **change)))
        fake.on_get, fake.calls = on_get, []
    closed = dict(closed={"at": "2026-12-22T08:00:00+09:00", "by": "owner", "why": "over"})
    for change, words in ((closed, "was closed meanwhile"), (dict(mail_instance_id=OTHER_INSTANCE), "moved to another ORRERY Mail meanwhile")):
        if change is not closed:  # a move is from the Mail the board is known to be on (its first record is none)
            fake.on_get, fake.instance = None, WATCHED_INSTANCE
            board_file.write_text(json.dumps(opened))
            board(env, "status", "demo")
            opened = json.loads(board_file.read_text())
            assert opened["mail_instance_id"] == WATCHED_INSTANCE
        end_at(2, **change)
        result = board(env, "pause", "demo", "--from", "CoolChief", check=False)
        assert result.returncode == 1 and words in result.stdout and fake.posted("/api/exit") == []
        end_at(1, **change)
        result = board(env, "restart", "demo", "AceAlpha", "--from", "CoolChief", "--standalone-ok", check=False)
        assert result.returncode == 1 and words in result.stderr
        assert fake.posted("/api/exit") == [] and fake.posted("/api/jump") == []
    end_at(2, **closed)  # BoldBeta is already on its way when the board closes: AceAlpha before it went as asked
    for agent in ("AceAlpha", "BoldBeta"):
        fake.rows[agent].update(running=False, category="gone", act_state=None, resume_capability="ready")
    end_at(1, **closed)
    result = board(env, "resume", "demo", "--from", "CoolChief", check=False)
    assert result.returncode == 1 and "was closed meanwhile" in result.stdout and fake.posted("/api/jump") == []


def test_adopt_keeps_its_record_before_giving_out_any_post(env, tmp_path, monkeypatch, capsys):
    work, fake = team(env, tmp_path)
    fake.messages = post_rows(42, "AceAlpha", {"BoldBeta": "to"}, "direct note", "still going", 0, topic=None)
    path = work / ".orrery-board" / "demo" / "outside.json"
    command = ["adopt", "demo", "42", "--from", "CoolChief"]
    path.mkdir()
    failed = board(env, *command, check=False)
    assert failed.returncode and not failed.stdout and "outside.json" in failed.stderr and "Traceback" not in failed.stderr
    path.rmdir()
    cli = in_process(env, monkeypatch)
    write = cli.write_json

    def full(file, data):
        if file == path:
            raise OSError("disk full")
        write(file, data)

    monkeypatch.setattr(cli, "write_json", full)
    capsys.readouterr()
    with pytest.raises(SystemExit, match="outside.json.*disk full"):
        cli.main(command)
    assert not capsys.readouterr().out and not path.exists()
    monkeypatch.setattr(cli, "write_json", write)
    left = as_it_waits(cli, monkeypatch, "mark_outside", lambda: board(env, "handover", "demo", "AceAlpha", "NewNova",
                                                                       "--no-annotate", "--from", "CoolChief"))
    with pytest.raises(SystemExit, match="roster"):
        cli.main(command)
    assert left and not capsys.readouterr().out and not path.exists()


def test_mail_outside_the_board_is_not_marked_once_the_board_moved(env, tmp_path, monkeypatch):
    work, fake = team(env, tmp_path)
    fake.instance = "instance-a"
    board(env, "status", "demo", "--json")  # the board's first use records its Mail
    folder = work / ".orrery-board" / "demo"
    record = json.loads((folder / "board.json").read_text())
    assert record["mail_instance_id"] == "instance-a"
    cli = cli_module()
    (folder / "board.json").write_text(json.dumps(dict(record, mail_instance_id="instance-b")))  # a rebind, meanwhile
    with pytest.raises(SystemExit, match="moved to another ORRERY Mail"):
        cli.mark_outside(folder, record, ["42"], "seen", "CoolChief")
    assert not (folder / "outside.json").exists()
    fake.instance = "instance-b"
    board(env, "outside", "demo", "--ack", "42", "--from", "CoolChief")
    assert json.loads((folder / "outside.json").read_text())["handled"]["42"]["how"] == "seen"


def in_process(env, monkeypatch):
    """The command as a module run here, on the test's own folders: for what happens between two of its steps."""
    for key, value in env.items():
        if key == "HOME" or key.startswith("ORRERY_BOARD_"):
            monkeypatch.setenv(key, value)
    monkeypatch.setenv("ORRERY_BOARD_BODY_OUT", "")
    monkeypatch.delenv("AGENT_NAME", raising=False)
    return cli_module()


def as_it_waits(cli, monkeypatch, command, change):
    """Run ``change`` right before ``command`` (a function of the command line) first takes the board's lock: what another
    command wrote while this one waited for a body, the dashboard or the lock."""
    real, done = cli.locked, []

    @contextlib.contextmanager
    def locked(directory, *args, **kwargs):
        if not done and any(frame.name == command for frame in traceback.extract_stack()):
            done.append(True)
            change()
        with real(directory, *args, **kwargs) as held:
            yield held
    monkeypatch.setattr(cli, "locked", locked)
    return done


def kept_files(folder):
    """Every file the board keeps but the lock, with its bytes (nothing half-made is left beside them)."""
    return {str(path.relative_to(folder)): path.read_bytes() for path in sorted(folder.rglob("*"))
            if path.is_file() and path.name != ".lock"}


FULL_DISK = OSError(28, "No space left on device")


def fails(*_args, **_kwargs):
    raise FULL_DISK


def test_a_record_without_its_newline_does_not_take_the_next_one_with_it(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder, chief = work / ".orrery-board" / "demo", ("--from", "CoolChief")
    board(env, "decide", "demo", "--quote", "first", *chief)
    board(env, "set", "demo", "AceAlpha", "--running", "one")
    board(env, "set", "demo", "AceAlpha", "--running", "")
    names = ("decisions.jsonl", "plan-history.jsonl", "runs.jsonl")
    for name in names:  # as a write cut short, a hand edit or a merge leaves it
        (folder / name).write_bytes((folder / name).read_bytes().rstrip(b"\n"))
    board(env, "decide", "demo", "--quote", "second", *chief)
    board(env, "set", "demo", "AceAlpha", "--running", "two")
    board(env, "set", "demo", "AceAlpha", "--running", "")
    board(env, "plan", "demo", "goal", "ship it soon", "--why", "asked", *chief)
    listed = board(env, "decide", "demo", "--list").stdout
    assert "D1" in listed and "D2" in listed and "first" in listed and "second" in listed
    assert [run["what"] for run in json.loads(board(env, "runs", "demo", "--json").stdout)["history"]] == ["two", "one"]
    assert "v2" in board(env, "plan", "demo", "history").stdout
    for name in names:
        for line in (folder / name).read_text().splitlines():
            json.loads(line)
    # A line that cannot be read keeps its number: the next decision is not given it again.
    with open(folder / "decisions.jsonl", "a") as handle:
        handle.write('{"id": "D7", "quote": "cut sh')
    assert "D8" in board(env, "decide", "demo", "--quote", "third", *chief).stderr
    assert "third" in board(env, "decide", "demo", "--list").stdout
    # Nor does the plan's history give a number twice: a change is found again by it.
    history = folder / "plan-history.jsonl"
    lines = history.read_text().splitlines()
    history.write_text("\n".join(["{cut sh"] + lines[1:]))
    board(env, "plan", "demo", "goal", "ship it now", "--why", "asked again", *chief)
    numbers = [json.loads(line)["seq"] for line in history.read_text().splitlines()[1:]]
    assert numbers == sorted(set(numbers)) and numbers[-1] == len(lines) + 1


def test_a_change_that_cannot_be_kept_whole_is_undone(env, tmp_path, monkeypatch, capsys):
    work, _fake = team(env, tmp_path)
    folder, chief = work / ".orrery-board" / "demo", ["--from", "CoolChief"]
    board(env, "plan", "demo", "task", "a", "--title", "one", "--owner", "AceAlpha", *chief)
    board(env, "plan", "demo", "task", "c", "--title", "watch", "--owner", "CoolChief", *chief)
    board(env, "set", "demo", "AceAlpha", "--running", "batch")
    kept = kept_files(folder)
    cli = in_process(env, monkeypatch)
    for broken, command in (("keep_version", ["plan", "demo", "task", "b", "--title", "two", *chief]),
                            ("append_line", ["plan", "demo", "task", "a", "--status", "done", *chief]),
                            ("keep_run", ["set", "demo", "AceAlpha", "--running", ""]),
                            ("keep_version", ["handover", "demo", "AceAlpha", "NewNova", "--no-annotate", *chief]),
                            ("keep_version", ["handover", "demo", "CoolChief", "BoldBeta", "--no-annotate", *chief])):
        with monkeypatch.context() as patch:
            patch.setattr(cli, broken, fails)
            with pytest.raises(SystemExit, match="nothing was changed"):
                cli.main(command)
        assert kept_files(folder) == kept, (broken, command)
    real = cli.write_json
    with monkeypatch.context() as patch:  # the roster is the last of what set writes: the run's end goes back out too
        patch.setattr(cli, "write_json", lambda path, data: fails() if Path(path).name == "members.json" else real(path, data))
        for command in (["set", "demo", "AceAlpha", "--running", ""], ["handover", "demo", "CoolChief", "BoldBeta", "--no-annotate", *chief]):
            with pytest.raises(SystemExit, match="nothing was changed"):
                cli.main(command)
            assert kept_files(folder) == kept
    # Closing stops the rounds with it, or neither.
    with monkeypatch.context() as patch:
        patch.setattr(cli, "write_json", lambda path, data: fails() if Path(path).name == "board.json" else real(path, data))
        board(env, "rounds", "demo", "--every", "30m", *chief)
        withrounds = kept_files(folder)
        with pytest.raises(SystemExit, match="nothing was changed"):
            cli.main(["close", "demo", "--why", "done", *chief])
        assert kept_files(folder) == withrounds
    # The plan is changed, and a roster that cannot follow it says so (a traceback looked as if nothing was done).
    before = json.loads((folder / "plan.json").read_text())
    with monkeypatch.context() as patch:
        patch.setattr(cli, "write_json", lambda path, data: fails() if Path(path).name == "members.json" else real(path, data))
        capsys.readouterr()
        cli.main(["plan", "demo", "task", "c", "--status", "working", *chief])
    assert "orrery-board set demo CoolChief --status working" in capsys.readouterr().err
    assert json.loads((folder / "plan.json").read_text())["version"] == before["version"]
    (folder / "rounds.json").unlink()
    kept = kept_files(folder)
    # A file that never lets itself be replaced stops nothing else from going back.
    replace = cli.os.replace
    with monkeypatch.context() as patch:
        patch.setattr(cli.os, "replace", lambda old, new: fails() if Path(new).name == "members.json" else replace(old, new))
        for command in (["set", "demo", "AceAlpha", "--running", ""], ["handover", "demo", "CoolChief", "BoldBeta", "--no-annotate", *chief]):
            with pytest.raises(SystemExit, match="nothing was changed"):
                cli.main(command)
            assert kept_files(folder) == kept, command
    # One that cannot be put back is named, with where its earlier content is, and the others go back.
    with monkeypatch.context() as patch:
        patch.setattr(cli, "keep_version", fails)
        patch.setattr(cli.os, "replace", lambda old, new: fails() if ".tmp-undo" in str(old) and Path(new).name == "plan.json"
                      else replace(old, new))
        with pytest.raises(SystemExit, match="could not be undone.*plan.json.*its earlier content is in") as stop:
            cli.main(["handover", "demo", "CoolChief", "BoldBeta", "--no-annotate", *chief])
    spare = Path(re.search(r"its earlier content is in (\S+)\)", str(stop.value))[1])
    assert spare.read_bytes() == kept["plan.json"]
    replace(str(spare), str(folder / "plan.json"))  # as the message says
    assert kept_files(folder) == kept
    # What is done stays done when only the second copies cannot be cleared away.
    unlink = cli.Path.unlink
    with monkeypatch.context() as patch:
        patch.setattr(cli.Path, "unlink", lambda self, *a, **k: fails() if ".tmp-undo" in self.name else unlink(self, *a, **k))
        cli.main(["handover", "demo", "CoolChief", "BoldBeta", "--no-annotate", *chief])
    assert "is a leftover copy and may go" in capsys.readouterr().err
    assert json.loads((folder / "board.json").read_text())["coordinator"] == "BoldBeta"
    assert {task["id"]: task["owner"] for task in json.loads((folder / "plan.json").read_text())["tasks"]}["c"] == "BoldBeta"
    for path in folder.glob(".tmp-undo-*"):
        path.unlink()
    board(env, "handover", "demo", "BoldBeta", "CoolChief", "--no-annotate", "--from", "BoldBeta")
    cli.main(["plan", "demo", "task", "b", "--title", "two", *chief])  # with room again it goes through
    assert kept_version(folder, json.loads((folder / "plan.json").read_text())["version"])["tasks"][-1]["id"] == "b"
    # Half a line on a full disk is taken off again, so that the next record is not lost with it.
    history = folder / "plan-history.jsonl"
    before = history.read_bytes()
    import builtins
    opened = builtins.open

    class Short:
        """A file whose disk fills after ten bytes."""
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.handle.close()

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def write(self, data):
            if len(data) <= 10:
                raise FULL_DISK
            return self.handle.write(data[:10])
    with monkeypatch.context() as patch:
        patch.setattr(cli, "open", lambda *a, **k: Short(opened(*a, **k)), raising=False)
        with pytest.raises(OSError):
            cli.append_line(history, {"kind": "note", "text": "x" * 100})
    assert history.read_bytes() == before


@pytest.mark.parametrize("step", ["before", "after", "rounds"])
def test_an_interrupted_mail_move_recovers_the_whole_set_on_next_open(env, tmp_path, step):
    work, fake = team(env, tmp_path)
    fake.instance = "source"
    root = work / ".orrery-board" / "demo"
    fake.messages = post_rows(101, "AceAlpha", {"BoldBeta": "to"}, "[demo] beginning", "original", 0)
    board(env, "posts", "demo", "--json")
    board(env, "rounds", "demo", "--max-runs", "2", "--from", "CoolChief")
    for name in ("outside.json", "acks.json", "seen.json"):
        (root / name).write_text('{"old": true}')
    earlier = {name: (root / name).read_bytes() for name in ("outside.json", "acks.json", "seen.json", "rounds.json", "posts.json")}
    fake.instance = "destination"
    script = """
import os, runpy, sys
from pathlib import Path
main = runpy.run_path(sys.argv[1])['main']
write = main.__globals__['write_json']
def interrupt(path, data):
    file = Path(path).name
    if file == 'board.json' and sys.argv[2] == 'before':
        os._exit(91)
    write(path, data)
    if (file, sys.argv[2]) in [('board.json', 'after'), ('rounds.json', 'rounds')]:
        os._exit(91)
main.__globals__['write_json'] = interrupt
main(['rebind', 'demo', '--from', 'CoolChief'])
"""
    cut = subprocess.run([PYTHON, "-B", "-c", script, str(CLI), step], env=env, capture_output=True, timeout=10)
    assert cut.returncode == 91, cut.stderr
    record = json.loads((root / "board.json").read_text())
    if step == "before":
        assert record["mail_instance_id"] == "source"
        assert all((root / name).read_bytes() == old for name, old in earlier.items())
    else:
        assert record["mail_instance_id"] == "destination"
        board(env, "plan", "demo")  # even a different command completes the move
        assert not (root / "acks.json").exists()
    board(env, "rebind", "demo", "--from", "CoolChief")
    [archive] = (root / ".mail-history").iterdir()
    assert all((archive / name).read_bytes() == old for name, old in earlier.items())
    assert not any((root / name).exists() for name in earlier if name != "rounds.json")
    assert json.loads((root / "rounds.json").read_text())["max_runs"] == 2
    assert not (root / ".rebind.json").exists()


def test_a_rebind_that_cannot_be_written_keeps_the_board_on_its_mail(env, tmp_path, monkeypatch):
    work, fake = watched_team(env, tmp_path)
    folder, chief = work / ".orrery-board" / "demo", ("--from", "CoolChief")
    board(env, "rounds", "demo", "--every", "30m", *chief)
    board(env, "outside", "demo", "--ack", "23", *chief)
    board(env, "rounds", "demo", "--ack", "AceAlpha", "321", *chief)
    board(env, "status", "demo")
    kept = kept_files(folder)
    assert {"acks.json", "outside.json"} <= set(kept)
    fake.instance = OTHER_INSTANCE
    cli = in_process(env, monkeypatch)
    real = cli.write_json
    with monkeypatch.context() as patch:
        patch.setattr(cli, "write_json", lambda path, data: fails() if Path(path).name == "board.json" else real(path, data))
        with pytest.raises(SystemExit, match="nothing was changed"):
            cli.main(["rebind", "demo", *chief])
    assert kept_files(folder) == kept
    cli.main(["rebind", "demo", *chief])
    assert not (folder / "acks.json").exists() and not (folder / "outside.json").exists()
    assert json.loads((folder / "board.json").read_text())["mail_instance_id"] == OTHER_INSTANCE


def test_a_handover_moves_the_member_the_tasks_and_the_runs_at_once(env, tmp_path, monkeypatch, capsys):
    work, _fake = team(env, tmp_path)
    folder, chief = work / ".orrery-board" / "demo", ["--from", "CoolChief", "--no-annotate"]
    board(env, "plan", "demo", "task", "a", "--title", "one", "--owner", "AceAlpha", "--from", "CoolChief")
    board(env, "set", "demo", "AceAlpha", "--task", "the first part", "--running", "batch")
    roster = lambda: json.loads((folder / "members.json").read_text())["members"]
    owner = lambda: json.loads((folder / "plan.json").read_text())["tasks"][0]["owner"]
    cli = in_process(env, monkeypatch)
    held, real = [], cli.revise_locked

    def in_the_same_hold(directory, *args, **kwargs):  # nobody else gets between the roster and the plan
        import fcntl
        with open(folder / ".lock", "a") as other:
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held.append(True)
        return real(directory, *args, **kwargs)
    monkeypatch.setattr(cli, "revise_locked", in_the_same_hold)
    cli.main(["handover", "demo", "AceAlpha", "BoldBeta", *chief])
    assert held == [True] and owner() == "BoldBeta" and roster()["BoldBeta"]["running"] == "batch"
    kept = kept_files(folder)
    again = board(env, "handover", "demo", "AceAlpha", "BoldBeta", *chief, check=False)
    assert again.returncode != 0 and "handed its work to BoldBeta already" in again.stderr
    elsewhere = board(env, "handover", "demo", "AceAlpha", "NewNova", *chief, check=False)
    assert elsewhere.returncode != 0 and "hand over BoldBeta's work instead" in elsewhere.stderr
    assert kept_files(folder) == kept and roster()["AceAlpha"]["last_task"] == "the first part"
    with monkeypatch.context() as patch:  # the brief is the last of it: without it the handover stands, and says so
        patch.setattr(cli, "save_brief", fails)
        capsys.readouterr()
        cli.main(["handover", "demo", "BoldBeta", "AceAlpha", *chief])
        assert "orrery-board brief demo BoldBeta writes it again" in capsys.readouterr().out
    # Back again: it has handed nothing over in this stay.
    assert owner() == "AceAlpha" and "handed_to" not in roster()["AceAlpha"] and roster()["BoldBeta"]["handed_to"] == "AceAlpha"
    board(env, "add", "demo", "BoldBeta", "--role", "worker", "--no-annotate")
    assert "handed_to" not in roster()["BoldBeta"]
    board(env, "set", "demo", "BoldBeta", "--desired", "left")
    board(env, "handover", "demo", "BoldBeta", "NewNova", *chief)  # it left without handing over: someone can still take it
    assert roster()["NewNova"]["handed_from"] == "BoldBeta"
    # A handover an older Board cut short: the tasks that still name the one who left are told.
    plan = json.loads((folder / "plan.json").read_text())
    plan["tasks"][0]["owner"] = "BoldBeta"
    (folder / "plan.json").write_text(json.dumps(plan))
    told = board(env, "handover", "demo", "BoldBeta", "NewNova", *chief, check=False)
    assert told.returncode != 0 and "plan tasks that still name it: a " in told.stderr


@pytest.mark.parametrize("recipient_state", ["active", "left"])
def test_handover_keeps_post_sources_when_notes_name_the_same_number_on_different_mails(env, tmp_path, recipient_state):
    _work, fake = team(env, tmp_path)
    chief = ("--from", "CoolChief")
    fake.instance, fake.topic_api = "source", True
    fake.messages = post_rows(101, "CoolChief", {"AceAlpha": "to"}, "[demo] former subject", "former item", 0)
    board(env, "posts", "demo", "--json")
    board(env, "set", "demo", "AceAlpha", "--task", "Work from #101")
    fake.instance = "destination"
    fake.messages = (post_rows(101, "CoolChief", {"BoldBeta": "to"}, "[demo] recycled number", "destination namesake", 0)
                     + post_rows(102, "CoolChief", {"BoldBeta": "to"}, "[demo] another task", "destination item", 0))
    board(env, "rebind", "demo", *chief)
    board(env, "set", "demo", "BoldBeta", "--task", "See #101 and #102", "--desired", recipient_state)
    board(env, "handover", "demo", "AceAlpha", "BoldBeta", "--no-annotate", *chief)
    brief = board(env, "brief", "demo", "BoldBeta").stdout
    assert "Work from #101" in brief and "旧 Mail または出所不明の投稿" in brief
    assert "destination namesake" not in brief
    assert ("destination item" in brief) == (recipient_state == "active")


def test_a_command_that_waited_changes_nothing_on_a_board_that_ended(env, tmp_path, monkeypatch, capsys):
    work, fake = watched_team(env, tmp_path)
    folder, chief = work / ".orrery-board" / "demo", ["--from", "CoolChief"]
    board(env, "plan", "demo", "task", "a", "--title", "one #POST", "--owner", "AceAlpha", *chief)
    board(env, "decide", "demo", "--quote", "first", *chief)
    board(env, "status", "demo")
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"goal": "another"}))
    board_file = folder / "board.json"
    opened = json.loads(board_file.read_text())
    assert opened["mail_instance_id"] == WATCHED_INSTANCE
    ends = ((dict(closed={"at": "2026-12-22T08:00:00+09:00", "by": "owner", "why": "over"}), "closed meanwhile"),
            (dict(mail_instance_id=OTHER_INSTANCE), "moved to another ORRERY Mail meanwhile"))
    commands = (("cmd_close", ["close", "demo", "--why", "late", *chief]),
                ("cmd_set", ["set", "demo", "AceAlpha", "--status", "done"]),
                ("add_member", ["add", "demo", "NewNova", "--role", "helper", "--no-annotate"]),
                ("revise_plan", ["plan", "demo", "goal", "another", "--why", "x", *chief]),
                ("revise_plan", ["plan", "demo", "task", "a", "--status", "done", *chief]),
                ("revise_plan", ["plan", "demo", "apply", str(spec), "--why", "x", *chief]),
                ("cmd_plan", ["plan", "demo", "link", "--post", "444", "--force", *chief]),
                ("cmd_decide", ["decide", "demo", "--quote", "second", *chief]),
                ("amend_decision", ["decide", "demo", "--amend", "D1", "--note", "better", *chief]),
                ("cmd_handover", ["handover", "demo", "AceAlpha", "NewNova", "--no-annotate", *chief]),
                ("mark_outside", ["outside", "demo", "--ack", "77", *chief]))
    for change, words in ends:
        for function, command in commands:
            board_file.write_text(json.dumps(opened, indent=2))
            before = {name: data for name, data in kept_files(folder).items() if name != "board.json"}
            ended = json.dumps(dict(opened, **change), indent=2)
            cli = in_process(env, monkeypatch)
            with monkeypatch.context() as patch:
                done = as_it_waits(cli, patch, function, lambda: board_file.write_text(ended))
                with pytest.raises(SystemExit) as stop:
                    cli.main(command)
            assert done and words in str(stop.value), (command, stop.value)
            assert board_file.read_text() == ended
            assert {name: data for name, data in kept_files(folder).items() if name != "board.json"} == before, command
    # The first record of a Mail, made meanwhile, is no move, but a rebind is one, even from a Mail that was not recorded.
    cli = in_process(env, monkeypatch)
    unknown = {key: value for key, value in opened.items() if key != "mail_instance_id"}
    board_file.write_text(json.dumps(opened, indent=2))
    assert cli.board_ended(folder, unknown) is None and cli.board_ended(folder, opened) is None
    board_file.write_text(json.dumps(dict(opened, rebound={"from": None, "to": WATCHED_INSTANCE, "by": "owner"}), indent=2))
    assert "moved to another ORRERY Mail" in cli.board_ended(folder, unknown)
    # Closed and opened again while a closing waited for its text: that closing is of the time before.
    board_file.write_text(json.dumps(opened, indent=2))
    text = tmp_path / "text.md"
    text.write_text("late words")

    def close_and_open(path, real=cli.text_from):
        board(env, "close", "demo", "--why", "a break", "--from", "owner")
        board(env, "reopen", "demo", "--why", "going on", "--from", "owner")
        return real(path)
    with monkeypatch.context() as patch:
        patch.setattr(cli, "text_from", close_and_open)
        with pytest.raises(SystemExit, match="closed and opened again meanwhile"):
            cli.main(["close", "demo", "--why", "late", "--body-file", str(text), *chief])
    assert "closed" not in json.loads(board_file.read_text())
    # A coordinator who handed over cannot close any more.
    board_file.write_text(json.dumps(opened, indent=2))
    with monkeypatch.context() as patch:
        as_it_waits(cli, patch, "cmd_close", lambda: board_file.write_text(json.dumps(dict(opened, coordinator="BoldBeta"), indent=2)))
        with pytest.raises(SystemExit, match="has another coordinator now"):
            cli.main(["close", "demo", "--why", "late", *chief])
    assert "closed" not in json.loads(board_file.read_text())


def test_a_run_may_be_called_normal_and_is_tied_only_to_a_task_there_is(env, tmp_path, monkeypatch):
    work, _fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    record = lambda: json.loads((folder / "members.json").read_text())["members"]["AceAlpha"]
    board(env, "set", "demo", "AceAlpha", "--running", "normal", "--job", "normal", "--wake", "bcc-only")
    assert record()["running"] == "normal" and record()["job"] == "normal" and record()["wake"] == "bcc-only"
    assert [run["what"] for run in json.loads(board(env, "runs", "demo", "--json").stdout)["now"]] == ["normal"]
    board(env, "set", "demo", "AceAlpha", "--wake", "normal")
    assert "wake" not in record() and record()["running"] == "normal"
    board(env, "set", "demo", "AceAlpha", "--running", "")
    board(env, "plan", "demo", "task", "t", "--title", "one", "--from", "owner")
    cli = in_process(env, monkeypatch)
    with monkeypatch.context() as patch:
        as_it_waits(cli, patch, "cmd_set", lambda: board(env, "plan", "demo", "task", "t", "--remove", "--why", "gone", "--from", "owner"))
        with pytest.raises(SystemExit, match="no task t in the plan"):
            cli.main(["set", "demo", "AceAlpha", "--running", "one", "--for", "t"])
    assert "running" not in record()


def test_a_resume_keeps_what_a_member_back_at_work_says_of_itself(env, tmp_path):
    work, fake = team(env, tmp_path)
    record = lambda agent: json.loads((work / ".orrery-board" / "demo" / "members.json").read_text())["members"][agent]
    for agent in ("AceAlpha", "BoldBeta"):
        board(env, "set", "demo", agent, "--desired", "paused")
    seen = []
    fake.on_exit = lambda session: seen.append((session, record("AceAlpha").get("paused_at")))
    board(env, "pause", "demo", "--from", "CoolChief")
    assert [session for session, _ in seen] == ["AceAlpha", "BoldBeta"]
    assert seen[0][1] is None and seen[1][1]  # kept as each one went, not at the end
    fake.on_exit = None

    def back(session):  # AceAlpha, back first, takes the next rest while BoldBeta is still coming up
        if session == "BoldBeta":
            assert record("AceAlpha")["resumed_at"] and record("AceAlpha")["desired"] == "active"
            for wish in ("active", "paused"):
                board(dict(env, AGENT_NAME="AceAlpha"), "set", "demo", "AceAlpha", "--desired", wish)
    fake.on_jump = back
    board(env, "resume", "demo", "--only", "AceAlpha,BoldBeta", "--from", "CoolChief")
    assert record("AceAlpha")["desired"] == "paused" and record("BoldBeta")["desired"] == "active"

    def during(*said):  # one that says something of itself before its own resume is through, in the same second or not
        fake.rows["AceAlpha"].update(running=False, category="gone", act_state=None, resume_capability="ready")
        fake.on_jump = lambda session: board(dict(env, AGENT_NAME=session), "set", "demo", session, *said)
        board(dict(env, AGENT_NAME="AceAlpha"), "set", "demo", "AceAlpha", "--desired", "paused")
        board(env, "resume", "demo", "--only", "AceAlpha", "--from", "CoolChief")
        return record("AceAlpha")["desired"]
    assert during("--desired", "paused") == "paused" and record("AceAlpha")["resumed_at"]
    assert during("--status", "working") == "active" and record("AceAlpha")["status"] == "working"  # no word on its wish


def test_a_board_closed_while_a_member_comes_up_or_goes_is_left_as_it_was(env, tmp_path):
    work, fake = team(env, tmp_path)
    folder = work / ".orrery-board" / "demo"
    for agent in ("AceAlpha", "BoldBeta"):
        board(env, "set", "demo", agent, "--desired", "paused")
    opened, roster = (folder / "board.json").read_bytes(), (folder / "members.json").read_bytes()

    def close(_session):
        board(env, "close", "demo", "--why", "over", "--from", "owner")
    fake.on_exit = close
    result = board(env, "pause", "demo", "--from", "CoolChief", check=False)
    assert result.returncode == 1 and fake.posted("/api/exit") == ["AceAlpha"]
    assert "changed    AceAlpha: the board was closed meanwhile; the roster was left as it was" in result.stdout
    assert (folder / "members.json").read_bytes() == roster
    (folder / "board.json").write_bytes(opened)
    fake.on_exit, fake.on_jump, fake.calls = None, close, []
    result = board(env, "resume", "demo", "--only", "AceAlpha", "--from", "CoolChief", check=False)
    assert result.returncode == 1 and fake.posted("/api/jump") == ["AceAlpha"] and fake.posted("/api/annotate") == []
    assert "it runs, but the board was closed meanwhile" in result.stdout and "orrery-board members" not in result.stdout
    assert (folder / "members.json").read_bytes() == roster


def test_a_pause_leaves_a_row_of_another_identity_or_of_a_mixed_answer_alone(env, tmp_path):
    _work, fake = watched_team(env, tmp_path)
    board(env, "set", "demo", "AceAlpha", "--desired", "paused")
    board(env, "status", "demo")
    asked, number = [0], fake.rows["AceAlpha"]["mail_agent_id"]

    def another(path):  # the name is another Mail identity's by the second look
        if path == "/api/agents":
            asked[0] += 1
            if asked[0] == 2:
                fake.rows["AceAlpha"]["mail_agent_id"] = 100
    fake.on_get = another
    result = board(env, "pause", "demo", "--from", "CoolChief", check=False)
    assert result.returncode == 1 and "another Mail identity now" in result.stdout and fake.posted("/api/exit") == []
    fake.on_get, fake.rows["AceAlpha"]["mail_agent_id"] = None, number
    for mixed in ("roster", "row"):
        if mixed == "roster":
            fake.project = "/work/demo-project"
        else:
            fake.project, fake.rows["AceAlpha"]["project_key"] = None, "/work/demo-project"
        result = board(env, "pause", "demo", "--from", "CoolChief", check=False)
        assert result.returncode == 1 and fake.posted("/api/exit") == [], mixed
    del fake.rows["AceAlpha"]["project_key"]
    board(env, "pause", "demo", "--from", "CoolChief", check=False)
    assert fake.posted("/api/exit") == ["AceAlpha"]


def test_a_refused_rounds_setting_changes_none_of_them(env, tmp_path, monkeypatch):
    work, _fake = watched_team(env, tmp_path)
    folder, chief = work / ".orrery-board" / "demo", ["--from", "CoolChief"]
    rounds_file = folder / "rounds.json"
    both = board(env, "rounds", "demo", "--every", "45m", "--quota", "off", *chief).stdout
    assert "no longer read the usage limits" in both and "every 45 min" in both
    board(env, "plan", "demo", "task", "a", "--title", "one", "--owner", "AceAlpha", *chief)
    kept = rounds_file.read_bytes()
    for wrong in (["--stop", "--quota", "on"], ["--every", "bad", "--quota", "on"], ["--every", "0", "--quota", "on"],
                  ["--stop", "--start", "--quota", "on"]):
        assert board(env, "rounds", "demo", *wrong, *chief, check=False).returncode != 0
        assert rounds_file.read_bytes() == kept, wrong
    board(env, "plan", "demo", "task", "a", "--status", "done", *chief)
    cli = in_process(env, monkeypatch)
    with monkeypatch.context() as patch:  # a task comes between the look and the stop
        as_it_waits(cli, patch, "cmd_rounds", lambda: board(env, "plan", "demo", "task", "b", "--title", "two", *chief))
        with pytest.raises(SystemExit, match=r"1 task\(s\) still open: b"):
            cli.main(["rounds", "demo", "--stop", *chief])
    assert "stopped" not in json.loads(rounds_file.read_text())
    board(env, "rounds", "demo", "--stop", "--force", *chief)
    watcher_state(env, "active")
    for change, words in ((dict(switching={"from": "active", "to": "off", "at": time.time()}), "began a switch meanwhile"),
                          (dict(events="none"), "cannot be read now")):
        cli = in_process(env, monkeypatch)
        with monkeypatch.context() as patch:
            as_it_waits(cli, patch, "cmd_rounds", lambda: watcher_state(env, "active", **change))
            with pytest.raises(SystemExit, match=words):
                cli.main(["rounds", "demo", "--start", *chief])
        assert json.loads(rounds_file.read_text())["stopped"] is True
        watcher_state(env, "active")
    board(env, "rounds", "demo", "--start", *chief)
    assert json.loads(rounds_file.read_text())["stopped"] is False


def test_damaged_rounds_of_a_watched_board_are_not_started_anew(env, tmp_path):
    work, _fake = watched_team(env, tmp_path)
    rounds_file, chief = work / ".orrery-board" / "demo" / "rounds.json", ("--from", "CoolChief")
    board(env, "rounds", "demo", "--every", "30m", *chief)
    damaged = b'{"every": 30, "stopped": true, "set_by": "Cool'
    rounds_file.write_bytes(damaged)
    for mode, commands in (("active", (("--quota", "off"), ("--review",), ("--start",))),
                           ("shadow", (("--quota", "off"), (), ("--review",), ("--every", "1h"), ("--start",)))):
        watcher_state(env, mode)
        for option in commands:
            refused = board(env, "rounds", "demo", *option, *chief, check=False)
            assert refused.returncode != 0 and "Traceback" not in refused.stderr, (mode, option)
            assert rounds_file.read_bytes() == damaged, (mode, option)
    board(env, "rounds", "demo", "--stop", "--force", *chief)  # stopped is what it cannot say: that much may be written
    assert json.loads(rounds_file.read_text())["stopped"] is True
    rounds_file.write_bytes(damaged)
    board(env, "close", "demo", "--why", "done", *chief)
    assert json.loads(rounds_file.read_text())["stopped"] is True
    rounds_file.write_bytes(damaged)  # and damaged while the board is closed: it stays closed until someone sees to it
    refused = board(env, "reopen", "demo", *chief, check=False)
    assert refused.returncode != 0 and rounds_file.read_bytes() == damaged
    assert json.loads((rounds_file.parent / "board.json").read_text())["closed"]
    watcher_state(env, "off")
    board(env, "reopen", "demo", *chief)
    rounds_file.write_bytes(damaged)
    board(env, "rounds", "demo", "--quota", "off", *chief)  # with no watcher it is only settings, as before
    assert json.loads(rounds_file.read_text())["quota"] is False


def test_a_board_closed_by_an_older_board_waits_for_start_once_open(env, tmp_path):
    work, _fake = watched_team(env, tmp_path)
    folder, chief = work / ".orrery-board" / "demo", ("--from", "CoolChief")
    board(env, "status", "demo")
    watcher_state(env, "active")
    board(env, "close", "demo", "--why", "done", *chief)
    (folder / "rounds.json").unlink()  # as an older Board left it: no rounds set, nothing said to stop
    opened = board(env, "reopen", "demo", *chief)
    assert json.loads((folder / "rounds.json").read_text())["stopped"] is True
    assert "goes on with the same command" in opened.stderr
    assert "goes round itself" in board(env, "rounds", "demo", "--start", *chief).stdout


def test_a_watchers_record_without_its_lists_is_not_a_quiet_one(env, tmp_path, monkeypatch):
    watched_team(env, tmp_path)
    board(env, "rounds", "demo", "--quota", "off", "--from", "CoolChief")
    cli = in_process(env, monkeypatch)
    for missing in ("events", "pending", "history"):
        path = watcher_state(env, "active")
        path.write_text(json.dumps({key: value for key, value in json.loads(path.read_text()).items() if key != missing}))
        assert cli.watcher_patrol_summary("demo").get("invalid") is True
        refused = board(env, "rounds", "demo", "--review", "--from", "CoolChief", check=False)
        assert refused.returncode != 0 and "cannot be read" in refused.stderr


def test_a_post_without_its_sender_time_or_recipients_is_not_read(env, tmp_path, monkeypatch):
    team(env, tmp_path)
    cli = in_process(env, monkeypatch)
    post = {"id": 7, "ts_unix": 100, "sender": "CoolChief", "subject": "x", "body_md": "y",
            "recipients": [{"name": "AceAlpha", "kind": "to", "read_ts": None, "ack_ts": None}]}
    reply = lambda one: {"ok": True, "topic": "demo", "order": "newest_first", "count": 1, "has_more": False, "messages": [one]}
    monkeypatch.setattr(cli, "dashboard", lambda path: reply(dict(post, recipients=[])))
    assert list(cli.topic_posts({"topic": "demo"})) == [7]  # sent to nobody is an answer
    for change in ({"sender": None}, {"sender": ""}, {"ts_unix": None}, {"ts_unix": True}, {"ts_unix": "100"}, {"recipients": None},
                   {"recipients": [{"kind": "to"}]}, {"recipients": [{"name": "AceAlpha"}]}, {"recipients": [{"name": "AceAlpha", "kind": "all"}]},
                   {"recipients": ["AceAlpha"]}):
        monkeypatch.setattr(cli, "dashboard", lambda path, change=change: reply(dict(post, **change)))
        with pytest.raises(ValueError, match="without its sender, time or recipients"):
            cli.topic_posts({"topic": "demo"})
    for gone in ("sender", "ts_unix", "recipients"):
        monkeypatch.setattr(cli, "dashboard", lambda path, gone=gone: reply({key: value for key, value in post.items() if key != gone}))
        with pytest.raises(ValueError, match="without its sender, time or recipients"):
            cli.topic_posts({"topic": "demo"})


def test_a_limit_that_is_no_number_or_has_no_name_is_not_low(env, tmp_path, monkeypatch):
    team(env, tmp_path)
    cli = in_process(env, monkeypatch)
    live_rows = {"AceAlpha": live("AceAlpha", harness_kind="codex", provider="codex", program="codex-cli")}
    roster = {"members": {"AceAlpha": {"desired": "active"}}}
    quota = lambda *buckets, **row: cli.board_quotas(roster, live_rows, {"providers": [dict({"provider": "codex", "buckets": list(buckets)}, **row)]})[0]
    week = {"id": "week", "used_percent": 20.0, "remaining_percent": 80.0}
    for odd in ({"remaining_percent": True}, {"used_percent": True, "remaining_percent": False}, {"remaining_percent": float("nan")}):
        read = quota(week, dict({"id": "5h"}, **odd))
        assert cli.quota_items([read], ()) == [] and read["unknown"] == ["5h"] and not read["partial"]
    for nameless in ({}, {"remaining_percent": 1.0}, {"id": "", "remaining_percent": 1.0}, None, "5h"):
        read = quota(week, nameless)
        assert cli.quota_items([read], ()) == [] and read["partial"] is True
    assert cli.board_quotas(roster, live_rows, {"providers": [{"provider": "codex", "buckets": {"5h": 1}}]})[0]["partial"] is True
    assert [item["buckets"] for item in cli.quota_items([quota(week, {"id": "5h", "remaining_percent": 1})], ())] == [["5h"]]


def test_a_plan_file_may_give_helpers_as_text_and_add_to_them(env, tmp_path):
    work, _fake = team(env, tmp_path)
    spec, chief = tmp_path / "plan.json", ("--from", "CoolChief", "--why", "x")
    spec.write_text(json.dumps({"tasks": [{"id": "a", "title": "one", "helpers": "AceAlpha, CoolChief", "+helpers": ["BoldBeta"],
                                           "+evidence": "out/a.txt"}]}))
    board(env, "plan", "demo", "apply", str(spec), *chief)
    task = json.loads(board(env, "plan", "demo", "--json").stdout)["tasks"][0]
    assert task["helpers"] == ["AceAlpha", "CoolChief", "BoldBeta"] and task["evidence"] == ["out/a.txt"]


def test_a_post_cannot_link_two_versions_and_legacy_duplicates_can_be_undone(env, tmp_path):
    work, _ = team(env, tmp_path)
    folder, chief = work / ".orrery-board" / "demo", ("--from", "CoolChief")
    for name in ("one", "two"):
        board(env, "plan", "demo", "task", name, "--title", name, "--why", name, *chief)
    link = ("plan", "demo", "link", *chief, "--post", "51")
    board(env, *link, "--version", "2", "--force")
    history = folder / "plan-history.jsonl"
    before = history.read_text()
    refused = board(env, *link, "--version", "3", "--force", check=False)
    assert refused.returncode and "v2" in refused.stderr and history.read_text() == before
    duplicate = json.loads(before.splitlines()[-1])
    duplicate.update(version=3, seq=duplicate["seq"] + 1)
    history.write_text(before + json.dumps(duplicate) + "\n")
    cli = cli_module()
    assert "v3" in board(env, *link, "--undo").stdout
    assert cli.posts_tied(folder) == {51: 2} and cli.version_posts(cli.read_history(folder))[2] == 51
    assert "v2" in board(env, *link, "--undo").stdout
    assert not cli.posts_tied(folder)
    board(env, "plan", "demo", "link", *chief, "--post", "52", "--version", "2", "--force")


def test_a_version_is_tied_to_one_post_at_a_time(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder, chief = work / ".orrery-board" / "demo", ("--from", "CoolChief")
    board(env, "plan", "demo", "task", "a", "--title", "one", "--note", "see #POST", *chief)
    note = lambda: json.loads((folder / "plan.json").read_text())["tasks"][0]["note"]
    board(env, "plan", "demo", "link", "--post", "444", "--force", *chief)
    assert note() == "see #444"
    kept = kept_files(folder)
    for force in ((), ("--force",)):
        refused = board(env, "plan", "demo", "link", "--post", "555", *force, *chief, check=False)
        assert refused.returncode != 0 and kept_files(folder) == kept
    assert "tied to #444 already" in refused.stderr and "--undo --post 444" in refused.stderr
    board(env, "plan", "demo", "link", "--post", "444", "--force", *chief)  # the same post again is no change of it
    board(env, "plan", "demo", "link", "--undo", "--post", "444", *chief)
    assert note() == "see #POST"
    board(env, "plan", "demo", "link", "--post", "555", "--force", *chief)
    assert note() == "see #555"


def test_a_body_that_cannot_be_written_is_told_before_or_given_whole(env, tmp_path, monkeypatch, capsys):
    work, _fake = team(env, tmp_path)
    folder, chief = work / ".orrery-board" / "demo", ["--from", "CoolChief"]
    plain = tmp_path / "plain"
    plain.write_text("a file, not a folder")
    refused = board(env, "decide", "demo", "--quote", "first", *chief, "--body-out", str(plain / "post.md"), check=False)
    assert refused.returncode != 0 and "is a file, not a folder" in refused.stderr and not (folder / "decisions.jsonl").exists()
    cli = in_process(env, monkeypatch)
    real = Path.write_text
    out = tmp_path / "post.md"
    monkeypatch.setattr(cli.Path, "write_text", lambda self, *a, **k: fails() if self == out else real(self, *a, **k))
    cli.main(["decide", "demo", "--quote", "first", *chief, "--body-out", str(out)])  # the disk fills after the record
    printed = capsys.readouterr()
    post = json.loads(printed.out)
    assert "first" in post["body_md"] and "could not be written" in printed.err and "D1 kept" in printed.err
    assert len((folder / "decisions.jsonl").read_text().splitlines()) == 1
    # A file this user may write and not read takes the body all the same: it is not read back.
    out.write_bytes(b"")
    out.chmod(0o200)
    given = board(env, "decide", "demo", "--quote", "second\nin two lines", *chief, "--body-out", str(out))
    out.chmod(0o600)
    assert "body_md" not in json.loads(given.stdout) and "> second" in out.read_text()
    assert "as plain text (%d lines)" % len(out.read_text().splitlines()) in given.stderr


def test_usage_is_of_this_mails_agents_each_once_and_says_what_it_could_not_read(env, tmp_path):
    records = {}
    for agent, count in (("CoolChief", 1), ("AceAlpha", 1000), ("BoldBeta", 1), ("Guest", 1000)):
        records[agent] = tmp_path / (agent + ".jsonl")
        records[agent].write_text(assistant("m1", "claude-sonnet-5-5", "2099-12-03T00:00:00Z", input_tokens=count) + "\n")
    rows = [live(agent, harness_kind="claude", provider="claude", transcript_path=str(path)) for agent, path in records.items()]
    _work, fake = team(env, tmp_path, *rows)
    fake.instance = WATCHED_INSTANCE
    usage = lambda *args: json.loads(board(env, "usage", "demo", "--json", *args).stdout)
    whole = usage()
    assert whole["total_tokens"] == 1002 and whole["not_counted"] == [] and whole["cost_incomplete"] is False
    once, twice = usage("--with", "Guest"), usage("--with", "Guest,Guest")
    assert once["total_tokens"] == twice["total_tokens"] == 2002 and len(twice["agents"]) == 4
    fake.rows["AceAlpha"]["mail_instance_id"] = OTHER_INSTANCE  # a namesake on another Mail
    other = usage()
    assert other["total_tokens"] == 2 and other["not_counted"] == ["AceAlpha"] and other["cost_incomplete"] is True
    del fake.rows["AceAlpha"]["mail_instance_id"]
    good = records["AceAlpha"].read_text()
    for broken in (good[:-20], assistant("m2", "claude-sonnet-5-5", "2099-12-03T00:00:00Z", input_tokens="unknown"),
                   assistant("m2", "claude-sonnet-5-5", "2099-12-03T00:00:00Z", input_tokens=True)):
        records["AceAlpha"].write_text(good + broken + "\n")
        report = usage()
        ace = next(item for item in report["agents"] if item["agent"] == "AceAlpha")
        assert report["total_tokens"] == 1002 and report["cost_incomplete"] is True and report["not_counted"] == []
        assert ace["notes"] == ["lines of its record that could not be read: 1"]
    assert "+?" in board(env, "usage", "demo").stdout
    # A long prompt costs its own price whether or not the record's model name carries a date.
    records["AceAlpha"].write_text(assistant("m1", "claude-haiku-5-5", "2099-12-03T00:00:00Z", input_tokens=150000) + "\n"
                                   + assistant("m2", "claude-haiku-5-5-20261001", "2099-12-03T00:00:00Z", input_tokens=150000) + "\n")
    models = next(item for item in usage()["agents"] if item["agent"] == "AceAlpha")["models"]
    assert len(models) == 2 and len({tokens["cost"] for tokens in models.values()}) == 1 and all(">100K" in model for model in models)


def test_the_copy_stays_for_a_watchers_job_of_any_file_name_or_shape(env, tmp_path):
    import plistlib
    import socket
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "launchctl").write_text("#!/bin/sh\nexit 0\n")
    (tools / "launchctl").chmod(0o755)
    env["PATH"] = "%s:%s" % (tools, env["PATH"])
    with socket.socket() as spare:
        spare.bind(("127.0.0.1", 0))
        port = spare.getsockname()[1]
    agents = Path(env["HOME"]) / "Library" / "LaunchAgents"
    copy = Path(env["HOME"]) / "Library" / "Application Support" / "orrery-board" / "autostart"
    label = "local.orrery-board.watcher.demo.guard"
    whole = plistlib.dumps({"Label": label, "ProgramArguments": ["/usr/bin/python3", str(copy / "bin" / "orrery-board"), "watcher"]})
    elsewhere = plistlib.dumps({"Label": "com.example.other", "ProgramArguments": ["/usr/bin/true"]})
    for name, content, stays in ((label, whole[:-60], True), (label, plistlib.dumps({"Label": label}), True),
                                 (label, plistlib.dumps(["not a job"]), True), ("enabled." + label, whole, True),
                                 ("com.example.mine", whole, True), ("com.example.other", elsewhere, False),
                                 ("com.example.shell", plistlib.dumps({"Label": "com.example.shell", "ProgramArguments": [
                                     "/bin/sh", "-c", 'cd / && exec "%s/bin/orrery-board" watcher tick demo' % copy]}), True),
                                 ("com.example.broken", b"not a plist", False)):
        board(env, "serve", "--port", str(port), "--autostart")
        job = agents / (name + ".plist")
        job.write_bytes(content)
        result = board(env, "serve", "--no-autostart")
        assert "autostart removed" in result.stdout and not (agents / "local.orrery-board.viewer.plist").exists(), name
        assert (copy / "bin" / "boardwatcher.py").exists() is stays, name
        job.unlink()
        shutil.rmtree(copy, ignore_errors=True)


def test_the_viewer_shows_a_board_on_another_mail_as_its_error(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.instance = WATCHED_INSTANCE
    board(env, "status", "demo")
    server, fetch = viewer(env)
    try:
        assert fetch("/api/board?name=demo&part=now")[0] == 200
        record = work / ".orrery-board" / "demo" / "board.json"
        record.write_text(json.dumps(dict(json.loads(record.read_text()), mail_instance_id=OTHER_INSTANCE)))
        for part in ("", "&part=now"):
            code, reply = fetch("/api/board?name=demo" + part)
            assert code == 404 and OTHER_INSTANCE in reply["error"], part
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_the_copys_fingerprint_is_of_every_file_and_the_same_in_the_installer(tmp_path):
    cli, root = cli_module(), tmp_path / "copy"
    for part in ("bin", "viewer", "skills"):
        shutil.copytree(ROOT / part, root / part, ignore=shutil.ignore_patterns("__pycache__"))
    first = cli.copy_fingerprint(root)
    code = re.search(r"\n(import hashlib.*?)\nhere, copy = ", (ROOT / "install.sh").read_text(), re.S)[1]
    installer = {}
    exec(code, installer)
    assert installer["fingerprint"](root) == first == cli.copy_fingerprint(ROOT)
    (root / "bin" / "__pycache__").mkdir()
    (root / "bin" / "__pycache__" / "x.pyc").write_bytes(b"made by running it")
    (root / "viewer" / ".DS_Store").write_bytes(b"made by looking at it")
    assert cli.copy_fingerprint(root) == first
    seen = {first}
    for name in ("viewer/orrery/theme.css", "skills/orrery-board/SKILL.md", "bin/boardwatcher.py"):
        with open(root / name, "a") as handle:
            handle.write("\n")
        seen.add(cli.copy_fingerprint(root))
    assert len(seen) == 4 and installer["fingerprint"](root) in seen


# ── after the watcher's first active trial (2026-12-22): only what is worth a notice ──

def test_what_makes_a_later_post_the_same_one_again():
    cli = cli_module()

    def post(number, subject, body="", to=("CoolChief",), missing=("AceAlpha",), tag="[demo] @CoolChief "):
        return {"id": number, "subject": tag + subject, "body": body, "missing": [who for who in missing if who not in to],
                "recipients": {who: {} for who in to}}
    both = ("CoolChief", "AceAlpha")

    def again(subject, words, later, body, to=both, **more):
        return bool(cli.sent_again(post(512, subject, words, **more), [post(900, later, body, to, **more)]))
    for later, body in (("[done] the film is finished (again)", "told anew"), ("[done] the film is finished（再送）", "told anew"),
                        ("#512 の再送：[done] the film is finished", "told anew"), ("again: #512", "its gist"), ("resent #512", "its gist"),
                        ("送り直し #512", "its gist"), ("#512の再送です", "its gist"), ("【再送】the film is finished", "told anew"),
                        ("再送：the film is finished", "told anew"), ("[again] the film is finished", "told anew"),
                        ("#512 の bcc 漏れ（再送）", "its gist"), ("the film（#512 の再送）to AceAlpha too", "its gist"),
                        ("the film (again) is finished", "told anew"),
                        ("the film is finished", "it  is\ndone")):
        assert again("[done] the film is finished", "it is done", later, body), later
    for later, body in (("[done] the film is finished", "the next day's"), ("what comes next", "after #512 and again: #512"), ("about #512", "x"),
                        ("again: #5120", "x"), ("again: #512abc", "x"), ("Revert the film is finished B", "x"), ("#512 の再送テスト", "x"),
                        ("re: the film is finished", "it is done"), ("again and again", "it is done"),
                        ("#511 の再送：the film is finished", "it is done"), ("#511 の件（再送）", "x"),  # it names another one
                        ("#512 の bcc 漏れ", "x")):
        assert not again("[done] the film is finished", "it is done", later, body), later
    for short in ("完了", "✅", "!!!!!!", "再送テスト", "what to do again"):
        assert again(short, "the same words", short, "the same words") and not again(short, "one thing", short, "another"), short
    assert not again("", "", "", "") and not again("x", "", "x", "")  # nothing to go by
    for tag in ("[run-again] @CoolChief ", "[again] @CoolChief "):  # the board's own name says nothing about a post
        assert not again("日報", "Monday", "日報", "Tuesday", tag=tag) and again("日報", "Monday", "日報（再送）", "Tuesday", tag=tag), tag
    # Off the roster when it went out again: not missed then, and not reached either.
    assert not again("the film", "it is done", "the film (again)", "it is done", to=("CoolChief",), missing=())
    # Two of the same subject missed: the one that is named went out again, the other one did not.
    first, second, third = post(500, "日報", "Monday"), post(501, "日報", "Tuesday"), post(502, "#501 の再送：日報", "Tuesday", both)
    for subject in (third["subject"], "[demo] @AceAlpha 日報（#501 の再送）", "[demo] @AceAlpha 日報（#501 の再送）宛先追加"):
        third["subject"] = subject
        assert not cli.sent_again(first, [third, second]) and cli.sent_again(second, [third]) == {"AceAlpha"}, subject
    # A sending that missed someone too, sent once more: as the first one's, or as its own.
    for once_more in ("#500 の再送", "again: #501"):
        first, second, third = post(500, "日報", "Monday"), post(501, "#500 の再送", "gist"), post(502, once_more, "gist", both)
        assert cli.sent_again(first, [third, second]) == cli.sent_again(second, [third]) == {"AceAlpha"}, once_more
    # One post for several that missed someone.
    parts = lambda subject: cli.subject_parts("[demo] @AceAlpha " + subject)
    for subject in ("again: #12, again: #15, again: #17 のまとめ（#19）", "again: #12, #15 and #17", "#12・#15・#17 の再送：のまとめ", "（#12、#15 と #17 の再送）",
                    "again: #12 #15 #17", "resent #12 & #15 / #17", "again: #12 and again: #15 and again: #17", "again: #12 と again: #15、#17"):
        assert parts(subject)[1:] == (True, {12, 15, 17}), subject
    assert parts("again: #12, the film") == ("the film", True, {12}) and parts("#12, #15 の件") == ("#12, #15 の件", False, set())
    assert parts("again: #12, #15abc")[2] == {12} and parts("the film, to all") == ("the film, to all", False, set())
    for subject in ("again: #12、#15は未確認です", "again: #12 / #15 は明日回答", "again: #12, #15 が未着"):  # the next clause's
        assert parts(subject)[1:] == (True, {12}), subject
    assert parts("/README.md")[0] == "/readme.md" and parts("again: とても大事")[0] == "とても大事"
    for number in (12, 15):
        assert cli.sent_again(post(number, "one of them", "x"), [post(18, "again: #12, #15", "gist", both)]) == {"AceAlpha"}
    several = post(502, "again: #500, #501", "gist")  # one that answered for both missed someone too
    one, other = post(503, "again: #501", "x", both), post(504, "#500 の再送", "x", both)
    assert cli.sent_again(several, [one]) == cli.sent_again(several, [other]) == set()  # half of it was told
    assert cli.sent_again(several, [other, one]) == cli.sent_again(several, [post(505, "again: #502", "x", both)]) == {"AceAlpha"}
    loop = [post(501, "again: #502", to=both), post(502, "again: #501", to=both)]
    assert not cli.sent_again(post(500, "日報"), loop)  # numbers that name each other come to an end


def test_each_post_that_missed_someone_shows_until_it_is_sent_again(env, tmp_path):
    work, fake = team(env, tmp_path)
    some, everyone = {"CoolChief": "to"}, {"CoolChief": "to", "AceAlpha": "bcc"}

    def missed():
        row = status_rows(env)["BoldBeta"]
        return [flag["id"] for flag in row["flags"] if flag["code"] == "post_missed"], [post["id"] for post in row["missed_posts"]]
    fake.messages = post_rows(500, "BoldBeta", some, "[demo] the first", "x", -.1)
    assert missed() == ([500], [500])
    fake.messages += post_rows(501, "BoldBeta", some, "[demo] the second", "y", -.2)
    assert missed() == ([501], [501, 500])  # the flag names the newest; none is forgotten
    fake.messages += post_rows(502, "CoolChief", {"BoldBeta": "to", "AceAlpha": "bcc"}, "[demo] please send #501 again", "x", -.3)
    assert missed() == ([501], [501, 500])  # another's word is not the post
    fake.messages += post_rows(503, "BoldBeta", everyone, "[demo] @AceAlpha again: #501", "its gist", -.4)
    assert missed() == ([500], [500])
    fake.messages += post_rows(504, "BoldBeta", some, "[demo] @CoolChief again: #500", "x", -.5)  # it missed the same one again
    assert missed() == ([504], [504, 500])
    text = board(env, "rounds", "demo", "--from", "CoolChief").stdout  # the last look at them: it goes through them all
    for number in (500, 504):
        assert "#%d did not reach AceAlpha" % number in text and 'with "again: #%d" in the subject' % number in text
    (work / ".orrery-board" / "demo" / "rounds.json").unlink()
    fake.messages += post_rows(505, "BoldBeta", everyone, "[demo] @AceAlpha again: #500", "x", -.6)
    assert missed() == ([], [])


def test_a_post_that_missed_only_the_coordinator_is_read_and_does_not_go_out_again(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.rows["BoldBeta"].update(running=True, act_state="work")  # in a turn: reading does not wait for it
    fake.messages = (post_rows(500, "BoldBeta", {"AceAlpha": "to"}, "[demo] @AceAlpha a", "x", -.1)
                     + post_rows(501, "BoldBeta", {"CoolChief": "to"}, "[demo] @CoolChief b", "x", -.2)
                     + post_rows(502, "AceAlpha", {"BoldBeta": "to"}, "[demo] @BoldBeta c", "x", -.3))
    missed = lambda: {who: [post["id"] for post in row["missed_posts"]] for who, row in status_rows(env).items() if row["missed_posts"]}
    assert missed() == {"BoldBeta": [501, 500], "AceAlpha": [502]}
    items = {item["key"]: item for item in json.loads(board(env, "rounds", "demo", "--json", "--from", "CoolChief").stdout)["items"]}
    for who, number in (("BoldBeta", 500), ("AceAlpha", 502)):
        item = items["%s:post_missed:%d" % (who, number)]
        assert item["kind"] == "read" and item["command"] == "orrery-board posts demo --id %d" % number and "arrow" not in item
        assert "#%d by %s did not reach you" % (number, who) in item["action"]
    assert "send it to them again (members --to AceAlpha)" in items["BoldBeta:post_missed:501"]["action"]
    (work / ".orrery-board" / "demo" / "rounds.json").unlink()
    looked = json.loads(board(env, "rounds", "demo", "--json", "--from", "owner").stdout)["items"]  # the owner goes round
    item, = [item for item in looked if item["key"] == "BoldBeta:post_missed:500"]
    assert item["kind"] == "wake" and "--from owner --to CoolChief --subject '@CoolChief #500 by BoldBeta did not reach you" in item["command"]
    (work / ".orrery-board" / "demo" / "rounds.json").unlink()  # that round was the last look at them
    chief = ("--from", "CoolChief")
    assert "#500 needs nothing more from BoldBeta" in board(env, "rounds", "demo", "--ack", "BoldBeta", "500", *chief).stdout
    assert missed() == {"BoldBeta": [501], "AceAlpha": [502]}
    fake.messages += post_rows(503, "BoldBeta", {"CoolChief": "to"}, "[demo] @CoolChief d", "x", -.4)
    for wrong in (("BoldBeta",), ("BoldBeta", "501", "x")):
        assert "a post number, or several" in board(env, "rounds", "demo", "--ack", *wrong, *chief, check=False).stderr
    assert missed() == {"BoldBeta": [503, 501], "AceAlpha": [502]}
    # Several in one go, those that missed another member too; 502 is not that one's post, so nothing changes for it.
    assert "#501, #503, #502 need nothing more from BoldBeta" in board(env, "rounds", "demo", "--ack", "BoldBeta", "501", "#503", "502", *chief).stdout
    assert missed() == {"AceAlpha": [502]}


def test_a_member_hears_of_its_posts_that_missed_someone_as_it_makes_the_next_one(env, tmp_path):
    work, fake = team(env, tmp_path)
    fake.topic_api = True
    body = tmp_path / "body.txt"
    body.write_text("the gist, BoldBeta and CoolChief")

    def note(subject="@CoolChief next", sender="AceAlpha", to="CoolChief"):
        done = board(env, "members", "demo", "--from", sender, "--to", to, "--subject", subject, "--body-file", str(body))
        assert json.loads(done.stdout)["to"] == [to]  # the post itself is made as ever
        return [line for line in done.stderr.splitlines() if "no copy went" in line]
    before = {path.name: path.read_bytes() for path in (work / ".orrery-board" / "demo").iterdir() if path.is_file()}
    assert note() == []
    fake.messages = (post_rows(499, "AceAlpha", {"BoldBeta": "to"}, "[demo] @BoldBeta c", "x", -.05)  # the coordinator can read it
                     + post_rows(500, "AceAlpha", {"CoolChief": "to"}, "[demo] @CoolChief a", "x", -.1)
                     + post_rows(501, "AceAlpha", {"CoolChief": "to"}, "[demo] @CoolChief b", "x", -.2))
    line, = note()
    assert "your #501 missed BoldBeta; your #500 missed BoldBeta." in line and '"again: #501 #500"' in line
    line, = note("@BoldBeta again: #500", to="BoldBeta")  # this one sends it again
    assert "your #501 missed BoldBeta." in line and "#500" not in line
    assert note("@CoolChief again: #500, #501") == [] == note(sender="BoldBeta")  # another member's are not its own
    fake.messages += post_rows(502, "AceAlpha", {"CoolChief": "to", "BoldBeta": "to"}, "[demo] again: #500, #501", "x", -.3)
    assert note() == []
    assert before == {path.name: path.read_bytes() for path in (work / ".orrery-board" / "demo").iterdir() if path.is_file()}
    fake.messages = fake.messages[:2]
    assert note() and "no copy went" not in board(env, "members", "demo", "--from", "AceAlpha", "--to", "CoolChief").stderr
    assert [post["id"] for post in status_rows(env)["AceAlpha"]["missed_posts"]] == [500, 499]
    board(env, "set", "demo", "BoldBeta", "--desired", "left")  # members would send it nothing
    assert note() == [] and [post["id"] for post in status_rows(env)["AceAlpha"]["missed_posts"]] == [499]


# ── what the watcher was still missing (2026-12-22): a run's end told at once, and work that lies still ──

def test_a_run_that_ended_while_its_member_rested_counts_at_once(tmp_path, monkeypatch):
    cli, log, now = cli_module(), tmp_path / "run.log", time.time()
    log.write_text("step 9\nALL_DONE exit=0\n")
    monkeypatch.setattr(cli, "run_alive", lambda run: False if run.get("pid") else None)

    def codes(rested, written=now - 40, **run):
        os.utime(log, (written, written))
        return [flag["code"] for flag in cli.one_run_flags(dict({"running": "x", "log": str(log)}, **run), now, rested)]
    assert codes(None, pid=7) == codes(now - 20, pid=7) == ["run_just_ended"]  # at work, or active since: likely checking it
    assert codes(now - 60, pid=7) == ["run_ended"]
    assert codes(None) == codes(now - 20) == [] and codes(now - 60) == ["run_exited"]
    assert codes(now - 60, written=now - 10) == []  # not before the log has stood for half a minute
    log.write_text("step 9\n")
    assert codes(now - 60) == []


def test_when_a_run_ended_and_how_sure_that_is(tmp_path, monkeypatch):
    cli, log, now = cli_module(), tmp_path / "run.log", int(time.time())  # the roster keeps whole seconds
    alive = []
    monkeypatch.setattr(cli, "run_alive", lambda run: alive[0] if run.get("pid") else None)

    def end(line, ago, **run):
        log.write_text(line + "\n")
        os.utime(log, (now - ago, now - ago))
        found = cli.run_end(dict({"log": str(log), "running_since": cli.iso_time(now - 5000)}, **run), now)
        return found and tuple(round(now - when) for when in found)
    alive[:] = [False]
    assert end("ALL_DONE exit=1", 40, pid=7) == end("ALL_DONE exit=0", 40) == (40, 40)
    # A stage may end with an exit code too: without a process, five minutes say that nothing comes after it.
    assert end("stage 1 exit=0", 48) is None and end("stage 1 exit=0", 310) == (310, 310) and end("step 9", 9000) is None
    # A process that went without a word ended after the last of them, and before it was found gone.
    assert end("step 19", 1500, pid=7) == (1500, 0)
    assert end("step 19", 1500, pid=7, end_logged=cli.iso_time(now - 300))[1] == pytest.approx(300, abs=1)
    assert end("step 19", 1500, pid=7, end_logged=True) == (1500, 0)  # as noted before the time was kept
    # Nor does the exit code of a stage say when the process went, or how; that of the whole run does.
    assert end("stage 1 exit=0", 1500, pid=7) == (1500, 0)
    flag = lambda line: (end(line, 1500, pid=7), cli.one_run_flags({"running": "x", "log": str(log), "pid": 7, "running_since": cli.iso_time(now - 5000)}, now)[0])[1]
    assert "exit" not in flag("stage 1 exit=0") and flag("stage 1 exit=0")["tail"] == "stage 1 exit=0" and flag("ALL_DONE exit=3")["exit"] == 3
    assert [now - when for when in cli.run_end({"pid": 7, "running_since": cli.iso_time(now - 5000)}, now)] == pytest.approx([5000, 0], abs=1)
    # What an earlier run left in the log says nothing of this one.
    assert end("ALL_DONE exit=0", 6000) is None and end("ALL_DONE exit=0", 6000, pid=7) == (5000, 0)
    run = {"running": "x", "log": str(log), "running_since": cli.iso_time(now - 1000)}
    end("ALL_DONE exit=0", 1100)
    assert [flag["code"] for flag in cli.one_run_flags(run, now, now - 4000)] == ["run_maybe_ended"]
    assert cli.one_run_flags(dict(run, running_since=cli.iso_time(now - 100)), now, now - 4000) == []
    assert cli.one_run_flags(dict(run, pid=7), now)[0].get("exit") is None
    alive[:] = [True]
    assert end("ALL_DONE exit=0", 40, pid=7) is None
    assert cli.run_end({}, now) is None


def test_a_post_tells_of_a_runs_end_only_when_it_came_after_it(tmp_path, monkeypatch):
    cli, log, now = cli_module(), tmp_path / "run.log", time.time()
    monkeypatch.setattr(cli, "run_alive", lambda run: False)
    record = {"desired": "active", "running": "x", "log": str(log), "pid": 7, "running_since": cli.iso_time(now - 5000)}

    def posted(ago, line="ALL_DONE exit=0", written=1000):
        log.write_text(line + "\n")
        os.utime(log, (now - written, now - written))
        flags = cli.member_warnings("AceAlpha", record, live("AceAlpha", last_active=now - 1500), now, {"tasks": []},
                                    last_post={"id": 900, "ts_unix": now - ago})
        assert "ended" not in flags[0] and "since" not in flags[0]
        return [(flag["code"], flag.get("posted")) for flag in flags]
    assert posted(4000) == [("run_ended", None)]  # "started it" says nothing of how it went
    assert posted(500) == posted(500, "ALL_DONE exit=1") == [("run_ended", 900)]
    assert posted(500, "step 41 of 42") == [("run_ended", 900)] and posted(1500, "step 41 of 42") == [("run_ended", None)]
    monkeypatch.setattr(cli, "run_alive", lambda run: True)  # it goes on, and is quiet: the post may say why
    assert posted(4000, "step 1", 3000) == posted(500, "step 1", 3000) == [("log_quiet", 900)]
    assert posted(6000, "step 1", 3000) == [("log_quiet", None)]


def test_the_writer_of_a_post_after_its_runs_end_is_asked_what_it_told(tmp_path):
    cli = cli_module()
    cli.board_dir = lambda name: tmp_path / ".orrery-board" / name
    row = lambda **flag: [{"agent": "AceAlpha", "flags": [dict({"code": "run_exited", "exit": 0, "minutes": 9, "run": "fit"}, **flag)]}]
    ask = lambda **flag: cli.round_items("demo", "CoolChief", {"members": {}}, row(**flag), [], set())[0]
    assert ask(posted=900)["action"] == "your run fit ended, and your post #900 may have told how it went: if it did, clear it " \
        "(set --run fit --running ''); if not, check the result and post it"
    assert "your run fit ended with exit 3, and your post #900" in ask(posted=900, exit=3)["action"]
    assert "it posted #900 since the run began: read that first" in ask(posted=900)["arrow"]
    assert "arrow" not in ask() and "ended with exit 3: check what failed" in ask(exit=3)["action"]


def test_which_open_tasks_somebody_could_go_on_with(tmp_path):
    cli, now = cli_module(), time.time()
    later, past = cli.iso_time(now + 600), cli.iso_time(now - 600)
    plan = {"tasks": [{"id": "a", "status": "done"}, {"id": "b", "status": "dropped"}, {"id": "c", "after": ["a", "b", "gone"]},
                      {"id": "d", "after": ["a", "c"]}, {"id": "e", "status": "working", "after": ["d"]}, {"id": "f", "needs": "owner"},
                      {"id": "g", "status": "waiting", "eta": later}, {"id": "h", "status": "waiting", "eta": past},
                      {"id": "i", "status": "waiting"}, {"id": "j", "status": "working", "eta": later}, {"id": "k", "status": "blocked"}]}
    assert [task["id"] for task in cli.open_work(plan, now)] == ["c", "e", "h", "i", "j", "k"]


def resting_team(cli, folder, monkeypatch, now):
    """A board whose three members have rested for a while, with a task marked working; look() asks whether it lies still."""
    monkeypatch.delenv("AGENT_NAME", raising=False)
    (folder / "rounds.json").write_text(json.dumps({"every": 30}))
    history = folder / "plan-history.jsonl"
    history.write_text("{}\n")
    os.utime(history, (now - 9000, now - 9000))
    team = SimpleNamespace(history=history, board={"coordinator": "CoolChief"},
                           plan={"tasks": [{"id": "t1", "owner": "AceAlpha", "status": "working"}, {"id": "t2", "status": "done"}]},
                           members={"members": {who: {"desired": "active"} for who in ("CoolChief", "AceAlpha", "BoldBeta")}},
                           rows={who: live(who, last_active=now - ago) for who, ago in (("CoolChief", 700), ("AceAlpha", 1500), ("BoldBeta", 1200))})
    team.look = lambda at=now: cli.standstill(folder, team.board, team.members, team.plan, team.rows, at)
    return team


def conversation(path, *lines, touched=None):
    """A conversation's record: (kind, seconds since the epoch or None, more fields), as Claude Code and Codex write them. ``touched``: the file's own time."""
    stamp = lambda at: datetime.datetime.fromtimestamp(at, datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    with open(path, "a", encoding="utf-8") as handle:
        for kind, at, more in lines:
            handle.write(json.dumps(dict({"type": kind}, **({"timestamp": stamp(at)} if at else {}), **more)) + "\n")
    if touched:
        os.utime(path, (touched, touched))
    return str(path)


def test_an_agent_rests_since_the_end_of_its_last_turn(tmp_path, monkeypatch):
    """Claude Code gives the record of an agent at rest a new file time every hour (seen 12-23), and the dashboard, which goes
    by that, says the agent was active just now: work that lay still was never told, and a standstill again and again."""
    cli, now = cli_module(), 1798000000
    claude = conversation(tmp_path / "claude.jsonl", ("user", now - 7300, {}), ("assistant", now - 7260, {}),
                          ("system", now - 7250, {"subtype": "turn_duration"}), ("queue-operation", now - 7000, {"operation": "enqueue"}),
                          ("system", now - 7000, {"subtype": "away_summary"}), ("system", now - 40, {"subtype": "compact_boundary"}),
                          ("last-prompt", None, {}), ("mode", None, {"mode": "normal"}), touched=now - 5)
    codex = conversation(tmp_path / "codex.jsonl", ("event_msg", now - 900, {"payload": {"type": "task_started"}}),
                         ("response_item", now - 800, {"payload": {"type": "message"}}), ("event_msg", now - 790, {"payload": {"type": "task_complete"}}),
                         ("event_msg", now - 30, {"payload": {"type": "thread_settings_applied"}}), touched=now - 5)
    row = lambda path=claude, kind="claude", **more: live("Ace", **dict(dict(harness_kind=kind, transcript_path=path, last_active=now - 5), **more))
    since = lambda item: cli.by_its_turns(item)["last_active"]
    assert since(row()) == cli.resting_since(cli.by_its_turns(row())) == now - 7250
    assert since(row(act_state="stalled")) == since(row(act_state="ask")) == now - 7250 and since(row(codex, "codex")) == now - 790
    # dsh writes its record in a turn only: the file's time is the end of the last one (vvc 12-26: somebody looked at seven
    # terminals, and the dashboard said that all seven were active then).
    dsh = conversation(tmp_path / "session.jsonl.zstd", touched=now - 7200)
    assert since(row(dsh, "dsh")) == now - 7200 and cli.by_its_turns(row(dsh, "dsh"))["by_turns"] and "by_turns" not in cli.by_its_turns(row(dsh, "hermes"))
    seen = row(observation={"state": "observed"}, history_binding="bound")
    assert since(seen) == now - 7250 and seen["last_active"] == now - 5  # the dashboard's own row is left as it came
    for other in (row(act_state="work"), row(act_state=None), row(running=False), row(kind="dsh"), row(kind=None),
                  row(None), row(str(tmp_path / "gone.jsonl")), row(observation={"state": "unknown"}), row(history_binding="unbound"),
                  row(str(tmp_path))):
        assert since(other) == now - 5, other
    assert since(row(last_active=now - 9000)) == now - 9000 and since(row(last_active=None)) is None
    # Only a record that has grown is read again: a new time alone says nothing.
    with monkeypatch.context() as change:
        os.utime(claude, (now, now))
        change.setattr(cli, "open", lambda *a, **k: pytest.fail("read again"), raising=False)
        assert since(row()) == now - 7250
    conversation(claude, ("user", now - 60, {}), ("assistant", now - 50, {"text": "x" * 70000}), ("attachment", now - 49, {"text": "y" * 600000}))
    assert since(row()) == now - 50  # found behind long lines, the first of a part being cut off
    empty = conversation(tmp_path / "new.jsonl", ("mode", None, {}))
    (tmp_path / "odd.jsonl").write_bytes(b'\xff\xfe\n[1]\n{"type": "assistant", "timestamp": 5}\n{"type": "assistant"}\n{half')
    assert since(row(empty)) == since(row(str(tmp_path / "odd.jsonl"))) == now - 5


def test_work_that_lies_still_is_told_though_the_records_file_times_move(env, tmp_path):
    work, fake = team(env, tmp_path)
    chief, now, folder = ("--from", "CoolChief"), time.time(), work / ".orrery-board" / "demo"
    board(env, "plan", "demo", "task", "fit", "--title", "the fit", "--owner", "AceAlpha", "--status", "working", *chief)
    board(env, "rounds", "demo", "--start", *chief)
    for name in ("plan.json", "members.json"):
        text = (folder / name).read_text()
        (folder / name).write_text(re.sub(r'("updated_at": )"[^"]*"', r'\1"2026-01-01T00:00:00+09:00"', text))
    os.utime(folder / "plan-history.jsonl", (now - 7300, now - 7300))
    for row in fake.rows.values():
        record = conversation(tmp_path / (row["name"] + ".jsonl"), ("assistant", now - 7300, {}), touched=now - 20)
        row.update(harness_kind="claude", transcript_path=record, last_active=int(now) - 20, observation={"state": "observed"})
    found = {item["code"]: item for item in json.loads(board(env, "rounds", "demo", "--json", *chief).stdout)["items"]}
    assert {"standstill", "idle_work"} <= set(found) and found["idle_work"]["at"] == int(now - 7300)
    assert status_rows(env)["AceAlpha"]["flags"]


def test_what_was_taken_up_in_a_sandbox_is_left_in_the_boards_folder(env, tmp_path, monkeypatch):
    work, _ = team(env, tmp_path)
    cli, folder = cli_module(), work / ".orrery-board" / "demo"
    assert cli.taken_left(folder) == {}
    cli.leave_taken(folder, "bw-1", "AceAlpha")
    notes = cli.taken_left(folder)
    assert notes["bw-1"]["by"] == "AceAlpha" and abs(cli.epoch(notes["bw-1"]["at"]) - time.time()) < 60
    assert "taken.json" in (folder / ".gitignore").read_text().splitlines()  # this machine's, not the project's
    for number in range(2, 60):
        cli.leave_taken(folder, "bw-%d" % number, "BoldBeta")
    # None is pushed out, as each was said to be left (O15 of the overall review, 12-24: the 51st pushed the first out).
    assert list(cli.taken_left(folder)) == ["bw-%d" % number for number in range(1, 60)]
    monkeypatch.setattr(cli, "TAKEN_ROOM", 59)  # no watcher to file them: not without end, and the one past it is refused
    with pytest.raises(OSError):
        cli.leave_taken(folder, "bw-99", "BoldBeta")
    cli.leave_taken(folder, "bw-59", "BoldBeta")  # one there already may be said again
    assert len(cli.taken_left(folder)) == 59 and "bw-99" not in cli.taken_left(folder)
    monkeypatch.setattr(cli, "TAKEN_ROOM", 500)
    notes = cli.taken_left(folder)
    cli.leave_taken(folder, "bw-60", "AceAlpha")  # taken up while the others were being filed
    cli.taken_filed(folder, dict(notes, **{"bw-11": {"by": "AceAlpha", "at": "earlier"}}))
    assert list(cli.taken_left(folder)) == ["bw-11", "bw-60"]
    cli.taken_filed(folder, cli.taken_left(folder))
    assert not (folder / "taken.json").exists()
    (folder / "taken.json").write_text("[1")
    assert cli.taken_left(folder) == {}


def test_small_matters_are_said_only_as_far_as_their_notes_can_be_kept_and_none_is_pushed_out(env, tmp_path):
    """O15 of the overall review (12-24): 51 small matters said at once were said again by the next two commands (51, 1,
    1), as only the newest 50 notes of each kind were kept; and notices taken up in a sandbox were pushed out by later
    ones though each had been said to be left. A note is never pushed out now; what there is no room to note is not said."""
    work, _fake = watched_team(env, tmp_path)
    first, one = watcher_event("BoldBeta:status_mismatch", "status_mismatch", "detected", agent="BoldBeta", route="coordinator",
                               stamp=5.5, action="put BoldBeta's line and the plan in agreement")
    second, two = watcher_event("BoldBeta:eta_passed:t2", "eta_passed", "detected", agent="BoldBeta", route="coordinator",
                                stamp=6, id="fedcba9876543210", action="ask BoldBeta when t2 will be done")
    notes, chief = work / ".orrery-board" / "demo" / "taken.json", dict(env, AGENT_NAME="CoolChief")
    others = {"bw-%016x" % number: {"by": "AceAlpha", "at": "2026-12-25T10:00:00+09:00"} for number in range(499)}
    notes.write_text(json.dumps(others))  # taken up in sandboxes, and not yet filed by the watcher: room for one more
    watcher_state(env, "active", events={first: one, second: two}, waiting={"CoolChief": [first, second]})
    said = board(chief, "status", "demo").stderr
    assert said.count("\n  - ") == 1 and "status_mismatch" in said and "eta_passed" not in said
    left = json.loads(notes.read_text())
    assert len(left) == 500 and set(others) < set(left) and "said:" + one["id"] in left
    assert "small matters" not in board(chief, "status", "demo").stderr  # no room: nothing said, so nothing said twice
    notes.write_text(json.dumps({"said:" + one["id"]: left["said:" + one["id"]]}))  # the watcher filed the others
    again = board(chief, "status", "demo").stderr
    assert "eta_passed" in again and "status_mismatch" not in again


def test_an_antigravity_member_draws_on_the_limit_of_its_models_family_only():
    """Antigravity keeps one usage limit for Claude and GPT models (3p) and another for Gemini (point 15 of the review plan,
    12-25): a member's own limits took both, so a Gemini member was held till the other family's reset."""
    b = cli_module()
    data = {"providers": [{"provider": "antigravity", "buckets": [
        {"id": "3p-weekly", "remaining_percent": 0, "resets_at": 2e9, "value_status": "current"},
        {"id": "gemini-weekly", "remaining_percent": 40, "resets_at": 2.1e9, "value_status": "current"}]}]}
    ids = lambda item: [bucket["id"] for bucket in b.own_limits(item, data)[1]]
    assert ids({"program": "antigravity", "model": "gemini-3.5-pro"}) == ["gemini-weekly"]
    assert ids({"program": "antigravity", "model": "claude-opus-5-5"}) == ["3p-weekly"]
    assert ids({"program": "antigravity"}) == ["3p-weekly", "gemini-weekly"]  # its model not known: every one
    stopped = {"program": "antigravity", "model": "gemini-3.5-pro", "act_state": "stalled", "stall_reason_code": "usage_limit"}
    assert b.limit_until(stopped, data, now=1.9e9) is None  # its own has room: no reset of another's holds it
    assert b.limit_until(dict(stopped, model="gpt-6.1"), data, now=1.9e9) == 2e9


def test_a_team_that_lies_still_is_told_from_one_that_works_or_waits(tmp_path, monkeypatch):
    cli, now = cli_module(), time.time()
    team = resting_team(cli, tmp_path, monkeypatch, now)
    look, rows, members, history = team.look, team.rows, team.members, team.history
    found = look()
    assert found["still"] and found["held"] and (found["minutes"], found["open"]) == (11, 1)
    assert (found["since"], found["moved"]) == (rows["CoolChief"]["last_active"], rows["BoldBeta"]["last_active"])
    assert found["tasks"] == [{"id": "t1", "owner": "AceAlpha", "status": "working"}]
    with monkeypatch.context() as change:  # the coordinator looks at it: the same standstill, not over by that alone
        change.setitem(rows, "CoolChief", live("CoolChief", act_state="work", last_active=now))
        assert (look()["still"], look()["held"], look()["moved"]) == (False, True, found["moved"])
        change.setenv("AGENT_NAME", "CoolChief")  # it goes round: it works because it asks
        assert look()["still"] and look()["since"] == rows["BoldBeta"]["last_active"]
    for who, state in (("BoldBeta", "work"), ("CoolChief", "wait")):
        with monkeypatch.context() as change:
            change.setitem(rows, who, live(who, act_state=state, last_active=now - 60))
            assert not look()["still"] and look()["held"] == (who == "CoolChief")
            change.setenv("AGENT_NAME", "BoldBeta")  # a member that asks is at work all the same
            assert not look()["still"]
    with monkeypatch.context() as change:  # one at a question or a limit does not work either; its own mark tells the owner
        change.setitem(rows, "AceAlpha", live("AceAlpha", act_state="ask", last_active=now - 1500))
        assert look()["still"]
    os.utime(history, (now - 30, now - 30))  # the plan has just changed (the owner's page, say): somebody may go on by it
    assert not look()["still"] and look()["held"]
    os.utime(history, (now - 650, now - 650))  # and nobody did: another standstill
    assert look()["still"] and look()["moved"] == look()["since"] == pytest.approx(now - 650, abs=1)
    os.utime(history, (now - 9000, now - 9000))
    with monkeypatch.context() as patch:  # a member that is paused or stopped is not waited for
        patch.setitem(rows, "BoldBeta", dict(rows["BoldBeta"], running=False, last_active=now))
        assert look()["still"] and look()["moved"] == rows["AceAlpha"]["last_active"]
        members["members"]["BoldBeta"]["desired"] = "paused"
        assert look()["still"]
        members["members"]["BoldBeta"]["desired"] = "active"
    # What cannot be told now is not said to be a standstill, nor to be over; one that is at work settles it.
    for change in ({"act_state": None}, {"running": None}, {"last_active": None}, None):  # None: not one of this Mail's rows
        with monkeypatch.context() as patch:
            patch.setitem(rows, "BoldBeta", dict(rows["BoldBeta"], **change)) if change else patch.delitem(rows, "BoldBeta")
            assert look()["still"] is None and look()["held"], change
            patch.setitem(rows, "AceAlpha", live("AceAlpha", act_state="work", last_active=now))
            assert look()["still"] is False and not look()["held"], change
    team.plan["tasks"][0]["needs"] = "owner"
    assert look() is None
    del team.plan["tasks"][0]["needs"]
    for quiet in ({"every": 30, "stopped": True}, {}):  # nobody is meant to keep this board going
        (tmp_path / "rounds.json").write_text(json.dumps(quiet))
        assert look() is None
    for mode, on in (("off", False), ("shadow", True), ("active", True)):  # but for a watcher, whether or not rounds were ever set
        (tmp_path / "watcher.json").write_text(json.dumps({"mode": mode}))
        assert bool(look()) == on
    (tmp_path / "rounds.json").write_text(json.dumps({"stopped": True}))
    assert look() is None
    (tmp_path / "rounds.json").write_text(json.dumps({"every": 30}))
    asked = lambda live=rows, **board: cli.standstill(tmp_path, dict(team.board, **board), members, team.plan, live, now)
    assert asked(closed={})["still"] and asked(closed={"at": "x"}) is None and asked(live=None) is None


def test_a_standstill_counts_from_the_last_thing_that_came_of_the_work(tmp_path, monkeypatch):
    cli, now = cli_module(), time.time()
    team = resting_team(cli, tmp_path, monkeypatch, now)
    look, ace, log = team.look, team.members["members"]["AceAlpha"], tmp_path / "run.log"
    log.write_text("step 1\n")
    os.utime(log, (now - 60, now - 60))
    ace.update(running="x", log=str(log))
    assert look() is None  # a run goes on
    log.write_text("ALL_DONE exit=0\n")
    os.utime(log, (now - 900, now - 900))
    assert look()["still"] and look()["moved"] == pytest.approx(now - 900, abs=1)
    os.utime(log, (now - 60, now - 60))  # it has only just ended: the run's own mark comes first
    assert not look()["still"]
    # Taken off the roster by somebody else, it ended all the same: the history knows.
    del ace["running"]
    ended = lambda **run: (tmp_path / "runs.jsonl").write_text("not json\n" + json.dumps(dict({"agent": "AceAlpha", "how": "cleared"}, **run)) + "\n")
    ended(ended=cli.iso_time(now - 60), at=cli.iso_time(now - 20), exit=0)
    assert not look()["still"] and look()["since"] == pytest.approx(now - 60, abs=1)
    ended(ended=cli.iso_time(now - 5000), at=cli.iso_time(now - 20), exit=0)  # an old one that is cleared now is no news
    assert look()["still"]
    for how in ("gone", "cleared"):  # its log broke off then: it may have gone on until it was found gone, or taken off
        ended(how=how, ended=cli.iso_time(now - 5000), at=cli.iso_time(now - 20))
        assert not look()["still"]
    (tmp_path / "runs.jsonl").unlink()
    # A process without a log ended when a round first found it gone, however often one looks.
    monkeypatch.setattr(cli, "run_alive", lambda run: False)
    ace.update(running="x", pid=7, running_since=cli.iso_time(now - 7000), end_logged=cli.iso_time(now - 1800))
    del ace["log"]
    assert look()["still"] and not look(now - 1300)["still"]
    for key in ("running", "pid", "running_since", "end_logged"):
        del ace[key]
    # A coordinator that has the board to itself hears in its own round that nothing has come of the work.
    with monkeypatch.context() as change:
        for who in ("AceAlpha", "BoldBeta"):
            change.setitem(team.members["members"][who], "desired", "paused")
        change.setenv("AGENT_NAME", "CoolChief")
        assert look()["since"] == team.rows["CoolChief"]["last_active"]  # not at work: it does not go round just now
        change.setitem(team.rows, "CoolChief", live("CoolChief", act_state="work", last_active=now))
        assert look()["still"] and look()["since"] == pytest.approx(now - 9000, abs=1)
        os.utime(team.history, (now - 60, now - 60))
        assert not look()["still"]
        os.utime(team.history, (now - 9000, now - 9000))
    # A wait that was put down with its time is over once that is past, not since the team went to rest.
    team.plan["tasks"][0].update(status="waiting", eta=cli.iso_time(now + 60))
    assert look() is None and look(now + 70)["still"] is False and look(now + 670)["still"]


def test_a_run_nobody_can_follow_does_not_keep_a_team_from_lying_still(tmp_path, monkeypatch):
    cli, now = cli_module(), time.time()
    team = resting_team(cli, tmp_path, monkeypatch, now)
    log = tmp_path / "run.log"
    log.write_text("step 1\n")
    run = lambda who, **fields: team.members["members"].update({who: dict({"desired": "active", "running": "x",
                                                                           "running_since": cli.iso_time(now - 9000)}, **fields)})
    os.utime(log, (now - 7200, now - 7200))
    run("BoldBeta", desired="paused", log=str(log))  # paused, and its run has not said a word for two hours
    assert look_still(team) and cli.runs_known(tmp_path, team.members, now)[0] == []
    run("BoldBeta", desired="paused", log=str(log), log_every=180)  # as it said it would
    assert team.look() is None
    run("BoldBeta", log=str(log))  # an active member's quiet log has a flag of its own
    assert team.look() is None and cli.runs_known(tmp_path, team.members, now)[0] == [("BoldBeta", None)]
    run("BoldBeta")  # neither a process nor a log: nothing will ever tell that it is over
    assert look_still(team)
    run("BoldBeta", running_since=cli.iso_time(now - 600))
    assert team.look() is None


def look_still(team):
    return bool((team.look() or {}).get("still"))


def test_a_members_own_work_that_lies_still():
    cli, now = cli_module(), time.time()
    at = lambda minutes: cli.iso_time(now - minutes * 60)
    plan = {"tasks": [{"id": "old", "status": "done", "updated_at": at(50)}, {"id": "next", "owner": "Ace", "after": ["old"], "updated_at": at(300)},
                      {"id": "later", "owner": "Ace", "after": ["next"]}, {"id": "other", "owner": "Bold", "status": "working"}]}

    def lies(rested, going=(), who="Ace", over=(), touched=9000):
        found = cli.work_lying(plan, who, now - rested * 60, now, (going, [(a, t, now - m * 60) for a, t, m in over]), now - touched * 60)
        assert not found or found["at"] == pytest.approx(now - found["minutes"] * 60, abs=60)
        return found and (found["code"], found["task"], found["minutes"])
    assert lies(200) == ("not_begun", "next", 50) and lies(40) == ("not_begun", "next", 40) and lies(29) is None
    assert lies(200, [("Ace", None)]) is None and lies(200, [("Bold", "next")]) is None and lies(200, [("Bold", "other")])
    plan["tasks"][0]["updated_at"] = at(20)
    assert lies(200) is None  # it has been able to begin only since then
    plan["tasks"][0].update(status="dropped", updated_at=at(300))
    assert lies(200) is None  # nothing says yet that it needs nothing of what was dropped: that is the coordinator's
    plan["tasks"][0]["status"] = "done"
    assert lies(61, who="Bold") == ("idle_work", "other", 61) and lies(59, who="Bold") is None
    assert lies(61, [("Ace", "other")], who="Bold") is None  # a run of somebody's is for it
    assert lies(70, who="Bold", touched=1) is None and lies(70, who="Bold", touched=65)  # its line was just changed: the plan may follow
    # It has just been given the task, or a run of its own or for it has just ended.
    assert lies(121, who="Bold", over=[("Bold", None, 1)]) is lies(121, who="Bold", over=[("Ace", "other", 1)]) is None
    assert lies(121, who="Bold", over=[("Ace", "next", 1), ("Ace", "other", 70)]) == ("idle_work", "other", 70)
    plan["tasks"][3]["updated_at"] = at(5)
    assert lies(121, who="Bold") is None
    plan["tasks"][1].update(status="working")
    assert lies(61) == ("idle_work", "next", 61) and lies(45) is None  # with a task in hand, the next one may wait
    plan["tasks"].append({"id": "aside", "owner": "Ace"})
    assert lies(200, [("Bold", "next")]) is None
    plan["tasks"][-1]["status"] = "working"
    assert lies(200, [("Bold", "next")]) == ("idle_work", "aside", 200)  # somebody's run is for that one task alone
    plan["tasks"][1]["needs"] = plan["tasks"][-1]["needs"] = "owner"
    assert lies(200) is None


def test_the_rounds_tell_of_work_that_lies_still(env, tmp_path):
    work, fake = team(env, tmp_path)
    chief, now, folder = ("--from", "CoolChief"), time.time(), work / ".orrery-board" / "demo"
    for row in fake.rows.values():
        row["last_active"] = now - 7300
    items = lambda *who: {item["code"]: item for item in json.loads(board(env, "rounds", "demo", "--json", *(who or chief)).stdout)["items"]}
    board(env, "plan", "demo", "task", "input", "--title", "the input", "--status", "dropped", "--why", "not to be had", *chief)
    board(env, "plan", "demo", "task", "fit", "--title", "the fit", "--owner", "AceAlpha", "--status", "working", *chief)
    board(env, "plan", "demo", "task", "next", "--title", "what comes next", "--after", "input", *chief)
    still = ("standstill", "idle_work")

    def long_ago():
        plan = json.loads((folder / "plan.json").read_text())
        roster = json.loads((folder / "members.json").read_text())
        for line in [*plan["tasks"], *roster["members"].values()]:
            line["updated_at"] = "2026-01-01T00:00:00+09:00"
        (folder / "plan.json").write_text(json.dumps(plan))
        (folder / "members.json").write_text(json.dumps(roster))
        os.utime(folder / "plan-history.jsonl", (now - 7300, now - 7300))
    long_ago()
    assert not set(still) & {flag["code"] for flag in status_rows(env)["AceAlpha"]["flags"]}  # nobody goes round yet
    board(env, "rounds", "demo", "--start", *chief)
    assert json.loads((folder / "rounds.json").read_text())["every"] == 30
    found = items()  # in the very first round
    assert set(still) <= set(found) and found["idle_work"]["agent"] == "AceAlpha" and found["idle_work"]["kind"] == "wake"
    assert found["idle_work"]["at"] == now - 7300
    assert "Can go on now: fit (AceAlpha, working), next (no owner; it waited for input, dropped)." in found["standstill"]["action"]
    assert "nobody has worked" in found["standstill"]["flag"]
    assert "! nobody has worked and nothing has run since" in board(env, "status", "demo").stdout
    assert json.loads(board(env, "status", "demo", "--json").stdout)["standstill"]["still"]
    fake.rows["CoolChief"]["act_state"] = "work"
    assert "standstill" not in items()
    itself = board(dict(env, AGENT_NAME="CoolChief"), "rounds", "demo", "--json", *chief)  # it works because it goes round
    assert "standstill" in {item["code"] for item in json.loads(itself.stdout)["items"]}
    board(env, "plan", "demo", "task", "next", "--status", "dropped", "--why", "nothing to do it with", *chief)
    for change in (("--status", "waiting", "--needs", "owner"), ("--status", "done", "--needs", "")):
        board(env, "plan", "demo", "task", "fit", *change, *chief)
        long_ago()
        assert not set(still) & set(items())


def test_an_earlier_runs_end_in_the_log_is_not_put_down_as_this_ones(env, tmp_path):
    work, _fake = team(env, tmp_path)
    folder, log = work / ".orrery-board" / "demo", tmp_path / "fit.log"
    log.write_text("ALL_DONE exit=9\n")
    os.utime(log, (time.time() - 1100,) * 2)
    board(env, "set", "demo", "AceAlpha", "--running", "the fit again", "--log", str(log))
    assert "exit" not in json.loads(board(env, "runs", "demo", "--json").stdout)["now"][0]
    board(env, "set", "demo", "AceAlpha", "--running", "")
    entry = json.loads((folder / "runs.jsonl").read_text().splitlines()[-1])
    assert "exit" not in entry and "tail" not in entry and codes(status_rows(env)["AceAlpha"]) == []


def test_only_the_last_word_of_a_run_with_a_process_goes_into_the_history(tmp_path, monkeypatch):
    cli, log = cli_module(), tmp_path / "fit.log"
    monkeypatch.setattr(cli, "keep_git_rules", lambda directory: None)
    for pid, line, code in ((7, "stage 1 exit=9", None), (7, "ALL_DONE exit=9", 9), (None, "stage 1 exit=9", 9)):
        log.write_text(line + "\n")
        entry = cli.finished_run("AceAlpha", "", {"running": "x", "log": str(log), "pid": pid, "running_since": cli.iso_time(time.time() - 900)},
                                 "cleared", table={})
        assert entry.get("exit") == code and entry["tail"] == line
        cli.keep_run(tmp_path, entry)
        assert cli.read_runs(tmp_path)[-1].get("exit") == code


def test_a_run_found_gone_keeps_the_time_it_was_found(env, tmp_path):
    work, _fake = team(env, tmp_path)
    path, chief = work / ".orrery-board" / "demo" / "members.json", ("--from", "CoolChief")
    sleeper = subprocess.Popen(["sleep", "60"])
    try:
        board(env, "set", "demo", "AceAlpha", "--running", "the fit", "--pid", str(sleeper.pid))
    finally:
        sleeper.kill()
        sleeper.wait()
    found = lambda: json.loads(path.read_text())["members"]["AceAlpha"].get("end_logged")
    board(env, "rounds", "demo", *chief)
    noted = found()
    assert abs(cli_module().epoch(noted) - time.time()) < 30
    board(env, "rounds", "demo", *chief)
    assert found() == noted
    members = json.loads(path.read_text())
    members["members"]["AceAlpha"]["end_logged"] = True  # as an earlier version noted it, without the time
    path.write_text(json.dumps(members))
    board(env, "rounds", "demo", *chief)
    assert isinstance(found(), str)


def test_whoever_starts_a_run_hears_that_the_watcher_tells_its_end(env, tmp_path):
    work, _fake = watched_team(env, tmp_path)
    log = ("--log", str(tmp_path / "fit.log"))
    start = lambda *how: board(env, "set", "demo", "AceAlpha", "--running", "the fit", *how).stderr
    assert "BoardWatcher" not in start(*log)
    for mode, said in (("shadow", False), ("active", True)):
        watcher_state(env, mode)
        assert ("End your turn; do not wait for the run" in start(*log)) == said
    assert "ALL_DONE exit=0" in start(*log) and "ALL_DONE" not in start("--pid", str(os.getpid()))
    board(env, "set", "demo", "AceAlpha", "--running", "")
    assert "BoardWatcher" not in start()  # neither a process nor a log: nobody could tell
    assert "BoardWatcher" not in board(env, "set", "demo", "AceAlpha", "--running", "").stderr
    record = work / ".orrery-board" / "demo" / "rounds.json"
    record.write_text(json.dumps(dict(json.loads(record.read_text()) if record.exists() else {}, stopped=True)))
    assert "BoardWatcher" not in start(*log)  # it rests


def test_the_reminder_neither_stops_a_post_nor_holds_it_long(tmp_path, monkeypatch, capsys):
    cli = cli_module()
    loaded = tmp_path, {"coordinator": "CoolChief"}, {"members": {}}, {}

    def remind(**mail):
        monkeypatch.setattr(cli, "board_mail", Mock(**mail))
        began = time.monotonic()
        cli.missed_reminder("demo", loaded, "AceAlpha", {"subject": "x", "to": ["BoldBeta"], "bcc": []})
        assert time.monotonic() - began < 2
        return capsys.readouterr().err
    monkeypatch.setitem(cli.VERSION_INFO, "api", 80)
    for fault in (http.client.IncompleteRead(b"x"), urllib.error.URLError("x"), ValueError("x"), KeyError("x")):
        assert remind(side_effect=fault) == ""
    assert "warning: it turned to another Mail. Look over to and bcc" in remind(side_effect=SystemExit("it turned to another Mail"))
    monkeypatch.setattr(cli, "REMINDER_SECONDS", .1)
    assert remind(side_effect=lambda *args, **more: time.sleep(4)) == ""
    for api in (None, 79):  # an older dashboard would have to be asked for every pair of members
        monkeypatch.setitem(cli.VERSION_INFO, "api", api)
        assert remind() == "" and not cli.board_mail.called


def test_since_when_a_roster_line_and_the_plan_have_disagreed():
    cli = cli_module()
    at = lambda minute: "2026-12-22T12:%02d:00+09:00" % minute
    seconds = lambda minute: cli.epoch(at(minute))
    plan = {"tasks": [{"id": "film", "owner": "Ace", "status": "done", "updated_at": at(8)},
                      {"id": "check", "owner": "Bold", "helpers": ["Cool"], "after": ["film"], "status": "todo", "updated_at": at(2)},
                      {"id": "other", "owner": "Dan", "status": "working", "updated_at": at(50)}]}
    assert cli.last_agreed(plan, "Bold", {"updated_at": at(5)}) == seconds(8)  # the task before its own was finished
    assert cli.last_agreed(plan, "Bold", {"updated_at": at(9)}) == seconds(9)  # its own line changed after that
    assert cli.last_agreed(plan, "Cool", {"updated_at": at(1)}) == seconds(8)  # it helps with the same task
    assert cli.last_agreed(plan, "Ace", {"updated_at": at(1)}) == seconds(8)
    assert cli.last_agreed(plan, "Eve", {"updated_at": at(1)}) == seconds(1)  # no task: only its own line
    history = [{"at": at(minute), "edits": [{"id": "check", "before": {"helpers": before}, "after": {"helpers": after}}]}
               for minute, before, after in ((20, [], ["Eve"]), (30, ["Eve"], ["Cool"]), (40, ["Cool"], []))]
    assert cli.last_agreed(plan, "Eve", {"updated_at": at(1)}, history) == seconds(30)  # it was taken off a task it helped with
    assert cli.last_agreed(plan, "Dan", {"updated_at": at(1)}, history + [{"at": at(55), "edits": [
        {"id": "other", "before": {"owner": "Dan"}, "after": {"owner": "Eve"}}, {"id": "gone", "before": None}]}]) == seconds(55)
    assert cli.last_agreed({}, "Eve", {}) == 0 == cli.last_agreed({"tasks": [{"id": "x", "owner": "Eve", "after": ["gone"]}]}, "Eve", {})


def test_a_summary_the_watcher_told_is_not_asked_about_again(env, tmp_path):
    record = tmp_path / "BoldBeta.jsonl"
    work, fake = watched_team(env, tmp_path)
    fake.rows["BoldBeta"].update(harness_kind="dsh", transcript_path=str(record))

    def summary():
        with open(str(record), "a") as handle:
            handle.write(json.dumps({"type": "compaction/end", "seq": 1, "time": time.time() * 1000, "data": {}}) + "\n")
    flagged = lambda: [flag["at"] for flag in status_rows(env)["BoldBeta"]["flags"] if flag["code"] == "compacted"]
    summary()
    board(env, "rounds", "demo", "--every", "30m", "--from", "CoolChief")
    watcher_state(env, "active")
    folder, cli = work / ".orrery-board" / "demo", cli_module()
    found, = flagged()
    now = json.loads((folder / "board.json").read_text())
    before = json.loads((folder / "rounds.json").read_text())
    cli.summaries_told(folder, dict(now, closings=[{}]), {"BoldBeta": found})  # closed and opened again meanwhile
    assert json.loads((folder / "rounds.json").read_text()) == before and flagged()
    cli.summaries_told(folder, now, {"BoldBeta": found})
    assert flagged() == []
    after = json.loads((folder / "rounds.json").read_text())
    assert after == dict(before, compacted={"BoldBeta": found})  # that, and no other mark of a round
    assert "summarized" not in board(env, "rounds", "demo", "--review", "--from", "CoolChief").stdout
    cli.summaries_told(folder, now, {"BoldBeta": found - 50})  # an older one takes nothing back
    assert flagged() == []
    whole, mark = (folder / "rounds.json").read_bytes(), (folder / "watcher.json").read_bytes()
    for unwatched in (False, True):  # a record that cannot be read stays as it is, watched or not
        (folder / "rounds.json").write_bytes(whole[:-9])
        if unwatched:
            (folder / "watcher.json").unlink()
        with pytest.raises(ValueError):
            cli.summaries_told(folder, now, {"BoldBeta": found})
        assert (folder / "rounds.json").read_bytes() == whole[:-9]
    (folder / "rounds.json").write_bytes(whole)
    (folder / "watcher.json").write_bytes(mark)
    time.sleep(.01)
    summary()  # a later one is news again
    assert flagged()[0] > found
    # A look by hand leaves it to the watcher, which tells its own recipients, and asks a member that is none of them.
    other = tmp_path / "AceAlpha.jsonl"
    fake.rows["AceAlpha"].update(harness_kind="dsh", transcript_path=str(other))
    record = other
    summary()
    watcher_state(env, "active", targets={"CoolChief": 3, "BoldBeta": 2})
    text = board(env, "rounds", "demo", "--review", "--from", "CoolChief").stdout
    assert "the watcher tells BoldBeta itself: nothing to do here" in text and "--to BoldBeta" not in text and "--to AceAlpha" in text
    assert flagged() and "compacted" not in codes(status_rows(env)["AceAlpha"])
    # That member's summary taken on already (watcher take), and no look since: it is not asked for a second time.
    time.sleep(.01)
    summary()
    at = [flag["at"] for flag in status_rows(env)["AceAlpha"]["flags"] if flag["code"] == "compacted"][0]
    for stamp, asked in ((at, False), (at - 60, True)):  # a later summary than the one taken on is a new matter
        before = (folder / "rounds.json").read_bytes()
        watcher_state(env, "active", targets={"CoolChief": 3, "BoldBeta": 2}, events=dict([watcher_event(
            "AceAlpha:compacted:%d" % stamp, "compacted", "acknowledged", route="coordinator", stamp=stamp, target="CoolChief",
            ref="bw-" + "1" * 16, mid=4)]))
        text = board(env, "rounds", "demo", "--review", "--from", "CoolChief").stdout
        assert ("--to AceAlpha" in text) is asked and ("taken on with watcher take" in text) is not asked
        assert "compacted" not in codes(status_rows(env)["AceAlpha"])
        (folder / "rounds.json").write_bytes(before)
    # Kept bcc-only, it is not woken by the watcher, which waits: the look asks the coordinator to ask it (review 13).
    board(env, "set", "demo", "BoldBeta", "--wake", "bcc-only")
    kept = board(env, "rounds", "demo", "--review", "--from", "CoolChief").stdout
    assert "the watcher tells BoldBeta itself" not in kept and "--to BoldBeta" in kept


def test_a_look_by_hand_takes_no_summary_back_that_the_watcher_told_meanwhile(env, tmp_path, monkeypatch, capsys):
    work, fake = watched_team(env, tmp_path)
    record = tmp_path / "BoldBeta.jsonl"
    fake.rows["BoldBeta"].update(harness_kind="dsh", transcript_path=str(record))
    record.write_text(json.dumps({"type": "compaction/end", "seq": 1, "time": time.time() * 1000, "data": {}}) + "\n")
    # Told at the time the board reads back from the record, as a watcher tells it (the stamp of its matter): told at the
    # float before the milliseconds, about one time in a hundred the time read back was a hair later, and the summary
    # looked newer than the one told (a test that failed by chance).
    at = json.loads(record.read_text())["time"] / 1000.0
    board(env, "rounds", "demo", "--every", "30m", "--from", "CoolChief")
    watcher_state(env, "active", targets={"CoolChief": 3, "BoldBeta": 2})
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    cli, folder = cli_module(), work / ".orrery-board" / "demo"
    looked = cli.scan_rounds

    def told_meanwhile(*args, **kwargs):
        found = looked(*args, **kwargs)
        cli.summaries_told(folder, json.loads((folder / "board.json").read_text()), {"BoldBeta": at})
        return found
    monkeypatch.setattr(cli, "scan_rounds", told_meanwhile)
    cli.main(["rounds", "demo", "--review", "--from", "CoolChief"])
    assert "the watcher tells BoldBeta itself" in capsys.readouterr().out
    assert json.loads((folder / "rounds.json").read_text())["compacted"]["BoldBeta"] == at
    assert "compacted" not in codes(status_rows(env)["BoldBeta"])


def test_the_page_shows_a_watcher_only_when_it_needs_someone():
    if not shutil.which("node"):
        pytest.skip("node runs the page's own function here")
    page = (ROOT / "viewer" / "index.html").read_text(encoding="utf-8")
    function = re.search(r"\nfunction roundsFact\(.*?\n}\n", page, re.S)[0]
    words = re.findall(r"(watcher\w+): (\"[^\"]*\")", page)
    assert len(words) == 11
    script = "const T = {%s}, esc = (x) => String(x).replace(/</g, '&lt;').replace(/>/g, '&gt;'), icon = () => '', stamp = (ms) => 'at' + ms;\n%s\nconsole.log(JSON.stringify(%s.map((w) => roundsFact({watcher: w, every: 5}).replace(/<[^>]*>/g, ''))));" % (
        ", ".join("%s: %s" % pair for pair in words), function, json.dumps([
            dict(last_ok=2, open=3, pending=0, owner=0, failures=0),  # at work, with matters of the team's own
            dict(last_ok=None, open=0, pending=0, owner=0, failures=0), dict(resting=True, last_ok=2, owner=1),
            dict(attention=True, overdue=True, last_ok=2, failures=3, pending=0, owner=1),
            dict(attention=True, failures=1, last_ok=2), dict(attention=True, pending=2, last_ok=2),
            dict(attention=True, invalid=True, overdue=True), dict(attention=True, switching=True, overdue=True),
            dict(attention=True), dict(attention=True, overdue=True, clock=True, last_ok=2, owner=2),
            dict(attention=True, last_ok=2, unread=3, owner=1)]))
    shown = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert shown == ["", "", ""] + ["Watcher: " + what for what in (
        "stopped, last look at2000 · 1 matter for you", "its last 1 look failed", "2 notices of unknown outcome",
        "its state cannot be read", "left halfway between modes", "needs a look",
        "its times are ahead of this Mac's clock: check the clock · 2 matters for you",
        "3 notices in a row not read by the coordinator · 1 matter for you")]


def test_a_member_hears_once_of_the_small_matters_its_watcher_keeps_for_it(env, tmp_path):
    """Small matters wake nobody by themselves (on one board, 12-23: a coordinator's own summary waited ten hours for a notice
    that never came). Till a notice goes its reader's way, the answer to the reader's own command says them once, and
    leaves a note on the board for the watcher's next look (bin/boardwatcher.py said_here)."""
    work, _fake = watched_team(env, tmp_path)
    filed, event = watcher_event("BoldBeta:status_mismatch", "status_mismatch", "detected", agent="BoldBeta",
                                 route="coordinator", stamp=5.5, action="put BoldBeta's line and the plan in agreement")
    up, late = watcher_event("BoldBeta:eta_passed:t2", "eta_passed", "escalated", agent="BoldBeta", stamp=6, id="fedcba9876543210",
                             mid=8, target="CoolChief", ref="bw-" + "2" * 16, action="ask BoldBeta when t2 will be done")
    said, notes = "said:" + event["id"], work / ".orrery-board" / "demo" / "taken.json"
    chief = dict(env, AGENT_NAME="CoolChief")
    for mode in ("shadow", "off"):  # only an active watcher keeps anything for anyone
        watcher_state(env, mode, events={filed: event}, waiting={"CoolChief": [filed]})
        assert "small matters" not in board(chief, "status", "demo").stderr
    watcher_state(env, "active", events={filed: event, up: late}, waiting={"CoolChief": [filed, up]})
    assert "small matters" not in board(dict(env, AGENT_NAME="BoldBeta"), "status", "demo").stderr  # kept for another
    assert "small matters" not in board(chief, "status", "demo", "--json").stderr  # an answer for a program
    assert not notes.exists()
    first = board(chief, "status", "demo").stderr
    assert "note: small matters the board's watcher kept for you" in first
    assert "  - BoldBeta status_mismatch: put BoldBeta's line and the plan in agreement" in first
    assert "  - BoldBeta eta_passed (t2): ask BoldBeta when t2 will be done" in first  # one that came up from its member too
    left = json.loads(notes.read_text())
    assert list(left) == [said, "said:" + late["id"]] and left[said]["by"] == "CoolChief"
    assert "small matters" not in board(chief, "status", "demo").stderr  # said once
    notes.unlink()
    watcher_state(env, "active", events={filed: dict(event, said={"by": "CoolChief", "at": time.time()})},
                  waiting={"CoolChief": [filed]})
    assert "small matters" not in board(chief, "status", "demo").stderr  # on the watcher's record as said: never again
    # A summary said to the coordinator is one it has taken on, as a notice it took up would be.
    filed, event = watcher_event("BoldBeta:compacted:7", "compacted", "detected", agent="BoldBeta", route="coordinator",
                                 stamp=7, said={"by": "CoolChief", "at": time.time()})
    watcher_state(env, "active", events={filed: event})
    assert json.loads(board(env, "status", "demo", "--json").stdout)["rounds"]["watcher"]["summaries_taken"] == {"BoldBeta": 7}


def test_a_limit_question_carries_the_nearby_providers_reset_into_rounds(env, tmp_path):
    at = time.time() - 300
    reset = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at + 48 * 3600))
    stopped = dict(act_state="stalled", stall_reason_code="usage_limit", stall_at=at, stall_reset=reset, harness_kind="claude")
    _work, fake = team(env, tmp_path, live("CoolChief", **stopped), live("AceAlpha", **stopped),
                       live("BoldBeta", act_state="ask", last_active=at + 50, harness_kind="claude"))
    def items():
        value = board(env, "rounds", "demo", "--json", "--from", "CoolChief")
        return {i["agent"]: i for i in json.loads(value.stdout)["items"] if i["code"] in ("stalled", "on_prompt")}
    flags = items()
    assert flags["BoldBeta"]["code"] == "on_prompt" and flags["BoldBeta"]["limit"]
    assert {flag.get("until") for flag in flags.values()} == {cli_module().limit_reset(stopped)}
    fake.rows["BoldBeta"]["harness_kind"] = "codex"
    other = items()["BoldBeta"]
    assert not other.get("limit") and "until" not in other
    fake.rows["BoldBeta"].update(harness_kind="claude", last_active=at - 3601)
    assert not items()["BoldBeta"].get("limit")


def test_a_member_a_usage_limit_stopped_says_when_it_goes_on(env, tmp_path):
    """vvc, 12-25: dsh quotes no reset, so when the week's limit lets the member go on comes from what is left of OpenCode
    Go's limits. The watcher puts it first on the owner's sticker."""
    week = time.time() + 3 * 86400
    stopped = dict(act_state="stalled", stall_reason_code="usage_limit", stall_reason="the last turn stopped at the usage limit",
                   stall_at=time.time() - 600, provider="opencode-go", harness_kind="dsh")
    _work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha", **stopped),
                       live("BoldBeta", act_state="stalled", stall_reason_code="api_error", stall_reason="an API error", stall_at=time.time() - 600))
    fake.quotas = {"providers": [{"provider": "opencode-go", "status": "ok", "buckets": [
        {"id": "rolling", "remaining_percent": 100.0, "used_percent": 0.0, "resets_at": time.time() + 3600, "value_status": "current"},
        {"id": "weekly", "remaining_percent": 0.0, "used_percent": 100.0, "resets_at": week, "value_status": "current"}]}]}
    rows = status_rows(env)
    [flag] = rows["AceAlpha"]["flags"]
    words = cli_module().flag_text  # the words status and the viewer show
    assert (flag["code"], flag["limit"], round(flag["until"])) == ("stalled", True, round(week)) and "(the limit resets " in words(flag)
    [error] = rows["BoldBeta"]["flags"]
    assert error["code"] == "stalled" and "limit" not in error and "until" not in error
    items = {item["agent"]: item for item in json.loads(board(env, "rounds", "demo", "--from", "CoolChief", "--json").stdout)["items"]}
    assert (items["AceAlpha"]["limit"], round(items["AceAlpha"]["until"])) == (True, round(week)) and "limit" not in items["BoldBeta"]
    fake.quotas = {"providers": []}  # nothing read: that it is a limit is still known, when it ends is not
    [flag] = status_rows(env)["AceAlpha"]["flags"]
    assert flag["limit"] is True and "until" not in flag and "(the limit resets" not in words(flag)
    b = cli_module()
    claude = dict(act_state="stalled", stall_reason_code="usage_limit", stall_reset="2099-12-27 14:00 JST", program="claude-code")
    assert b.limit_until(claude, {"providers": []}) == b.limit_reset(claude)  # the reset its stop quoted comes first
    assert b.limit_until(dict(claude, stall_reset="2020-01-01 09:00 JST"), {"providers": []}) is None  # nor one gone by
    past = {"providers": [{"provider": "opencode-go", "buckets": [{"id": "weekly", "remaining_percent": 0.0, "resets_at": time.time() - 60}]}]}
    assert b.limit_until(stopped, past) is None  # a reset gone by tells nothing of when it goes on


def test_a_post_aimed_at_somebody_with_a_copy_for_the_coordinator_missed_nobody(env, tmp_path):
    """vvc, 12-25: eleven posts such as "B→A: …", each to its addressee with a copy for the coordinator, were each flagged
    as missing the rest of the team, and stayed open."""
    _work, fake = team(env, tmp_path, live("CoolChief"), live("AceAlpha"), live("BoldBeta"), live("CalmDelta"))
    board(env, "add", "demo", "CalmDelta", "--role", "worker", "--no-annotate")
    fake.messages = (post_rows(700, "BoldBeta", {"AceAlpha": "to", "CoolChief": "cc"}, "[demo] B→A: please free slice.rs", "x", -.1)
                     + post_rows(701, "BoldBeta", {"AceAlpha": "to", "CoolChief": "to"}, "[demo] B→A: done", "x", -.2))
    missed = lambda: {who: [post["id"] for post in row["missed_posts"]] for who, row in status_rows(env).items() if row["missed_posts"]}
    assert missed() == {}
    fake.messages += (post_rows(702, "BoldBeta", {"CoolChief": "to"}, "[demo] for the coordinator alone", "x", -.3)  # may be news for all
                      + post_rows(703, "BoldBeta", {"AceAlpha": "to"}, "[demo] @AceAlpha without the coordinator", "x", -.4))
    assert missed() == {"BoldBeta": [703, 702]}
    # Somebody else got it in bcc, as members sends to everybody: it went by an old list, and missed the one who joined later.
    fake.messages += post_rows(704, "BoldBeta", {"CoolChief": "to", "AceAlpha": "bcc"}, "[demo] @CoolChief for everybody", "x", -.5)
    assert missed() == {"BoldBeta": [704, 703, 702]}
    items = {item["key"]: item for item in json.loads(board(env, "rounds", "demo", "--json", "--from", "CoolChief").stdout)["items"]}
    assert "send it to them again (members --to AceAlpha, CalmDelta)" in items["BoldBeta:post_missed:702"]["action"]
    assert "BoldBeta:post_missed:703" in items and not any(key.endswith((":700", ":701")) for key in items)


def test_posts_a_member_left_unanswered_are_one_flag_taken_off_with_one_ack(env, tmp_path):
    """vvc, 12-25: four posts that woke one member raised four matters in 40 minutes, one after each ack of the oldest."""
    _work, fake = team(env, tmp_path)
    fake.messages = (post_rows(9600, "CoolChief", {"BoldBeta": "to", "AceAlpha": "bcc"}, "[demo] @BoldBeta one", "x", 50)
                     + post_rows(9601, "AceAlpha", {"BoldBeta": "to", "CoolChief": "cc"}, "[demo] @BoldBeta two", "y", 40))
    [flag] = [flag for flag in status_rows(env)["BoldBeta"]["flags"] if flag["code"] == "unanswered"]
    assert (flag["id"], flag["ids"]) == (9600, [9600, 9601]) and "1 more post woke it since (#9601)" in cli_module().flag_text(flag)
    [item] = [item for item in json.loads(board(env, "rounds", "demo", "--json", "--from", "CoolChief").stdout)["items"]
              if item["code"] == "unanswered"]
    assert item["key"] == "BoldBeta:unanswered:9600" and item["command"] == "orrery-board posts demo --id 9600 9601"
    assert item["action"].startswith("read #9600, #9601: if BoldBeta still owes any of them an answer")
    assert item["action"].endswith("orrery-board rounds demo --ack BoldBeta 9600 9601")
    board(env, "rounds", "demo", "--ack", "BoldBeta", "9600", "9601", "--from", "CoolChief")
    assert "unanswered" not in codes(status_rows(env)["BoldBeta"])


# ── ORRERY 2026.12.25


def test_a_notice_that_waits_behind_a_question_on_the_screen_has_that_mark_alone(env, tmp_path):
    """Its health names one whose screen shows no input box as well: Enter there would answer the question."""
    _work, fake = team(env, tmp_path)
    fake.health.update(status="yellow", blocked_recipients=["BoldBeta"], stalled_recipients=["BoldBeta"])

    def codes():
        return [flag["code"] for flag in next(row["flags"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]
                                              if row["agent"] == "BoldBeta")]
    for state, marks in (("ask", ["on_prompt"]), ("question", ["on_prompt"]), ("wait", ["mail_blocked"]), ("work", ["mail_blocked"])):
        fake.rows["BoldBeta"]["act_state"] = state
        assert codes() == marks, state


def test_the_notices_orrery_sends_in_a_members_name_are_not_mail_outside_the_board(env, tmp_path):
    _work, fake = team(env, tmp_path)
    own = ["AceAlpha の端末入力欄に未送信の Mail 通知が残っています", "AceAlpha の Mail 通知が端末入力欄に滞留", "AceAlpha の Mail 通知が入力欄に収まらず届いていません",
           "AceAlpha の Mail 通知が届いたか確かめられません", "AceAlpha の端末で入力欄が開かず Mail 通知が届いていません", "AceAlpha の入力欄を確認してください",
           "AceAlpha が利用上限で停止", "AceAlpha が人の操作待ち（approval）", "[launcher] AceAlpha がタスクを始めていません",
           "[launcher] AceAlpha がタスクを始めたか確かめられません", "[launcher] AceAlpha がタスクを始めました（先の知らせの訂正）",
           "[launcher] AceAlpha が報告せずに最初の turn を終えました", "[launcher] AceAlpha の報告が CoolChief に届いていません",
           "[launcher] AceAlpha はまだ最初の応答の途中です", "[launcher] AceAlpha が API のエラーで止まりました"]
    talk = ["AceAlpha: 相談です", "BoldBeta が人の操作待ち（approval）", "[launcher] BoldBeta がタスクを始めていません"]  # not of its sender
    fake.messages = [row for number, subject in enumerate(own + talk, 9600)
                     for row in post_rows(number, "AceAlpha", {"CoolChief": "to"}, subject, "x", 0, topic=None)]
    outside = json.loads(board(env, "status", "demo", "--json").stdout)["outside"]
    assert sorted(item["subject"] for item in outside) == sorted(talk)


def test_the_answer_to_a_members_own_sticker_is_not_what_blocks_its_notices(env, tmp_path):
    _work, fake = team(env, tmp_path)
    fake.health["blocked_recipients"] = ["AceAlpha"]
    fake.messages = post_rows(9910, "AceAlpha", {"AceAlpha": "to"}, "Sticker reply · which-plan", "OK", 5, topic=None)
    flags = next(row["flags"] for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"] if row["agent"] == "AceAlpha")
    assert flags == [{"code": "mail_blocked"}]
