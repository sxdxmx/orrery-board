"""Tests for orrery-board. ORRERY_BOARD_TEST_PYTHON picks the interpreter that runs the command
(the command must also work under macOS /usr/bin/python3, which is 3.9)."""
import datetime
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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
                elif url.path == "/api/mail/topic":
                    fake.topic_calls += 1
                    query = urllib.parse.parse_qs(url.query)
                    before = int(query["before_id"][0]) if "before_id" in query else None
                    self.reply(200, fake.topic(query["topic"][0], int(query["limit"][0]), before))
                elif url.path == "/api/edge-messages" and fake.edge_down:
                    self.reply(503, {"ok": False, "error": "busy"})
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
                "messages": page, "next_before_id": page[-1]["id"] if more else None}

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
    assert sonnet["cost"] == pytest.approx((10 * 2 + 1000 * 4 + 100 * 10 + 1000000 * 0.2 + 1000 * 10) / 1e6)
    assert agents["CoolChief"]["models"]["claude-haiku-5-5 >100K"]["cost"] == pytest.approx(0.1)
    strata = agents["AceAlpha"]["models"]["qwen-test (local)"]
    assert strata["total"] == 655 and strata["cost"] == 0
    assert agents["AceAlpha"]["notes"] == ["turns that ended in an error: 1"]
    assert agents["BoldBeta"]["models"] == {} and agents["BoldBeta"]["notes"][0].startswith("not counted")
    assert agents["OutsideOwl"]["models"]["claude-opus-5-5"]["calls"] == 1  # counted from the board's start
    assert report["total_cost"] == pytest.approx(sonnet["cost"] + 0.1 + 4.0, abs=1e-4) and not report["cost_incomplete"]

    table = board(env, "usage", "demo", "--with", "OutsideOwl").stdout
    assert "qwen-test (local)" in table and "from the board's start" in table and "$4.32" in table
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

    assert run("--uninstall").returncode == 0
    assert not link.exists() and (foreign / "SKILL.md").exists()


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
        assert "it posted #9004 since the run began" in out and "--to AceAlpha" in out and "your run swap has ended" in out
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
    team(env, tmp_path)
    codes = lambda: {row["agent"]: [flag["code"] for flag in row["flags"]]
                     for row in json.loads(board(env, "status", "demo", "--json").stdout)["members"]}
    log = tmp_path / "maps.log"
    log.write_text('step 1\n{"elapsed_s": 459.8}\nALL_DONE\n')
    old = time.time() - 24 * 60
    os.utime(log, (old, old))
    board(env, "set", "demo", "BoldBeta", "--running", "maps", "--log", str(log), "--log-every", "10m")
    assert codes()["BoldBeta"] == ["run_maybe_ended"]  # ALL_DONE is an end word, and the log is past its 10 min
    board(env, "set", "demo", "BoldBeta", "--log-every", "30m")
    assert codes()["BoldBeta"] == []  # within its interval, a stage may have ended, not the run


def test_skill_prints_the_rules_for_agents_without_skills(env):
    rules = board(env, "skill").stdout
    assert rules.startswith("# プロジェクト掲示板") and "一番大事な決まり" in rules and "name: orrery-board" not in rules
    both = board(env, "skill", "--coordinator").stdout
    assert both.index("# プロジェクト掲示板") < both.index("# 窓口役の決まり") and "orrery-board skill" in both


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


def test_version_posts_beyond_the_limit_and_a_refused_ps(env, tmp_path):
    assert board(env, "--version").stdout.strip() == "orrery-board 0.2.0"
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
    ended = flags()["BoldBeta"]
    assert [flag["code"] for flag in ended] == ["run_exited"] and ended[0]["exit"] == 1  # its interval does not matter
    assert "its run log says the run ended with exit 1, 6 min ago" in board(env, "status", "demo").stdout
    rounds = board(env, "rounds", "demo", *chief).stdout
    assert "your run ended with exit 1: check what failed" in rounds and "--to BoldBeta" in rounds
    now = json.loads(board(env, "runs", "demo", "--json").stdout)["now"]
    assert now[0]["exit"] == 1 and "its log says it ended: exit 1, FAILED" in board(env, "runs", "demo").stdout

    # Taken off the roster: the history keeps the code, and the member is flagged until it says something.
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
    assert [(flag["code"], flag["exit"]) for flag in flags()["AceAlpha"]] == [("run_exited", 0)]
    assert "your run has ended (exit 0): check the result, post [done]" in board(env, "rounds", "demo", *chief).stdout

    # A run kept before the history held the code: it is read off the kept last line.
    with open(folder / "runs.jsonl", "a") as handle:
        handle.write(json.dumps({"agent": "AceAlpha", "what": "old", "ended": "2026-12-01T10:00:00+09:00",
                                 "tail": "[queue] job-1 end 2026-12-01T01:00:00Z exit=3", "how": "cleared"}) + "\n")
    history = json.loads(board(env, "runs", "demo", "--json", "--all").stdout)["history"]
    assert next(entry for entry in history if entry["what"] == "old")["exit"] == 3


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
