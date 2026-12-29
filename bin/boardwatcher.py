"""BoardWatcher 0.2, optional ORRERY-Board extension (POSIX Python 3.9+).
Loaded by bin/orrery-board. No LLM. Only our own Mail credential, instance scope.
"""
import plistlib
import argparse
import collections
from copy import deepcopy
from datetime import datetime, timezone
import errno
import fcntl
import hashlib
import hmac
import http.client
import json
import math
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import time

PROGRAM = "orrery-board-watcher"
MODEL = "no-llm"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
AGENT = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,63}")
DIRECT = {"run_ended", "run_exited", "run_failed", "log_missing", "log_quiet",
          "eta_passed", "done_unmarked", "rules_unread", "rules_changed", "compacted", "not_begun", "idle_work", "limit_over"}
# The board's bookkeeping: the coordinator's (or the member's own) to put right, and never a reason to ring the owner.
MINOR = {"compacted", "status_mismatch", "status_stale", "unplanned_work", "post_missed", "woken_quiet", "outside",
         "overlap", "done_unmarked", "eta_passed", "not_begun", "idle_work", "rules_changed"}
# What the roster or the plan does not say yet: no reason to wake the coordinator, which sees it in a look by hand too. It is
# told along with the next matter that is one. (Its own task past its time is its own to hear of, as any member's is.)
RIDES = {"compacted", "status_mismatch", "status_stale", "unplanned_work", "done_unmarked", "eta_passed", "woken_quiet", "outside",
         "rules_changed"}  # (rules read again after an update: in its own command's answer, or with the next notice)
# Often half of a change that is still being made (a task handed on, a post sent again): told only once it has lasted.
PASSING = {"status_mismatch", "unplanned_work", "post_missed", "woken_quiet", "outside", "overlap"}
SETTLE = 300
# How long a member whose conversation was summarized works on without using the board, before it is asked to read the rules
# again: nearly all use it of themselves (five boards' records), and those that do have not forgotten it.
SUMMARY_WAIT = 1200
LIMIT_WORDS = 3  # how often within six hours a member is told that its usage limit is over, before that is left to the owner
# After its reader took up a matter of the posts a member left unanswered, and that matter was over, so long before a new one
# of that member's goes out: each post taken off by itself raised the next, four in 40 minutes (vvc, 12-25).
ACK_QUIET = 3600
UNREAD_REFS = 200  # notices of a row of unread ones kept by number: taking one up leaves those sent after it unread
SAID = "said:"  # before an event's id, in the board's TAKEN: a small matter said in the answer to its reader's own command
PATIENCE = 30  # seconds a receiver's command waits for a look that is still going on
# Between two looks (tick --listen), in seconds: how often it sees whether a run is over, and how often whether there is
# anything to tell (that asks the dashboard).
LISTEN, STIR = 5, 60
TRIES = 3  # looks brought forward for one piece of news, between two regular ones
REGULAR = (None, "late")  # why a look was made: these count when they fail; the others come on top of them
UNAVAILABLE = {"not_listed", "not_running", "mail_blocked", "provider_stall", "on_prompt",
               "retired", "retired_alive", "stalled", "state_unknown"}
HELD = ("stuck_recipients", "blocked_recipients", "stalled_recipients")
# Only protocol statuses may appear in diagnostics. Never echo an arbitrary Mail reply.
STICKER_STATUSES = {"shown", "pending", "replied", "dismissed", "unconfirmed", "id_conflict", "rate_limited",
                    "disabled", "invalid", "mac_required", "helper_unavailable", "app_offline", "display_failed",
                    "storage_unavailable", "unconfigured", "closed", "not_found", "conflict"}
# Check the whole call surface before creating an identity or recording a pending send.
CAPS = {
    "health_check": {},
    "register_agent": dict(program="string", model="string", registration_token="string",
                           name="string", existing_agent_id="integer", task_description="string"),
    "whois": dict(agent_name="string", include_recent_commits="boolean"),
    "send_message": dict(sender_name="string", sender_token="string", to="array",
                         subject="string", body_md="string", importance="string", ack_required="boolean",
                         topic="string", wake="string", auto_contact_if_blocked="boolean"),
    "retire_agent": dict(agent_name="string", registration_token="string"),
}
REGISTRATION_VARIANTS = {"existing_agent_id", "task_description"}


class Stop(Exception):
    pass


class MailRefused(Stop):
    """Retain the typed refusal without exposing the server's diagnostic text."""
    def __init__(self, tool, kind):
        super().__init__("mail-refused-" + tool)
        self.kind = kind


class BoardChanged(Stop):
    """A normal edit after an earlier delivery can defer the remaining groups."""


class Resting(Stop):
    """The board is closed or its rounds are stopped: nothing to look at, and nothing wrong."""


def require(ok, reason):
    if not ok:
        raise Stop(reason)


def positive(x):
    return type(x) is int and x > 0


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def compatible_schema(tool, schema):
    """Recognize the published legacy types, including nullable arguments."""
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return False
    fields, required = schema.get("properties"), schema.get("required", [])
    if not isinstance(fields, dict) or not isinstance(required, list):
        return False
    expected = CAPS[tool]
    # Enrollment omits existing_agent_id. Owner authentication omits task_description.
    always = expected.keys() - REGISTRATION_VARIANTS if tool == "register_agent" else expected.keys()
    if not all(isinstance(k, str) and k in always for k in required):
        return False
    for key, kind in expected.items():
        field = fields.get(key)
        if not isinstance(field, dict):
            return False
        choices = field.get("anyOf", [field])
        if not isinstance(choices, list) or not all(isinstance(c, dict) for c in choices):
            return False
        if not any(c.get("type") == kind and
                   (kind != "array" or isinstance(c.get("items"), dict) and c["items"].get("type") == "string")
                   for c in choices):
            return False
    return True


def emit(**fields):
    print(json.dumps(fields, ensure_ascii=False, sort_keys=True), flush=True)  # a tick that listens stays on for long


def stamped():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def because(why):
    return dict(why=why) if why else {}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def private(path):
    st = path.lstat()
    require(st.st_uid == os.getuid() and not st.st_mode & 0o077 and
            (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)), "unsafe-private-path")


def save(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        dfd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        Path(tmp).unlink(missing_ok=True)


# ── the credential, where ORRERY looks for a sticker's sender (lent and taken home under guard.lock) ──
def phone_key(name):
    """The file in which ORRERY keeps an agent's credential on this machine. Its dashboard puts a sticker away, or answers
    it, for a phone as the sticker's sender, with the credential it finds there; without one, neither works on a phone."""
    folder = os.path.expanduser(os.environ.get("AGENTSTACK_RUNTIME_DIR") or "~/.agentstack/runtime")
    return Path(os.path.realpath(folder))/("agent_token_" + name)


def fingerprint(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


def holds(path, print_):
    """Whether the file has the credential of this fingerprint; None when there is no file. Ours is kept private."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            return False
        ours = hmac.compare_digest(hashlib.sha256(f.read(4097).strip()).hexdigest(), print_)
        if ours and st.st_mode & 0o077:
            os.fchmod(fd, 0o600)
        return ours


def phone_state(s):
    """Whether a phone can act on our stickers: ready, not-yet (the first sticker makes it so), or what is in the way."""
    path = phone_key(s["name"])
    try:
        st = path.parent.stat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
            return "unsafe-runtime-folder"
        held = holds(path, fingerprint(s["secret"]))
        return "not-yet" if held is None else "ready" if held else "another-credential-there"
    except FileNotFoundError:
        return "no-runtime-folder"
    except OSError as exc:
        return type(exc).__name__


def lent(root):
    """Where our credential was put (phone-key.json: the file, and the credential's fingerprint), or None."""
    try:
        kept = read(root/"phone-key.json")
        return kept if nonempty(kept["path"]) and matches("[0-9a-f]{64}", kept["print"]) else None
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return None


def half_made(path):
    return path.with_name(".orrery-board-" + path.name)  # one name for each watcher: one cut short is found again


def lend(root, s):
    """Before a sticker goes up: put our credential where a phone's answer needs it, whole, private, and never over
    another's. The sticker goes up whatever comes of it. Returns phone_state()."""
    path, mine = phone_key(s["name"]), fingerprint(s["secret"])
    kept, now = lent(root), dict(path=str(path), print=mine)
    if kept and kept != now and take_home(root, s):  # ORRERY's folder has changed: none is left in the one before
        return "left-in-another-folder"
    try:
        half_made(path).unlink(missing_ok=True)
        state = phone_state(s)
        if state not in ("not-yet", "ready"):
            return state
        if lent(root) != now:
            save(root/"phone-key.json", now)  # first: what is put there can always be found again
        if state == "ready":
            return state
        fd = os.open(half_made(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(s["secret"])
            f.flush()
            os.fsync(f.fileno())
        os.link(half_made(path), path)
        half_made(path).unlink()
    except FileExistsError:
        pass  # another agent came by that name just now: told below
    except OSError as exc:
        return type(exc).__name__
    return phone_state(s)


def take_home(root, s):
    """Our credential, and only ours, leaves ORRERY's folder. None once nothing of it is there, else the file it is in:
    what is kept of it is enough to try again, also after the watcher has retired."""
    kept = lent(root) or ("secret" in s and dict(path=str(phone_key(s["name"])), print=fingerprint(s["secret"])))
    if not kept:
        return None
    path = Path(kept["path"])
    try:
        half_made(path).unlink(missing_ok=True)
        if holds(path, kept["print"]):
            path.unlink()
        (root/"phone-key.json").unlink(missing_ok=True)
        return None
    except OSError:
        return str(path)


class Mail:
    """Direct tools/call for a single local Mail instance, without redirects or proxies."""
    def __init__(self, port):
        require(positive(port) and port <= 65535, "invalid-port")
        self.port = port
        self.seq = 0

    def rpc(self, method, params):
        self.seq += 1
        body = json.dumps(dict(jsonrpc="2.0", id=self.seq, method=method, params=params))
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("POST", "/mcp", body, {"Content-Type": "application/json",
                                               "Accept": "application/json", "Connection": "close"})
            r = conn.getresponse()
            require(r.status == 200, "mail-http-" + str(r.status))
            raw = r.read(2097153)
            require(len(raw) <= 2097152, "mail-response-too-large")
            a = json.loads(raw)
            require(isinstance(a, dict) and a.get("jsonrpc") == "2.0" and positive(a.get("id")) and a["id"] == self.seq and
                    "error" not in a and isinstance(a.get("result"), dict), "mail-rpc-error")
            return a["result"]
        finally:
            conn.close()

    def call(self, tool, **args):
        # Even an explicit canonical key can select just one pre-cutover roster.
        require("project_key" not in args, "unexpected-project-key")
        result = self.rpc("tools/call", dict(name=tool, arguments=args))
        obj = result.get("structuredContent")
        if result.get("isError") is True:
            error = obj["error"] if isinstance(obj, dict) and obj.keys() == {"error"} else None
            raise MailRefused(tool, error.get("type") if isinstance(error, dict) else None)
        require(result.get("isError", False) is False, "invalid-response-" + tool)
        if obj is None:
            obj = json.loads(result["content"][0]["text"])
        require(isinstance(obj, dict) and "error" not in obj, "invalid-response-" + tool)
        return obj

    def check_instance(self, expected):
        h = self.call("health_check")
        instance = h.get("server_instance_id")
        require(h.get("status") == "ok" and h.get("scope_mode") == "instance" and nonempty(instance),
                "need-instance-scope")
        require(expected is None or expected == instance, "different-mail-instance")
        return instance

    def preflight(self, expected=None):
        instance = self.check_instance(expected)
        listing = self.rpc("tools/list", {})
        require(listing.get("nextCursor") is None and isinstance(listing.get("tools"), list),
                "incomplete-mail-tool-list")
        specs = {}
        for tool in listing["tools"]:
            require(isinstance(tool, dict) and isinstance(tool.get("name"), str)
                    and tool["name"] not in specs, "invalid-mail-tool-list")
            specs[tool["name"]] = tool.get("inputSchema")
        require(all(compatible_schema(name, specs.get(name)) for name in CAPS), "incompatible-mail-tools")
        return instance

    def lookup(self, name):
        a = self.call("whois", agent_name=name, include_recent_commits=False)
        require(a.get("name") == name and positive(a.get("id")) and positive(a.get("project_id"))
                and a.get("retired_at") is None, "recipient-mismatch-or-retired")
        return a

    def name_available(self, name, known_ids):
        # register_agent can update a pre-existing profile, even one with no
        # owner credential. Only the typed absence from whois permits creation.
        try:
            a = self.call("whois", agent_name=name, include_recent_commits=False)
        except MailRefused as exc:
            if exc.kind == "NOT_FOUND":
                return True
            if exc.kind == "AGENT_ORIGIN_MISMATCH":
                return False
            raise
        require(nonempty(a.get("name")) and a["name"].casefold() == name.casefold()
                and positive(a.get("id")) and positive(a.get("project_id")), "invalid-response-whois")
        known_ids.add(a["id"])
        return False  # retired names remain occupied too

    def owner(self, s, *, allow_retired=False):
        # None selects the *registration* path on the server. Never send it for an existing owner.
        require(positive(s.get("id")), "invalid-owner-id")
        a = self.call("register_agent", existing_agent_id=s["id"], name=s["name"],
                      program=PROGRAM, model=MODEL, registration_token=s["secret"])
        retired = a.get("retired_at")
        require(positive(a.get("id")) and positive(a.get("project_id"))
                and all(a.get(k) == s[k] for k in ("id", "name", "project_id"))
                and a.get("program") == PROGRAM
                and (retired is None or allow_retired and isinstance(retired, str) and retired),
                "owner-mismatch-or-retired")
        return retired is not None

    def recipient(self, s, target):
        r = self.lookup(target)
        require(r["id"] == s["targets"][target] and r["project_id"] == s["project_id"]
                and r["id"] != s["id"], "recipient-changed")

    def sticker(self, s, note, *, close=False):
        """Put up (or take back) one sticker for the owner, as ourselves. The same request with the same words is never
        a second one: Mail answers with what became of the first (pending, replied, dismissed)."""
        r = self.call("send_sticker", sender_name=s["name"], sender_token=s["secret"], request_id=note["request"],
                      question=note["question"], detail=note["detail"], color="coral", close=close)
        status = r.get("status")
        require(isinstance(status, str) and status in STICKER_STATUSES, "sticker-unknown-status")
        if close:
            require(status in ("closed", "not_found"), "sticker-not-closed")
        if status == "replied" or close and r.get("state") == "replied":
            self.take_answers(s)
        return dict(status=status, stored=r.get("stored") is True)

    def take_answers(self, s):
        """What the owner typed on a sticker is mail to ourselves, and nobody reads it. It is marked read, so that it does
        not stand as a notice that nobody takes (the dashboard's mail health turns yellow for a day)."""
        try:
            for item in self.call("fetch_inbox", agent_name=s["name"], limit=20).get("result") or []:
                if item["from"] == s["name"] and re.search(r"\bbw-[0-9a-f]{16}\b", item["subject"]):
                    self.call("mark_message_read", agent_name=s["name"], message_id=item["id"])
        except Exception:
            pass  # only the notice stays for its day

    def send(self, s, batch):
        # No logs, actions, member-provided strings, or registration tokens in the notice. Its one command only shows the
        # matters and marks them begun: the names in it are the board's, the reference number's and the recipient's own.
        board, coordinator = s["board"], batch["target"] == s["coordinator"]
        topic = "bw-" + board
        subject = "[BoardWatcher] " + board + " " + batch["ref"]
        body = "Board %s / %s向け。" % (board, "窓口" if coordinator else "担当者")
        counts = to_take(batch)
        if batch.get("limited"):  # it stood still: what it was at is in its own conversation
            body += ("止まっていた利用枠は戻りました。止まった所から続けてください。先に `orrery-board status %s` を見ると、"
                     "そのあいだの動きが分かります。" % board)
        if batch.get("summarized"):  # its own conversation: nothing to look up or to begin
            body += ("あなたの会話が要約されました。板の決まりが抜けているかもしれないので、`orrery-board skill%s` と、"
                     "`orrery-board status %s` の自分の行を読み直してください。" % (" --coordinator" if coordinator else "", board))
        if batch.get("testing"):
            body += "見張りの知らせを受け取れるかの試しです。次の `take` を 1 回実行すれば済みます。"
        counts = ", ".join("%s=%d" % pair for pair in counts.items())
        if counts:
            body += ("%s。`orrery-board watcher take %s %s --by %s` で内容を見ると、着手の印も付きます。出た用件だけを手当てすれば"
                     "足ります。計算終了は成果の承認を意味しません。" % (counts, board, batch["ref"], batch["target"]))
        body += "Watcher への返信は要りません。"
        to = [batch["target"]]
        r = self.call("send_message", sender_name=s["name"], sender_token=s["secret"], to=to,
                      wake="to", topic=topic, subject=subject, body_md=body, importance="normal",
                      ack_required=False, auto_contact_if_blocked=False)
        require(r.get("verified_sender") is True and positive(r.get("count")) and r["count"] == 1
                and isinstance(r.get("deliveries"), list) and len(r["deliveries"]) == 1, "unverified-receipt")
        d = r["deliveries"][0]
        p = d["payload"]
        require(nonempty(d.get("project")) and positive(p.get("project_id")) and positive(p.get("sender_id"))
                and p["project_id"] == s["project_id"]
                and p.get("from") == s["name"] and p.get("sender_id") == s["id"]
                and p.get("to") == to and not p.get("cc") and not p.get("bcc")
                and p.get("topic") == topic and p.get("subject") == subject and positive(p.get("id")),
                "unexpected-delivery")
        return p["id"]


def event_stamp(item, roster):
    """Stable during changing log tails or delay. Distinguish replacement runs."""
    row = roster.get(item["agent"], {})
    stamp = item.get("at")
    if item["code"].startswith(("run_", "log_")):
        run = item["key"].split(":", 2)
        r = row.get("runs", {}).get(run[2], {}) if len(run) > 2 else row
        stamp = [r.get("running_since"), r.get("pid"), stamp]
    return stamp


def same_run(b, event, roster):
    """Whether the run an event tells of is still its member's on the roster, and over."""
    row = roster.get(event["agent"], {})
    name = event["key"].split(":", 2)[2:]
    run = row.get("runs", {}).get(name[0], {}) if name else row
    return (row.get("desired") != "left" and bool(run.get("running")) and b.run_end(run) is not None
            and [run.get("running_since"), run.get("pid")] == event["stamp"][:2])


def key_for(item, roster):
    return digest([item["key"], event_stamp(item, roster)])


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:20]


def snapshot(b, name, identity=None):
    folder, board, members, plan = b.load(name)
    instance = board.get("mail_instance_id")
    require(nonempty(instance), "board-mail-instance-not-recorded")
    try:
        rounds = b.read_rounds(folder, strict=True)
    except ValueError:
        raise Stop("invalid-rounds") from None
    co = board["coordinator"]
    require(AGENT.fullmatch(co or "") and co in members["members"], "coordinator-unavailable")
    pin = dict(board=name, coordinator=co, root=str(folder.parent.parent.resolve()), created=board["created_at"],
               scope="instance", instance=instance)
    require(board["name"] == name and Path(board["dir"]).resolve() == Path(pin["root"]), "board-mismatch")
    if identity:
        require(identity.get("instance") == instance, "board-rebound-to-different-mail")
        require(all(identity[k] == v for k, v in pin.items()), "board-or-coordinator-changed")
        require(identity["name"] not in members["members"], "watcher-on-roster")
    if board.get("closed") or rounds.get("stopped"):
        raise Resting("board-closed-or-rounds-stopped")
    return pin, folder, board, members, plan, rounds


def bound_board(b, state, *, emergency=False, header_only=False):
    """Select a board by its original directory and creation time, never just its name."""
    root, created = state.get("root"), state.get("created")
    try:
        if header_only:
            # Resolve the binding before touching the failure counter. The full
            # roster and plan are read inside patrol's failure recorder.
            folder = b.board_dir(state["board"])
            board = b.read_json(folder/"board.json", None)
            require(isinstance(board, dict), "watcher-board-unavailable")
        else:
            folder, board, _, _ = b.load(state["board"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, SystemExit):
        if not emergency:
            raise Stop("watcher-board-unavailable") from None
        # Even with damaged board files, a readable registry can identify a different board.
        try:
            folder = b.board_dir(state["board"])
        except (OSError, ValueError, KeyError, SystemExit):
            return None, None
        require(not nonempty(root) or str(folder.parent.parent.resolve()) == root, "watcher-board-mismatch")
        # A broken plan or roster may have stopped load() even though the board
        # itself is readable and the directory has been reused for a new board.
        try:
            record = b.read_json(folder/"board.json", {})
        except (OSError, SystemExit):
            return None, None
        if not isinstance(record, dict):
            return None, None
        require(all(k not in record or not nonempty(state.get(field)) or record[k] == state[field]
                    for k, field in (("name", "board"), ("created_at", "created"))), "watcher-board-mismatch")
        return None, None
    require(board.get("name") == state["board"]
            and (not nonempty(created) or board.get("created_at") == created)
            and (not nonempty(root) or str(folder.parent.parent.resolve()) == root), "watcher-board-mismatch")
    if not nonempty(root) or not nonempty(created):
        require(emergency, "watcher-board-mismatch")
        return None, None
    return folder, board


def local_mark(b, folder):
    missing = object()
    try:
        mark = b.read_json(folder/b.WATCHER_MARK, missing)
    except (SystemExit, OSError):
        raise Stop("watcher-mark-mismatch") from None
    if mark is missing:
        return None
    require(isinstance(mark, dict) and mark.get("version") == 2 and mark.get("scope") == "instance"
            and mark.get("mode") in ("off", "shadow", "active", "retired") and nonempty(mark.get("instance")),
            "watcher-mark-mismatch")
    return mark


def mark_matches(mark, state):
    return mark is not None and mark["instance"] == state.get("instance")


def own_running_mark(b, folder, state):
    mark = local_mark(b, folder)
    return mark_matches(mark, state) and mark["mode"] in ("shadow", "active")


def check_enrollment_mark(b, folder, pin):
    # An inactive mark from a previous Mail also prevents writing a new shadow.
    require(b.watcher_mark_ignored(folder) is not False, "add-watcher.json-to-board-.gitignore")
    mark = local_mark(b, folder)
    require(mark is None or mark_matches(mark, pin) and mark["mode"] in ("off", "retired"),
            "already-marked-or-incomplete")


def mark_board(b, state, mode):
    """Return a reason when a rebound board no longer has a mark for this watcher."""
    folder, board = bound_board(b, state)
    require(state.get("scope") == "instance" and nonempty(state.get("instance")), "watcher-mark-mismatch")
    current = board.get("mail_instance_id")
    if mode in ("off", "retired"):
        previous = local_mark(b, folder)
        if mark_matches(previous, state):
            if mode == "off" and previous["mode"] == "retired":
                return  # a repeated stop must not erase the retirement
        elif nonempty(current) and current != state["instance"]:
            return "board-rebound-no-own-mark"
        else:
            require(previous is None, "watcher-mark-mismatch")
            require(current == state["instance"], "board-rebound-to-different-mail")
    else:
        require(current == state["instance"], "board-rebound-to-different-mail")
    try:
        b.set_watcher_mark(folder, mode, state["instance"])
    except (OSError, ValueError, KeyError, SystemExit):
        raise Stop("watcher-mark-write-failed-" + mode) from None


def require_mark(b, folder, state, mode):
    if mode == "off":
        mark = local_mark(b, folder)
        require(mark_matches(mark, state) and mark.get("mode") == mode, "watcher-mark-mismatch")
        return
    summary = b.watcher_summary(folder)
    require(summary and not summary.get("invalid") and summary["mode"] == mode
            and summary.get("scope") == "instance" and summary.get("instance") == state["instance"],
            "watcher-mark-mismatch")


def match_mail_id(row, expected):
    require(positive(row.get("mail_agent_id")) and row["mail_agent_id"] == expected,
            "dashboard-recipient-id-mismatch")


def checked_live(b, board, members, instance, targets=None):
    """Check this response before note_runs, gathering posts, or sending to a name."""
    live = b.live_states()
    require(isinstance(live, dict), "incomplete-dashboard-roster")
    roster = b.ROSTER
    require(nonempty(instance) and board.get("mail_instance_id") == instance
            and roster.get("answered") is True and roster.get("scope") == "instance"
            and roster.get("instance") == instance and roster.get("project") is None, "dashboard-instance-mismatch")
    require(b.dashboard_instance() == (True, instance), "dashboard-scope-unavailable")
    numbers = set()
    for name, member in members["members"].items():
        if member.get("desired") == "left" or name not in live:
            continue  # not_listed is an owner alert, never a delivery candidate
        row = live[name]
        require(isinstance(row, dict) and row.get("name") == name and b.same_mail(board, row)
                and row.get("mail_instance_id") == instance and "project_key" not in row,
                "dashboard-recipient-mismatch")
        number = row.get("mail_agent_id")
        if number is not None:
            require(positive(number) and number not in numbers, "dashboard-recipient-id-mismatch")
            numbers.add(number)
        if targets and name in targets:
            match_mail_id(row, targets[name])
        require((row.get("running") is None or type(row["running"]) is bool)
                and (row.get("act_state") is None or isinstance(row["act_state"], str))
                and type(row.get("mail_linked")) is bool
                and ("observation" not in row or isinstance(row["observation"], dict)
                     and row["observation"].get("state") in ("observed", "unknown")),
                "invalid-dashboard-recipient")
    return live


def undo_registration(m, s, purpose, ownerfile):
    """Best effort only for the server-assigned identity just returned to this invocation.

    Mail retire_agent trusts loopback, so never rely on its token
    argument alone. Match a fresh, public registration label as well as the IDs.
    """
    label = "%s-%d" % (s["name"], s["id"])
    try:
        m.preflight(s["instance"])
        profile = m.lookup(s["name"])
        require(profile["id"] == s["id"] and profile["project_id"] == s["project_id"]
                and profile.get("program") == PROGRAM and profile.get("task_description") == purpose,
                "changed-registration")
        reply = m.call("retire_agent", agent_name=s["name"], registration_token=s["secret"])
        after = m.call("whois", agent_name=s["name"], include_recent_commits=False)
        require(reply.get("status") == "retired" and reply.get("agent_name") == s["name"]
                and "project_key" in reply and reply["project_key"] is None and after.get("retired_at")
                and all(after.get(k) == profile[k] for k in ("name", "id", "project_id", "task_description")),
                "retirement-uncertain")
    except Exception:
        raise Stop("registration-mismatch-manual-review-" + label) from None
    s.pop("secret")
    s["phase"] = "retired"
    save(ownerfile, s)
    raise Stop("registration-mismatch-retired-" + label)


def watcher_name(b, m, board, roster, known_ids):
    """Choose an unoccupied name for this probe, including boards starting with a digit."""
    stem = "".join(word.capitalize() for word in board.split("-"))
    require(stem, "invalid-watcher-name")
    if stem[0].isdigit():
        stem = "Board" + stem
    reserved = {name.casefold() for name in roster}
    for number in range(1, 10):
        name = stem + "Watcher" + (str(number) if number > 1 else "")
        require(AGENT.fullmatch(name) and b.AGENT.fullmatch(name), "invalid-watcher-name")
        # A credential kept for that name would be in the way of a phone's answers (phone_key).
        if name.casefold() not in reserved and not os.path.lexists(phone_key(name)) and m.name_available(name, known_ids):
            return name
    raise Stop("watcher-names-exhausted")


def dashboard_ids(live):
    return {row["mail_agent_id"] for row in live.values()
            if isinstance(row, dict) and positive(row.get("mail_agent_id"))}


def created_during(profile, start, end):
    # Mail runs on this host and stamps the row at creation, even if a later
    # register_agent updates its other fields. An update is never a new owner.
    try:
        created = datetime.fromisoformat(profile["inception_ts"])
        return start <= created <= end
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def registration(b, args, ownerfile, path):
    require(not ownerfile.exists() and not path.exists(), "already-enrolled-or-incomplete")
    pin, folder, board, members, _, _ = snapshot(b, args.board)
    check_enrollment_mark(b, folder, pin)
    roster, co = members["members"], pin["coordinator"]
    require(roster[co].get("desired") == "active" and roster[co].get("wake", "normal") == "normal",
            "coordinator-unavailable")
    require(60 <= args.interval <= 3600, "interval-60-to-3600-seconds")
    require(60 <= args.escalate <= 86400, "escalation-60-to-86400-seconds")
    names = sorted({co, *args.direct})
    for name in names:
        require(name in roster and AGENT.fullmatch(name) and roster[name].get("desired") == "active",
                "recipient-not-active")
    # Nothing wakes a member the roster keeps bcc-only (a tight usage limit): its test notice could never go out.
    require(all(roster[name].get("wake", "normal") == "normal" for name in names), "recipient-bcc-only")
    live = checked_live(b, board, members, pin["instance"])
    require(all(name in live for name in names), "recipient-not-listed")
    m = Mail(args.port)
    instance = m.preflight(pin["instance"])
    require(all(positive(live[name].get("mail_agent_id")) for name in names), "dashboard-recipient-id-mismatch")
    dest = {}
    project_id = None
    for name in names:
        a = m.lookup(name)
        match_mail_id(live[name], a["id"])
        project_id = project_id or a["project_id"]
        require(project_id == a["project_id"] and a["id"] not in dest.values(), "recipient-identity-mismatch")
        dest[name] = a["id"]
    cfg = dict(pin, port=args.port, project_id=project_id,
               targets=dest, interval=args.interval, timeout=args.escalate)
    known_ids = dashboard_ids(live) | set(dest.values())
    requested = watcher_name(b, m, args.board, roster, known_ids)
    probe = dict(cfg, name=requested)
    if not args.apply:
        # A sender's name on a sticker holds 32 characters.
        return emit(result="probe-only", confirm=digest(probe), server_instance_id=instance, stickers=len(requested) <= 32, **probe)
    require(args.confirm == digest(probe), "check-probe-and-confirm")
    old = Path.home()/".config"/"orrery-board-watcher"/(args.board + ".json")
    require(not old.exists() or read(old).get("phase") == "retired", "retire-or-review-previous-prototype")
    current = snapshot(b, args.board)
    require(current[0] == pin and current[3] == members, "board-changed-before-registration")
    check_enrollment_mark(b, current[1], pin)
    live = checked_live(b, current[2], current[3], instance, dest)
    require(all(name in live for name in names), "recipient-not-listed")
    known_ids.update(dashboard_ids(live))
    m.check_instance(instance)
    for name in names:
        row = m.lookup(name)
        require(row["id"] == dest[name] and row["project_id"] == project_id, "recipient-changed")
    purpose = "BoardWatcher for %s (no LLM) / %s" % (args.board, secrets.token_hex(8))
    s = dict(cfg, secret=secrets.token_hex(32), phase="enrolling", registration_label=purpose, patrol_created=False)
    # Never switch to another suffix under an old confirmation. Recheck before
    # saving the intent so a collision can be retried with a fresh probe.
    require(not os.path.lexists(phone_key(requested)) and m.name_available(requested, known_ids), "check-probe-and-confirm")
    save(ownerfile, s)

    def confirm_instance():
        # Once we have recorded the label, keep all leads for reconciliation.
        # A different server must never authorize ready or automatic retirement.
        try:
            m.check_instance(instance)
        except Exception:
            raise Stop(enrollment_hint(s)) from None

    confirm_instance()
    try:
        start = datetime.now(timezone.utc)
        a = m.call("register_agent", name=requested, program=PROGRAM, model=MODEL, registration_token=s["secret"],
                   task_description=purpose)
        end = datetime.now(timezone.utc)
    except Exception:
        raise Stop(enrollment_hint(s)) from None
    # A returned name and number are only leads for reconciliation until authenticated.
    candidate = {}
    if matches(AGENT, a.get("name")) and a["name"] != s["secret"]:
        candidate["name"] = a["name"]
    if positive(a.get("id")):
        candidate["id"] = a["id"]
    s["candidate"] = candidate
    save(ownerfile, s)
    confirm_instance()
    require(len(candidate) == 2 and a["name"].casefold() == requested.casefold()
            and a["id"] not in known_ids and created_during(a, start, end)
            and positive(a.get("project_id")) and a["project_id"] == project_id
            and a.get("program") == PROGRAM and a.get("task_description") == purpose
            and a.get("retired_at") is None and a.get("registration_token", s["secret"]) == s["secret"],
            enrollment_hint(s))
    identity = dict(s, **candidate)
    try:
        m.owner(identity)
    except Exception as exc:
        # A transport failure cannot tell us whether the operation succeeded.
        if isinstance(exc, Stop) and str(exc) in ("mail-refused-register_agent", "owner-mismatch-or-retired"):
            confirm_instance()
            undo_registration(m, identity, purpose, ownerfile)
        raise Stop(enrollment_hint(s)) from None
    confirm_instance()
    s.update(s.pop("candidate"))
    s["phase"] = "ready"
    save(ownerfile, s)
    save(path, dict(version=3, board=args.board, mode="shadow", changed=time.time(),
                    root=pin["root"], created=pin["created"], scope="instance", instance=instance,
                    targets=dest, interval=args.interval, timeout=args.escalate, events={}, pending={}, history=[]))
    s["patrol_created"] = True
    save(ownerfile, s)
    mark_board(b, s, "shadow")
    emit(result="registered", name=s["name"], id=s["id"], mode="shadow")


def add_direct(b, args, s, d, ownerfile, path):
    """More members to be told directly: those the owner names, never one the watcher picks. Checked as at the enrollment,
    and in two steps as well. Cut off between the two records, the same command finishes it."""
    pin, _, board, members, _, _ = snapshot(b, args.board, s)
    roster, dest = members["members"], dict(s["targets"])
    names = sorted(name for name in set(args.add) if name not in d["targets"])
    require(names, "already-direct")
    require(all(name in roster and AGENT.fullmatch(name) and roster[name].get("desired") == "active" for name in names),
            "recipient-not-active")
    require(all(roster[name].get("wake", "normal") == "normal" for name in names), "recipient-bcc-only")
    live = checked_live(b, board, members, pin["instance"], dest)
    require(all(name in live for name in names), "recipient-not-listed")
    m = connect(s, [])
    for name in names:
        a = m.lookup(name)
        match_mail_id(live[name], a["id"])
        dest.pop(name, None)
        require(a["project_id"] == s["project_id"] and a["id"] != s["id"] and a["id"] not in dest.values(), "recipient-identity-mismatch")
        dest[name] = a["id"]
    confirm = digest([s["name"], s["id"], dest])
    if not args.apply:
        return emit(result="probe-only", confirm=confirm, adds=names, targets=dest)
    require(args.confirm == confirm, "check-probe-and-confirm")
    current = snapshot(b, args.board, s)
    require(current[0] == pin and current[3] == members, "board-changed-during-check")
    m.check_instance(s["instance"])
    save(ownerfile, dict(s, targets=dest))
    save(path, dict(d, targets=dest, untested=sorted({*d.get("untested", ()), *names})))
    emit(result="direct", added=names, targets=dest, mode=d["mode"])


def enrollment_hint(s):
    """Expose only the public profile label and a syntactically valid unverified candidate."""
    label = s.get("registration_label")
    if not matches(r"BoardWatcher for [a-z0-9-]{1,41} \(no LLM\) / [0-9a-f]{16}", label):
        return "registration-uncertain-manual-review"
    hint = "registration-uncertain-manual-review " + label
    candidate = s.get("candidate") or {}
    if isinstance(candidate, dict):
        if matches(AGENT, candidate.get("name")) and candidate["name"] != s.get("secret"):
            hint += " candidate=" + candidate["name"]
        if positive(candidate.get("id")):
            hint += " candidate_id=%d" % candidate["id"]
    return hint


def current_targets(s, members):
    roster = members["members"]
    return [name for name in s["targets"] if name == s["coordinator"]
            or roster.get(name, {}).get("desired") != "left"]


def connect(s, targets):
    m = Mail(s["port"])
    m.preflight(s["instance"])
    m.owner(s)
    for target in sorted(targets):
        m.recipient(s, target)
    return m


def valid_time(value, now):
    return type(value) in (int, float) and 0 < value <= now + 300 and math.isfinite(value)


def valid_targets(targets):
    return (isinstance(targets, dict) and bool(targets)
            and all(matches(AGENT, name) and positive(number) for name, number in targets.items())
            and len(set(targets.values())) == len(targets))


def check_events(events, now, *, receipts=True):
    """Every event as this program files it. ``receipts`` False: rehearsed ones, which were never sent."""
    ids = set()
    board_codes = {"outside": "outside:", "overlap": "overlap:", "quota_low": "quota:", "standstill": "standstill"}
    for key, event in events.items():
        require(isinstance(event, dict) and matches("[0-9a-f]{16}", event.get("id")) and event["id"] not in ids
                and event.get("state") in ("detected", "sent", "acknowledged", "escalated", "owner", "dismissed")
                and matches("[a-z_]+", event.get("code")) and isinstance(event.get("action"), str)
                and valid_time(event.get("since"), now), "invalid-event")
        code, agent, route = event["code"], event.get("agent"), event.get("route")
        require(("at_limit" not in event or type(event["at_limit"]) is bool)
                and ("resumed_at" not in event or valid_time(event["resumed_at"], now)), "invalid-event")
        require(nonempty(event.get("key")) and "stamp" in event
                and key == digest([event["key"], event["stamp"]]), "invalid-event-key")
        require(route in ("direct", "coordinator", "owner")
                and (route != "direct" or code in DIRECT), "invalid-event-route")
        if code in board_codes:
            require(agent == "" and event["key"].startswith(board_codes[code]), "invalid-board-event")
        else:
            require(matches(AGENT, agent) and event["key"].split(":", 2)[:2] == [agent, code],
                    "invalid-member-event")
        ids.add(event["id"])
        if receipts and event["state"] in ("sent", "acknowledged", "escalated"):
            require(positive(event.get("mid")) and matches(AGENT, event.get("target"))
                    and matches("bw-[0-9a-f]{16}", event.get("ref")), "invalid-receipt")


def usable_trial(d):
    """The rehearsal kept so far, or None: it decides no send, so a damaged one starts again instead of stopping us."""
    trial = d.get("trial")
    try:
        require(isinstance(trial, dict) and isinstance(trial["events"], dict) and isinstance(trial["history"], list),
                "invalid-trial")
        check_events(trial["events"], time.time(), receipts=False)
    except (Stop, KeyError, TypeError, ValueError):
        return None
    return trial


def trial_event(event, previous=None):
    """Copy the deadline and disposition without making a rehearsal actionable as a real notice."""
    copy = deepcopy(event)
    copy["id"] = previous["id"] if previous else secrets.token_hex(8)
    copy.pop("ref", None)
    copy.pop("mid", None)
    return copy


def update_rehearsal(d, keys, manual):
    """A manual decision in shadow also applies to the events being rehearsed, and is in their history (``manual``: what
    it was): the state goes back to the real event's, which the rehearsal may have left behind."""
    trial = usable_trial(d) if d.get("mode") == "shadow" else None
    if trial:
        for key in keys:
            trial["events"][key] = event = trial_event(d["events"][key], trial["events"].get(key))
            record(trial, event, event["state"], event["since"])
            trial["history"][-1].update(manual=manual, at=time.time())


def check_saved_recipients(d):
    # resolve, ack and dismiss use only the public patrol, without reading the owner.
    for item in (*d["events"].values(), *d["pending"].values()):
        if "target" in item:
            require(matches(AGENT, item["target"]) and item["target"] in d["targets"], "unknown-saved-recipient")


def validate_patrol(d):
    """Validate the write-ahead record before using it to decide which sends are safe."""
    now = time.time()
    require(d.get("version") == 3 and d.get("scope") == "instance" and nonempty(d.get("instance"))
            and "project" not in d and d.get("mode") in ("off", "shadow", "active")
            and positive(d.get("interval")) and 60 <= d["interval"] <= 3600
            and positive(d.get("timeout")) and 60 <= d["timeout"] <= 86400
            and type(d.get("failures", 0)) is int and d.get("failures", 0) >= 0
            and type(d.get("shadow_ready", False)) is bool and valid_targets(d.get("targets"))
            and isinstance(d.get("events"), dict) and isinstance(d.get("pending"), dict)
            and isinstance(d.get("history"), list), "invalid-patrol")
    require(valid_time(d.get("changed"), now) and all(d.get(k) is None or valid_time(d[k], now)
            for k in ("last_attempt", "last_scan", "last_mail", "last_ok")), "invalid-patrol-clock")
    if "switching" in d:
        switch = d["switching"]
        require(isinstance(switch, dict) and switch.get("from") in ("off", "shadow", "active")
                and switch.get("to") in ("off", "shadow", "active")
                and d["mode"] in (switch["from"], switch["to"]) and valid_time(switch.get("at"), now),
                "invalid-switch")
    sources = d.get("quota_providers", {})
    require(isinstance(sources, dict) and all(matches(AGENT, name) and nonempty(p)
            for name, p in sources.items()), "invalid-quota-providers")
    untested, unread, refs = d.get("untested", []), d.get("unread"), d.get("unread_refs")
    require(isinstance(untested, list) and all(matches(AGENT, who) for who in untested) and (unread is None
            or isinstance(unread, dict) and matches(AGENT, unread.get("by")) and positive(unread.get("n"))
            and all(valid_time(unread.get(k), now) for k in ("first", "second")[:unread["n"]])), "invalid-readers")
    require(refs is None or isinstance(refs, list) and all(isinstance(x, list) and len(x) == 2 and isinstance(x[0], str)
            and valid_time(x[1], now) for x in refs), "invalid-readers")
    stops, team = d.get("limit_stops", {}), d.get("team_limit")
    when = lambda value: type(value) in (int, float) and math.isfinite(value) and value > 0  # a reset is still to come
    require(isinstance(stops, dict) and all(matches(AGENT, who) and isinstance(stop, dict) and when(stop.get("until"))
                                            and valid_time(stop.get("at"), now)
                                            and all(stop.get(k) is None or isinstance(stop[k], str) for k in ("reset", "reason", "provider"))
                                            for who, stop in stops.items())
            and (team is None or isinstance(team, dict) and when(team.get("until"))
                 and ("sticker_until" not in team or when(team["sticker_until"])
                      and abs(team["sticker_until"] - team["until"]) < RESET_JITTER)), "invalid-limit-stops")
    notices = d.get("limit_notices", {})
    require(isinstance(notices, dict) and all(
        matches(AGENT, who) and isinstance(last, dict) and when(last.get("reset")) and valid_time(last.get("stamp"), now)
        and (last.get("at") is None or valid_time(last["at"], now))
        and (last.get("provider") is None or nonempty(last.get("provider"))) and isinstance(last.get("windows"), dict)
        and all(nonempty(name) and when(at) for name, at in last["windows"].items())
        for who, last in notices.items()), "invalid-limit-notices")
    read_by, limit_sent, seen = d.get("read_by", []), d.get("limit_sent", {}), d.get("seen_to", {})
    require(isinstance(read_by, list) and all(matches(AGENT, who) for who in read_by) and isinstance(limit_sent, dict)
            and all(matches(AGENT, who) and isinstance(times, list) and all(valid_time(at, now) for at in times)
                    for who, times in limit_sent.items())
            and isinstance(seen, dict) and all(matches(AGENT, who) and valid_time(at, now) for who, at in seen.items()),
            "invalid-readers")
    check_events(d["events"], now)
    pinned, recipients = set(), set()
    for ref, batch in d["pending"].items():
        require(isinstance(batch, dict) and re.fullmatch("bw-[0-9a-f]{16}", ref) and batch.get("ref") == ref
                and matches(AGENT, batch.get("target")) and batch["target"] not in recipients
                and ("rested_coordinator" not in batch or type(batch["rested_coordinator"]) is bool)
                and valid_time(batch.get("at"), now) and isinstance(batch.get("keys"), list)
                and batch["keys"], "invalid-pending")
        recipients.add(batch["target"])
        for key in batch["keys"]:
            require(isinstance(key, str) and key not in pinned and key in d["events"], "invalid-pending")
            e = d["events"][key]  # one left with the owner is on its way to the coordinator after all (advance)
            require(e["state"] in ("detected", "sent", "acknowledged") or e["state"] == "owner" and e["route"] == "coordinator",
                    "invalid-pending")
            pinned.add(key)
        counts = collections.Counter(d["events"][key]["code"] for key in batch["keys"])
        require(batch.get("counts") == counts, "invalid-pending")
    check_saved_recipients(d)


def read_owner(path, board, patrol=None, *, allow_retired=False):
    private(path)
    s = read(path)
    require(isinstance(s, dict) and s.get("board") == board, "not-enrolled")
    retired = allow_retired and s.get("phase") == "retired" and "secret" not in s
    require(retired or s.get("phase") == "ready", "not-enrolled")
    targets = s.get("targets")
    require(positive(s.get("id")) and positive(s.get("project_id"))
            and matches(AGENT, s.get("name")) and valid_targets(targets)
            and matches(AGENT, s.get("coordinator")) and s["coordinator"] in targets and s["name"] not in targets
            and s["id"] not in targets.values()
            and isinstance(s.get("root"), str) and Path(s["root"]).is_absolute()
            and isinstance(s.get("created"), str) and s["created"]
            and s.get("scope") == "instance" and nonempty(s.get("instance")) and "project" not in s
            and (retired or matches("[0-9a-f]{64}", s.get("secret")))
            and positive(s.get("port")) and s["port"] <= 65535
            and positive(s.get("interval")) and 60 <= s["interval"] <= 3600
            and positive(s.get("timeout")) and 60 <= s["timeout"] <= 86400, "invalid-owner")
    if patrol is not None:
        require(valid_targets(patrol.get("targets")) and all(s[k] == patrol.get(k)
                for k in ("interval", "timeout", "root", "created", "scope", "instance", "targets")),
                "invalid-owner")
        check_saved_recipients(patrol)
    return s


def delivery_health(b):
    health = b.dashboard("/api/mail-watcher-health")
    require(isinstance(health, dict) and health.get("watcher_running") is True and
            health.get("status") in ("green", "yellow") and health.get("signal_sessions_known") is True
            and not health.get("error") and health.get("ok", True) is True, "mail-delivery-health")
    for key in HELD:
        require(isinstance(health.get(key), list) and all(isinstance(n, str) and n for n in health[key]),
                "invalid-delivery-health")
    return health


def can_receive(b, name, member, live, health, identity, *, turn=False):
    """Whether a notice reaches this member now. ``turn``: a member in a turn counts too, as its harness keeps the
    notice (any Mail, in fact) and reads it once the turn ends."""
    row = live.get(name) or {}
    observation = row.get("observation")
    # One that a usage limit stopped is at its prompt; once that limit is reset, a notice begins its next turn.
    state = "wait" if b.limit_over(row) is not None else row.get("act_state")
    return (member.get("desired") == "active" and member.get("wake", "normal") == "normal"
            and row.get("mail_instance_id") == identity["instance"]
            and positive(row.get("mail_agent_id"))
            and ("targets" not in identity or row["mail_agent_id"] == identity["targets"].get(name))
            and isinstance(observation, dict) and observation.get("state") == "observed"
            and row.get("running") is True and state in (("wait", "work") if turn else ("wait",))
            and row.get("mail_linked") is True and not b.retired_in_mail(row) and not b.without_mail(row)
            and not row.get("provider_stall") and all(name not in health[k] for k in HELD))


def comparison(b, folder, board, members, plan, rounds):
    # A coordinator's ACK or outside --ack can invalidate a warning without changing rounds.json.
    return (board, members, plan, rounds, b.read_json(folder/"acks.json", {}),
            b.read_json(folder/"outside.json", {}))


def incidents(items):
    """The board displays groups. Acknowledgements belong to individual messages and buckets."""
    for item in items:
        if item["code"] == "outside":
            for number in item["ids"]:
                yield dict(item, key="outside:%s" % number)
        elif item["code"] == "quota_low":
            for bucket in item["buckets"]:
                yield dict(item, key="quota:%s:%s" % (item["provider"], bucket))
        elif item["code"] == "unanswered":  # one for each member: a key with a post's number raised another each time one was taken off
            # The posts it tells of, as the board lists them (or, from a board that lists none, the one in its key).
            number = item["key"].split(":", 2)[2:]
            told = item.get("ids") or ([int(number[0]) if number[0].isdigit() else number[0]] if number else [])
            yield dict(item, key=item["agent"] + ":unanswered", ids=list(told))
        else:
            yield item


def needs_log(item, unreadable):
    code, name = item["code"], item["agent"]
    if code == "log_unreadable" or not code.startswith(("run_", "log_")):
        return False
    # The suffix is the run name, or the timestamp for an unnamed failed run.
    parts = item["key"].split(":", 2)
    run = parts[2] if len(parts) == 3 else ""
    return ((name, run) in unreadable
            or code == "run_failed" and run.isdigit() and (name, "") in unreadable)


def unobserved(previous, rows, roster, quotas, providers=(), handled=(), unreadable=()):
    """Keep the original id and deadline when a condition could not be observed."""
    unread = {row["agent"] for row in rows if row.get("compactions_known") is False}
    # An expected provider missing entirely is like a partial response with no readings.
    partial = {provider: set() for provider in providers if provider}
    unknown = set()
    for quota in quotas or ():
        provider = quota["provider"]
        unknown.update((provider, str(bucket)) for bucket in quota.get("unknown", ()))
        if (quota.get("partial") or quota.get("degraded")
                or quota.get("status") in ("unavailable", "stale", "partial", "degraded")):
            observed = {str(bucket["id"]) for bucket in quota["buckets"] if bucket.get("id") is not None}
            if type((quota.get("balance") or {}).get("is_available")) is bool:
                observed.add("balance")
            partial[provider] = observed
        else:
            partial.pop(provider, None)
    retained = set()
    for event in previous:
        agent, code = event["agent"], event["code"]
        desired = roster.get(agent, {}).get("desired")
        if desired == "left":
            continue
        if (desired == "paused" or (code == "compacted" and agent in unread) or needs_log(event, unreadable)
                or code == "eta_passed" and any(who == agent for who, _ in unreadable)):
            retained.add(event["key"])
        elif code == "outside" and event["key"].partition(":")[2] not in handled:
            # The pair API only returns its latest 200 messages. An older one can
            # leave this window without being adopted or acknowledged.
            retained.add(event["key"])
        elif code == "quota_low":
            _, provider, bucket = event["key"].split(":", 2)
            if (provider, bucket) in unknown or provider in partial and bucket not in partial[provider]:
                retained.add(event["key"])
    return retained


def scan(b, name, s=None, active=False, previous=(), mark_mode=None, quota_providers=None, *, seen=False, later=None, limits=None,
         stops=None, notices=None):
    """The marks found and who can be told now. ``later`` (a set) takes those whose turn is all that is in the way,
    ``limits`` (another) those that a usage limit stopped which is reset soon. ``stops``: our record of the members a
    usage limit stopped (limit_stops), brought up to date."""
    pin, folder, board, members, plan, rounds = snapshot(b, name, s)
    mark_mode = "active" if active else mark_mode
    if mark_mode:
        require_mark(b, folder, s, mark_mode)
    targets = s["targets"] if s else None
    first_live = checked_live(b, board, members, pin["instance"], targets)
    raw_live = {k: dict(v) if isinstance(v, dict) else v for k, v in first_live.items()} if stops else first_live
    live = stops_held(b, stops, first_live, members["members"], plan_acted(b, folder) if stops else None, notices)
    health = delivery_health(b)
    if active:
        b.note_runs(folder)
        pin, folder, board, members, plan, rounds = snapshot(b, name, s)
    compare = comparison(b, folder, board, members, plan, rounds)
    items, rows, live, read_ok, quota = b.scan_rounds(
        name, pin["coordinator"], folder, board, members, plan, rounds,
        live=live, record=False, health=health, complete=True, seen=seen)
    require(live is not None and read_ok, "incomplete-board-scan")
    require(not rounds.get("quota") or quota is not None, "quota-unavailable")
    # Re-read the roster even on a quiet scan, before resolving or recording any event.
    acted = {row["agent"]: row.get("acted_at") or 0 for row in rows}
    held = set(stops or {})
    latest = b.limits_back(stops_held(b, stops, checked_live(b, board, members, pin["instance"], targets),
                                    members["members"], acted, notices), members)
    resumed = held.difference(stops or {})
    if resumed:  # the first look did not have this round's posts yet: re-evaluate rows & live without stale stalls
        live = stops_held(b, dict(stops or {}), raw_live, members["members"], acted, notices)
        items, rows, live, read_ok, quota = b.scan_rounds(
            name, pin["coordinator"], folder, board, members, plan, rounds,
            live=live, record=False, health=health, complete=True, seen=seen)
        require(live is not None and read_ok, "incomplete-board-scan")
        require(not rounds.get("quota") or quota is not None, "quota-unavailable")
    stops_noted(b, stops, latest, members["members"])
    handled = b.handled_outside(folder)
    current = snapshot(b, name, s)
    require(current[0] == pin and comparison(b, *current[1:]) == compare, "board-changed-during-scan")
    if mark_mode:
        require_mark(b, folder, s, mark_mode)
    roster = members["members"]
    limits = set() if limits is None else limits
    limits.update(who for who, member in roster.items() if member.get("desired") == "active" and b.limit_soon(latest.get(who)))
    found, ready = {}, set()
    prior = quota_providers or {}
    current_providers = {}
    if rounds.get("quota"):
        for who, member in roster.items():
            if member.get("desired") != "left":
                row = live.get(who) or {}
                provider = b.quota_of(row)
                # A known program may have no quota, e.g. a local model.
                if provider is None and not nonempty(row.get("harness_kind")) and not nonempty(row.get("program")):
                    provider = prior.get(who)
                if provider:
                    current_providers[who] = provider
    if quota_providers is not None:
        quota_providers.clear()
        quota_providers.update(current_providers)
    unreadable = {(row["agent"], f.get("run") or "") for row in rows for f in row["flags"]
                  if f["code"] == "log_unreadable"}
    unavailable_logs = {who for who, _ in unreadable}
    # A vanished PID establishes that the run ended, but its unreadable log
    # leaves the outcome for review. A recorded run_failed is already known.
    review = {who + ":run_ended" + (":" + run if run else "") for who, run in unreadable}
    unknown = {"quota:%s:%s" % (q["provider"], bucket) for q in quota or () for bucket in q.get("unknown", ())}
    previous = tuple(previous)
    retained = unobserved(previous, rows, roster, quota, current_providers.values(), handled, unreadable)
    # The whole team at rest, as read last: somebody may have begun to work since the first look.
    still = b.standstill(folder, board, members, plan, latest)
    if not (still and still["still"]) or limits:  # a team that a limit stopped goes on once it is over
        items = [x for x in items if x["code"] != "standstill"]
    # Nothing has come of anyone's work since a standstill we know: the same one goes on, though the coordinator looks at it
    # (its own turn does not end it), or took a run that was over off the roster (whose end was the last thing to happen).
    same = [e["stamp"] for e in previous if still and still["held"] and e["code"] == "standstill" and e["stamp"] >= still["moved"]]
    if same or still and still["still"] is None:  # or it cannot be told now
        retained.add("standstill")
    if same:
        items = [dict(x, at=max(same)) if x["code"] == "standstill" else x for x in items]
    for old in previous:
        who = old["agent"]
        # A run that is over stays so, though its mark rests while its member is at work: it may be seeing to it.
        if old["code"] in ("run_ended", "run_exited") and same_run(b, old, roster):
            retained.add(old["key"])
        # Told early to go on, it has not moved since: a look without a reading of its limits does not end that. Its
        # deadline goes on, to the coordinator and the owner.
        elif (old["code"] == "limit_over" and old.get("limit_evidence") and old.get("limit_reset") is not None
                and roster.get(who, {}).get("desired") == "active" and time.time() < old["limit_reset"] and (live.get(who) or {}).get("stall_at") == old["stamp"]
                and b.limit_reset(live[who]) == old["limit_reset"]):
            retained.add(old["key"])
        # Whether this member rests cannot be told now, and the task is as it was.
        elif (old["code"] in ("not_begun", "idle_work") and roster.get(who, {}).get("desired") == "active"
                and None in [(live.get(who) or {}).get(k) for k in ("running", "act_state", "last_active")]):
            code, tasks = b.work_in_hand(b.normal_plan(plan), who, time.time())
            if code == old["code"] and old["key"].split(":", 2)[2] in {task["id"] for task in tasks}:
                retained.add(old["key"])
    for row in rows:
        who = row["agent"]
        if not {f["code"] for f in row["flags"]} & UNAVAILABLE:
            def reached(turn):
                return all(can_receive(b, who, roster[who], look, health, s or pin, turn=turn) for look in (live, latest))
            if not row["turn"] and reached(False):
                ready.add(who)
            elif later is not None and reached(True):
                later.add(who)
        if row.get("missed") and roster[who].get("desired") != "left":
            # Each post it left unanswered: its matter (one for each member) goes on while one of those it told of waits (kept).
            retained.update("%s:unanswered:post:%s" % (who, number) for number in row["missed"].get("ids") or [row["missed"]["id"]])
        # In a turn the board's arrow describes the turn, hiding any underlying review instruction.
        for flag in row["flags"]:
            # Not a run that is over: its member is told, and told of its own post.
            if flag.get("posted") and flag["code"] not in ("run_ended", "run_exited") or flag["code"] == "eta_passed" and flag.get("tail"):
                suffix = flag.get("task") or flag.get("run")
                review.add("%s:%s" % (who, flag["code"]) + (":" + str(suffix) if suffix else ""))
    # With the whole plan done nobody needs the rules again: a summary waits until there is work again. Not one that has
    # been told, which is still to go on the board's record: by a notice, or in its member's own answer (said, which
    # leaves its state alone: closed here, it never went on the record and came back with the next task, O14).
    told = {(old["key"], old["stamp"]) for old in previous
            if old["code"] == "compacted" and (old["state"] != "detected" or old.get("said"))}
    over = b.plan_finished(plan)
    for x in incidents(items):
        agent, code = x["agent"], x["code"]
        require(re.fullmatch("[a-z_]+", code), "unexpected-flag")
        if agent and roster[agent].get("desired") in ("paused", "left"):
            continue
        if code == "compacted" and over and (x["key"], event_stamp(x, roster)) not in told:
            continue
        if x["key"] in unknown:
            continue
        # A worker in a turn, or a recent report to inspect, must not receive a blind nudge.
        in_turn = (agent != pin["coordinator"] and live.get(agent, {}).get("running") is True
                   and live[agent].get("act_state") == "work")
        direct = (code in DIRECT and x["key"] not in review
                  and not (code == "eta_passed" and agent in unavailable_logs)
                  and ((x["kind"] == "wake" and (not x.get("arrow") or code in ("run_ended", "run_exited"))) or in_turn))
        route = "owner" if x["kind"] == "owner" else "direct" if direct else "coordinator"
        stamp = event_stamp(x, roster)
        if code == "limit_over" and b.limit_over(latest.get(agent)) != stamp:
            continue  # even a notice to the coordinator needs the member's stop to agree on both looks
        found[digest([x["key"], stamp])] = seen_now = dict(agent=agent, code=code, route=route, key=x["key"],
                                                           stamp=stamp, action=x["action"])
        if code == "limit_over":
            row = live[agent]
            seen_now.update(limit_reset=b.limit_reset(row), limit_provider=b.quota_of(row),
                            limit_evidence=row.get("limit_evidence"))
        if code == "unanswered":
            seen_now["ids"] = list(x.get("ids") or ())
        if code in ("stalled", "on_prompt"):  # whether a usage limit stopped it, as the board tells, and when it goes on
            seen_now.update(limit=bool(x.get("limit")), until=x.get("until"))
        if code in ("status_mismatch", "unplanned_work"):
            seen_now["began"] = b.last_agreed(plan, agent, roster[agent], b.read_history(folder))
        if code == "compacted":  # since when it has been at work, as far as we saw; None: it rests
            seen_now["began"] = next((row.get("working_since") for row in rows if row["agent"] == agent), None)
        if code == "compacted" and targets and agent not in targets:  # we may not write to it: the coordinator asks it
            seen_now["action"] = ("%s's conversation was summarized, and the watcher may not mail it: ask it to read "
                                  "`orrery-board skill` and its own line of `orrery-board status %s` again" % (agent, name))
    # An outside message can fall off the pair API's last page. Keep its
    # deadline running until the board records an acknowledgement or adoption.
    for old in previous:
        if old["code"] == "outside" and old["key"] in retained:
            key = digest([old["key"], old["stamp"]])
            if key not in found:
                found[key] = {k: old[k] for k in ("agent", "code", "key", "stamp", "route", "action")}
    return found, ready, compare, retained


LIMIT_MOVED = 120  # seconds of a member's own activity after its stop that say it went on
LIMIT_ACT_GRACE = 5  # seconds after stall_at, guarding against sub-second truncation on same-turn board actions


def plan_acted(b, folder):
    """Latest plan-history timestamp per actor (epoch), for checks that have not fetched posts yet."""
    read_history = getattr(b, "read_history", None)
    if not callable(read_history):
        return {}
    acted = {}
    for entry in read_history(folder) or ():
        if not isinstance(entry, dict):
            continue
        who = entry.get("by")
        at = b.epoch(entry.get("at") or "") if who else None
        if at:
            acted[who] = max(acted.get(who, 0), at)
    return acted


def stops_held(b, stops, live, roster, acted=None, notices=None):
    """The dashboard's rows, with its word on a usage limit put back where it has let it go: it says a member is stalled no
    more 24 hours on, or once a mail reaches it (ORRERY's STALLED_MAX_AGE), though the limit holds (a week's, vvc 12-25).
    The Board then tells the rest as for any it still sees stopped: its matter, its reset, one that comes early
    (limits_back), the word to go on, each under the key it has. ``stops``: our record of them (stops_noted), from which
    goes whoever has worked since, was started anew (switched to another model, say), draws on another provider now, or
    is no longer active."""
    if not stops and not notices:
        return live
    rows, now = dict(live), time.time()
    for who in list(stops or {}):
        row, stop = rows.get(who) or {}, stops[who]
        state, last, made = row.get("act_state"), row.get("last_active"), row.get("created")
        # A short turn can fall between looks. Without a bound transcript, accept an action by the member
        # itself on the board. A terminal touch, an automatic round or another person's edit says nothing.
        updated = roster.get(who, {}).get("self_updated_at")
        own = max((acted or {}).get(who, 0), (b.epoch(updated) or 0) if updated else 0)
        moved = (state == "work" and row.get("work_by") != "activity"
                 or state == "wait" and not row.get("by_turns") and stop["at"] + LIMIT_ACT_GRACE < own <= now
                 or row.get("by_turns") and type(last) in (int, float) and last > stop["at"] + LIMIT_MOVED
                 or type(made) in (int, float) and made > stop["at"] or bool(row) and b.quota_of(row) != stop.get("provider"))
        if roster.get(who, {}).get("desired") != "active" or moved:
            del stops[who]
            continue
        if state == "stalled" and type(row.get("stall_at")) in (int, float) and row["stall_at"] > stop["at"]:
            del stops[who]  # a later stop has to establish its own reset, even if quotas are unavailable
            continue
        if state == "wait" and row.get("running") is True:
            rows[who] = row = dict(row, act_state="stalled", stall_reason_code="usage_limit", stall_at=stop["at"],
                                   stall_reason=stop.get("reason") or "the last turn stopped at the usage limit")
            if stop.get("reset"):
                row["stall_reset"] = stop["reset"]
            else:
                row.pop("stall_reset", None)
        # The dashboard can still show that same stop. Use the saved time only in the absence of a
        # dated reset or a newer exhaustion reading, without changing the dashboard's row.
        if (row.get("act_state") == "stalled" and row.get("running") is True
                and row.get("stall_reason_code") == "usage_limit" and row.get("stall_at") == stop["at"]
                and b.limit_reset(row) is None):
            rows[who] = dict(row, held_until=stop["until"])
            if now >= stop["until"] + TEAM_GRACE and b.limit_until(row, now=now) is None:
                rows[who]["limit_back"] = True
    # The new turn can clear the saved stop before it stalls again. Keep the evidence
    # behind the last delivered notice separately, including across a watcher restart.
    for who, last in (notices or {}).items():
        row = rows.get(who) or {}
        if last["windows"] and row.get("act_state") == "stalled":
            rows[who] = dict(row, limit_notice=last)
    return rows


def stops_noted(b, stops, live, roster):
    """Note who a usage limit stopped, by the dashboard's word (or ours, put back), and till when."""
    for who, member in roster.items() if stops is not None else ():
        row = live.get(who) or {}
        if member.get("desired") != "active" or row.get("act_state") != "stalled":
            continue
        until = b.limit_until(row) if row.get("stall_reason_code") == "usage_limit" else None
        if until and type(row.get("stall_at")) in (int, float):
            stops[who] = dict(until=until, at=row["stall_at"], reset=row.get("stall_reset"), reason=row.get("stall_reason"), provider=b.quota_of(row))
        elif row.get("stall_reason_code") != "usage_limit":
            stops.pop(who, None)  # an error stopped it since


def add_history(d, **entry):
    """Before any old v3 history falls off, carry forward the same evidence that our lookups still see in it.
    Older installations may already have kept part of it separately. Count overlapping sends only once."""
    if d.get("targets") and not (d.get("history_indexed") and {"read_by", "limit_sent", "seen_to"} <= d.keys()):
        readers, sends, seen = set(d.get("read_by", [])), collections.defaultdict(list), d.setdefault("seen_to", {})
        taken = set()
        for h in d["history"]:
            who, agent, at = h.get("target"), h.get("agent"), h.get("at")
            if h.get("state") == "acknowledged" and matches(AGENT, who):
                readers.add(who)
            if not matches(AGENT, agent) or type(at) not in (int, float) or not math.isfinite(at) or at <= 0:
                continue
            if h.get("state") == "sent" and h.get("code") == "limit_over":
                sends[agent].append(at)
            if h.get("code") == "unanswered" and nonempty(h.get("id")):
                key = agent, h["id"]
                if h.get("state") == "acknowledged":
                    taken.add(key)
                elif h.get("state") == "resolved" and key in taken:
                    seen[agent] = max(seen.get(agent, 0), at)
        d["read_by"] = sorted(readers)
        told = d.setdefault("limit_sent", {})
        for agent, times in sends.items():
            all_times = collections.Counter(times) | collections.Counter(told.get(agent, []))
            told[agent] = sorted(all_times.elements())[-LIMIT_WORDS:]
        d["history_indexed"] = True
    d["history"] = (d["history"] + [entry])[-200:]


def record(d, event, phase, now):
    # What the 200 lines of history would forget once others pushed them out (O12): who has taken a notice up, when a
    # member was last told its usage limit was over (the last LIMIT_WORDS times), and when a reader last saw a member's
    # unanswered posts to their end.
    who, agent = event.get("target"), event.get("agent")
    detail = {}
    if event.get("code") == "limit_over" and phase in ("detected", "sent"):
        detail = {k: event[k] for k in ("limit_reset", "limit_provider", "limit_evidence") if event.get(k) is not None}
    add_history(d, id=event["id"], state=phase, at=now, agent=agent, code=event.get("code"),
                target=who, ref=event.get("ref"), mid=event.get("mid"), **detail)
    if phase == "acknowledged" and who:
        d["read_by"] = sorted(set(d.get("read_by") or ()) | {who})
    if phase == "sent" and event.get("code") == "limit_over" and agent:
        told = d.setdefault("limit_sent", {})
        told[agent] = ([at for at in told.get(agent, []) if now - at < 6 * 3600] + [now])[-LIMIT_WORDS:]
        if event.get("limit_reset") is not None:
            d.setdefault("limit_notices", {})[agent] = dict(
                provider=event.get("limit_provider"), reset=event["limit_reset"], stamp=event["stamp"], at=now,
                windows=(event.get("limit_evidence") or {}).get("windows", {}))
    if phase == "resolved" and event.get("code") == "unanswered" and event.get("state") == "acknowledged" and agent:
        seen = d.setdefault("seen_to", {})
        seen[agent] = max(seen.get(agent, 0), now)
    event.update(state=phase, since=now)


def resolve_absent(d, found, now, retained):
    """A complete shadow scan can close old events but must never open or send one."""
    events = d["events"]
    pinned = {k for batch in d["pending"].values() for k in batch["keys"]}
    for key in list(events):
        if key not in found and key not in pinned and not kept(events[key], retained):
            record(d, events.pop(key), "resolved", now)
    return pinned


def kept(e, retained):
    """Whether an event that a look did not see goes on (``retained``, from scan): a member's matter of posts left unanswered
    while one of those it told of waits, any other while its key is there."""
    if e["code"] == "unanswered" and e["key"] == e["agent"] + ":unanswered":
        return any("%s:unanswered:post:%s" % (e["agent"], number) in retained for number in e.get("ids") or ())
    return e["key"] in retained


def lasting(e, now):
    """Whether a new matter may be told: at once, or, of a kind that is often half of a change, once it has lasted."""
    began = e.get("began") or e["since"]
    if began > now + SETTLE:  # a time that has yet to come: a clock was put back. A little ahead: changed since this look began
        began = e["since"]
    return e["code"] not in PASSING or now - began >= SETTLE


def never_read(d):
    """The recipients whose first take is not on record: whether they can read our notices is still to be seen."""
    return sorted(set(d["targets"]) - set(d.get("read_by") or ())
                  - {h.get("target") for h in d["history"] if h.get("state") == "acknowledged"})


def limit_told(d, agent, now):
    """How often within six hours ``agent`` was told that its usage limit was over: by the record kept for it, or the history
    (a record from before that was kept)."""
    kept = [at for at in (d.get("limit_sent") or {}).get(agent, []) if now - at < 6 * 3600]
    return max(len(kept), sum(h.get("agent") == agent and h.get("code") == "limit_over" and h.get("state") == "sent"
                              and now - h["at"] < 6 * 3600 for h in d["history"]))


def reset_due(d, e):
    """The quoted reset gets one notice even if early attempts filled the six-hour budget.
    Old patrols retain send times but no window, so a send after the reset still counts.
    Not past LIMIT_WORDS quoted resets in six hours: a limit quoted anew at every try is the owner's to see to."""
    reset, agent = e.get("limit_reset"), e["agent"]
    if reset is None or e.get("stamp") != reset:
        return False
    sent = [h for h in d["history"] if h.get("code") == "limit_over" and h.get("agent") == agent and h.get("state") == "sent"]
    return (not any(at >= reset for at in [*d.get("limit_sent", {}).get(agent, ()), *(h["at"] for h in sent)])
            and sum(h.get("limit_reset") is not None and h["at"] >= h["limit_reset"] and reset - h["at"] < 6 * 3600
                    for h in sent) < LIMIT_WORDS)


def test_notices(d, s, members):
    """A matter for each recipient that has yet to take a notice up (untested): there is nothing in it to do, and taking it
    shows that a notice gets there, and its receipt back, before anything depends on that. Not taken, it goes the way of
    any other matter: to the coordinator, then to the owner. (Its route is not "direct", though its recipient comes first:
    the version before this one refuses a record with a direct matter it does not know, should it be put back.)"""
    found = {}
    for who in d.get("untested", ()):
        if who in s["targets"] and members["members"].get(who, {}).get("desired") == "active":
            key, stamp = who + ":test_notice", s["targets"][who]
            found[digest([key, stamp])] = dict(
                agent=who, code="test_notice", route="coordinator", key=key, stamp=stamp,
                action="a test: %s has nothing to do but take this notice. If you are not %s, it has not taken its own: ask it to, "
                       "and tell the owner if it cannot" % (who, who))
    return found


def small_matters_back(d, now):
    """What a version before left with the owner, though it is the board's bookkeeping, is the coordinator's again:
    whether this look could see it or not."""
    pinned = {k for batch in d["pending"].values() for k in batch["keys"]}
    for key, e in d["events"].items():
        if e["state"] == "owner" and e["code"] in MINOR and key not in pinned:
            record(d, e, "sent" if e.get("ref") else "detected", now)


def advance(d, found, ready, cfg, now, retained=(), later=(), limits=(), quiet=(), stopped=()):
    """Reconcile a complete observation, without submitting Mail. ``limits``: members a usage limit stopped that is reset
    soon. What is theirs waits for that, and does not go to the owner, who could do nothing about it. ``quiet``: members
    the roster keeps bcc-only, whom nothing wakes. ``stopped``: members a usage limit stopped, however far off its reset:
    their test notices wait, and why is known."""
    events, delay = d["events"], d["timeout"]
    small_matters_back(d, now)
    pinned = resolve_absent(d, found, now, retained)
    # A later incident for a blocked target must still reach its escalation deadline.
    blocked = {batch["target"] for batch in d["pending"].values()}
    observed = ready | set(later)  # knowing the reader's state is separate from sending to it
    ready, later = ready - blocked, set(later) - blocked
    groups, riders, aside = collections.defaultdict(list), collections.defaultdict(list), collections.defaultdict(list)
    co = cfg["coordinator"]
    # Past a deadline, a coordinator that is only in a turn is told all the same (it reads the notice when the turn
    # ends). Taking a busy one for an absent one left the event with the owner, and the coordinator never heard of it.
    reachable, soon = co in ready or co in later, co in limits
    for key, obs in sorted(found.items()):
        if key not in events and obs.get("limit_reset") is not None:
            last = d.get("limit_notices", {}).get(obs["agent"])
            if (last and last["stamp"] == obs["stamp"] and last["reset"] == obs["limit_reset"]
                    and last.get("provider") == obs.get("limit_provider")):
                continue  # a missing reading cannot create a second delivery of the same reset
        if obs.get("ids") and key in events and key not in pinned and events[key]["state"] != "detected":
            told, state = events[key].get("ids") or obs["ids"], events[key]["state"]
            if not set(told) & set(obs["ids"]):
                # None of the posts it told of is left: it is over. What woke the member since is another matter, told to nobody yet.
                record(d, events.pop(key), "resolved", now)
            elif state not in ("sent", "escalated"):  # not taken up yet, it shows its reader those of now
                obs = dict(obs, ids=told)
        if key not in events:
            # An incident id is unique across recurrences. Never reuse an old ACK.
            events[key] = dict(obs, id=secrets.token_hex(8))
            record(d, events[key], "detected", now)
        e = events[key]
        if e["code"] == "limit_over" and key in pinned:
            continue  # a manual delivery confirmation must retain the reading that prompted this send
        if (e["state"] == "owner" and e["code"] == "limit_over" and not e.get("mid")
                and e.get("target") == co and reset_due(d, obs)):
            # An older watcher may have handed this very reset to the owner solely because
            # it had sent three early notices. No recipient was actually told of the reset.
            e.pop("target")
            record(d, e, "detected", now)
        if e["route"] == "coordinator" and obs["route"] == "direct":
            obs = dict(obs, route="coordinator")
        e.update(obs)
        if key in pinned or e["state"] == "dismissed":
            continue
        if e.get("said"):
            continue  # said in the answer to its reader's own command (the board's tell_matters): that was its once
        minor = e["code"] in MINOR
        # Only the member itself can read the rules again, so this has no deadline. It is told in the middle of a turn
        # too: a turn may last for hours, and what it has forgotten it needs right then.
        itself = e["code"] == "compacted" and e["agent"] in cfg["targets"]
        age = max(0, now-e["since"])
        if e["state"] == "owner":
            # The owner got it because the coordinator could not be reached then: it is told once it can be. Not what
            # only a person can do, nor what the coordinator has had already.
            if e["route"] == "owner" or e.get("target") == co or not reachable:
                continue
            target = co
        elif e["state"] == "detected":
            if e["route"] == "owner":
                if e["code"] != "stalled" or e["agent"] not in limits:
                    record(d, e, "owner", now)
                continue
            if e["code"] == "limit_over" and limit_told(d, e["agent"], now) >= LIMIT_WORDS and not reset_due(d, e):
                record(d, e, "owner", now)  # told time and again, it stops at once: what stops it is not what was read
                e["target"] = co  # nor does the coordinator get it, once it can be reached: it would only be told a fourth time
                continue
            if not lasting(e, now):
                continue
            if e["code"] == "unanswered":
                # Its reader has just seen to this member's posts: what came since waits a while, and its deadline as long.
                age = min(age, now - ACK_QUIET - seen_to(d, e["agent"], e["since"] - ACK_QUIET))
                if age < 0:
                    continue
            own = e["route"] == "direct" or itself or e["code"] == "test_notice"  # its member's to hear of first
            target = e["agent"] if own and e["agent"] in cfg["targets"] else co
            if e["code"] == "test_notice":
                if target in observed or target in limits or target in quiet or target in stopped:
                    # why it waits is known (troubles)
                    e["held"], e["unseen"] = now, 0
                    e.pop("unseen_since", None)
                else:  # its reader's state could not be told this look: the looks in a row that could not, and since when (troubles)
                    e["unseen"] = (e["unseen"] if type(e.get("unseen")) is int else 0) + 1
                    e.setdefault("unseen_since", now)
                if target not in ready:
                    continue  # the last check before delivery may still defer an observed reader
            if e["code"] == "compacted":
                # Told once its member has worked on for a while and has not used the board, which may mean that it forgot
                # the rules. One at rest is not woken for this alone: it hears of it with the next thing it is told.
                when = e["stamp"] if type(e["stamp"]) in (int, float) else e["since"]
                hears = target in later if itself else target in ready or age >= delay and target in later
                if e.get("began") and now - max(when, e["began"]) >= SUMMARY_WAIT and hears:
                    (groups if itself else riders)[target].append(key)
                elif now - when >= SUMMARY_WAIT and target in ready:
                    riders[target].append(key)
                continue
            if target not in ready:
                if age < delay:
                    continue
                target = co
                if not reachable:
                    if not minor and not soon:
                        record(d, e, "owner", now)
                    continue
        elif itself or minor and e.get("target") == co:
            # It has been told, and what is left is its own to settle. A notice that nobody took up told nothing, though:
            # its time up, such a small matter goes along with the next notice once more, and meanwhile waits for the
            # coordinator's own next command (the board's tell_matters).
            # One that came up from its member (escalated) is only said: a notice that waits to go out (pending) must hold
            # nothing in that state, for this version and the one before.
            if e["state"] in ("sent", "escalated") and not itself and not e.get("again") and age >= delay:
                (riders if e["state"] == "sent" else aside)[co].append(key)
            continue
        elif e["code"] == "test_notice" and e["agent"] in stopped:
            e["at_limit"] = True
            continue
        elif e["code"] == "test_notice" and e.get("at_limit"):
            # A whole regular interval can separate the last stopped look from the first
            # one that sees the reader back. Give it the full half-timeout from that look.
            if e["agent"] in observed:
                e.pop("at_limit")
                e["resumed_at"] = now  # keep the actual send time for read_up_to
            continue
        else:
            # One escalation per audience. Explicit ack buys more time, never equals resolution.
            if e["code"] == "test_notice" and e.get("resumed_at"):
                age = max(0, now - max(e["since"], e["resumed_at"]))
            limit = 2 * delay if e["state"] == "acknowledged" else delay / 2 if e["code"] == "test_notice" else delay
            if age < limit:
                continue
            if e.get("target") == co or not reachable:
                if not minor and not soon:
                    record(d, e, "owner", now)
                continue
            target = co
        small = target == co and e["code"] in RIDES and not (e["agent"] == co and e["route"] == "direct")
        (riders if small else groups)[target].append(key)
    # What has nothing to go along with yet is said, meanwhile, in the answer to its reader's own command (tell_matters).
    waiting = {target: sorted({*(() if target in groups else riders.get(target, ())), *aside.get(target, ())})
               for target in {*riders, *aside}}
    waiting = {target: keys for target, keys in waiting.items() if keys}
    if waiting:
        d["waiting"] = waiting
    else:
        d.pop("waiting", None)
    for target in set(riders) & set(groups):
        groups[target] += riders[target]
    for key in groups.get(co, ()):
        events[key]["route"] = "coordinator"
    return dict(groups)


def seen_to(d, who, default):
    """When a matter of the posts ``who`` left unanswered was last over after its reader had taken it up, or ``default``."""
    taken = {h.get("id") for h in d["history"]
             if h.get("state") == "acknowledged" and h.get("code") == "unanswered" and h.get("agent") == who}
    kept = (d.get("seen_to") or {}).get(who)  # what the history may have let go (record)
    return max([h["at"] for h in d["history"] if h.get("state") == "resolved" and h.get("id") in taken
                and type(h.get("at")) in (int, float)] + ([kept] if kept else []), default=default)


def make_batch(d, keys, target, now):
    events = [d["events"][k] for k in keys]
    return dict(ref="bw-"+secrets.token_hex(8), target=target, at=now, keys=keys,
                counts=dict(collections.Counter(e["code"] for e in events)),
                summarized=any(e["code"] == "compacted" and e["agent"] == target for e in events),
                limited=any(e["code"] == "limit_over" and e["agent"] == target for e in events),
                testing=any(e["code"] == "test_notice" and e["agent"] == target for e in events))


def to_take(batch):
    """What a notice only counts, for its reader to look up (take): all but what it says in words, its reader's own summary
    and usage limit."""
    counts = collections.Counter(batch["counts"])
    counts.subtract(code for said, code in (("limited", "limit_over"), ("summarized", "compacted")) if batch.get(said))
    return {code: n for code, n in sorted(counts.items()) if n > 0}


def accepted(d, ref, mid, now):
    batch = d["pending"].pop(ref)
    for k in batch["keys"]:
        e = d["events"][k]
        # Sent to the same reader again: a small matter whose notice nobody took up, going along once more (advance).
        again = e["state"] == "sent" and e.get("target") == batch["target"]
        escalated = e["state"] != "detected" and not again
        e.update(ref=ref, target=batch["target"], mid=mid)
        if again:
            e["again"] = True
        record(d, e, "escalated" if escalated else "sent", now)
    # A manual confirmation settles the same pending send. It belongs in the unread
    # sequence at its send time, even when the operator confirms it much later.
    if batch.get("rested_coordinator") and to_take(batch):
        one_more_unread(d, batch["target"], batch["at"], ref)


def one_more_unread(d, who, now, ref=None):
    """Count the notices that the coordinator has got at rest since it last took one up (the Board's notices_unread judges),
    and keep the newest UNREAD_REFS numbers and times. The total and the first two times still cover the whole row."""
    unread = d.get("unread") or {}
    refs = row_refs(d)
    if unread.get("by") != who:
        d["unread"], refs = dict(by=who, n=1, first=now), []
    else:
        unread["n"] += 1
        unread.setdefault("second", now)
    if ref and (refs is not None or d["unread"]["n"] > UNREAD_REFS):
        d["unread_refs"] = ((refs or []) + [[ref, now]])[-UNREAD_REFS:]
    else:
        d.pop("unread_refs", None)


def row_refs(d):
    """All the numbers and times for short rows, a bounded suffix for long ones. Older versions may leave neither."""
    refs, unread = d.get("unread_refs"), d.get("unread")
    if not refs or not unread:
        return None
    if unread["n"] > UNREAD_REFS:
        return refs if refs[0][1] >= unread["first"] else None
    return refs if len(refs) == unread["n"] and refs[0][1] == unread["first"] else None


def read_up_to(d, who, ref, sent=None):
    """``who`` took up the notice ``ref``: it, and the notices of its row of unread ones sent before it, are read; those sent
    after it are still unread. ``sent``: when it went, for a notice outside the row (in a turn, or passed on later). Taking
    up an old notice again, whose matters were over, said the two that came after it were read (O11). A row kept without
    the numbers: the whole of it, for a notice that went in it (its time was noted a moment after the notice's own)."""
    unread = d.get("unread") or {}
    if unread.get("by") != who:
        return
    refs = row_refs(d)
    if refs is not None:
        index = next((i for i, item in enumerate(refs) if item[0] == ref), None)
        if index is not None:
            left = refs[index + 1:]  # even two sent at the same time are ordered
        elif sent is None or sent < refs[0][1]:
            return  # cannot tell how many older ones remain outside the retained window
        else:
            left = [item for item in refs if item[1] > sent]
    elif unread["n"] > UNREAD_REFS:
        return  # a previous version discarded every number at the cap
    elif sent is not None and sent >= unread["first"] - 30:  # looks are a minute apart at least
        left = []
    else:
        return
    if left:
        d["unread"] = dict(by=who, n=len(left), first=left[0][1], **(dict(second=left[1][1]) if len(left) > 1 else {}))
        d["unread_refs"] = left
    else:
        d.pop("unread", None)
        d.pop("unread_refs", None)


def dispatch(m, s, d, path, target, keys, rested=True):
    batch = make_batch(d, keys, target, time.time())
    batch["rested_coordinator"] = bool(rested and target == s["coordinator"])
    ref = batch["ref"]
    d["pending"][ref] = batch
    save(path, d)
    try:
        mid = m.send(s, batch)
    except Exception:
        # Do not expose server errors, which may contain private fields.
        raise Stop("uncertain-delivery-"+ref) from None
    accepted(d, ref, mid, time.time())
    save(path, d)
    return dict(ref=ref, target=target, message_id=mid, counts=batch["counts"])


def eligible(b, target, s, compare, *, turn=False, stops=None, notices=None):
    current = snapshot(b, s["board"], s)
    rows = checked_live(b, current[2], current[3], s["instance"], s["targets"])
    live = b.limits_back(stops_held(b, dict(stops or {}), rows, current[3]["members"], notices=notices), current[3])
    health = delivery_health(b)
    current = snapshot(b, s["board"], s)
    require_mark(b, current[1], s, "active")
    if comparison(b, *current[1:]) != compare:
        raise BoardChanged("board-changed-before-send")
    return can_receive(b, target, current[3]["members"][target], live, health, s, turn=turn)


def rehearse(d, found, ready, cfg, now, retained, later, limits=()):
    """What active would have done with this look, kept in ``trial`` apart from the real events: for a shadow to be
    judged by. Nothing here is sent, waited for or acknowledged, and a switch to active starts without it."""
    # Carry over real deadlines, acknowledgements and dismissals once. A real
    # pending delivery pins its events and its recipient until it is settled.
    trial = usable_trial(d) or dict(events={k: trial_event(e) for k, e in d["events"].items()}, history=[])
    trial = dict(trial, pending=deepcopy(d["pending"]), timeout=d["timeout"])
    would = []
    for target, keys in sorted(advance(trial, found, ready, cfg, now, retained, later, limits).items()):
        for key in keys:
            e = trial["events"][key]
            again = e["state"] == "sent" and e.get("target") == target  # going along once more, as accepted() has it
            e["target"] = target
            if again:
                e["again"] = True
            record(trial, e, "sent" if e["state"] == "detected" or again else "escalated", now)
        would.append(dict(target=target, counts=dict(collections.Counter(trial["events"][k]["code"] for k in keys))))
    d["trial"] = {k: trial[k] for k in ("events", "history")}
    return would, sum(e["state"] == "owner" for e in trial["events"].values())


def record_failure(path, exc):
    # Never overwrite a pending send with a stale copy, even if saving the receipt failed.
    saved = read(path)
    if not isinstance(saved, dict):
        return  # leave unreadable state intact for the operator and guard
    failures = saved.get("failures", 0)
    saved.update(failures=failures+1 if type(failures) is int and failures >= 0 else 1,
                 error=str(exc) if isinstance(exc, Stop) else type(exc).__name__)
    save(path, saved)


def patrol(b, s, d, path, apply, why=None):
    """``why``: what brought this look forward (see stay). One that comes on top of the regular ones does not count when it
    fails."""
    if d["mode"] == "off":
        return emit(result="off")
    active = apply and d["mode"] == "active"
    require(not active or "switching" not in d, "finish-switch-with-off-or-shadow")
    then = time.time()
    at = stamped()  # the log is read later, beside the rounds' own times
    sent = []
    if apply:
        d["last_attempt"] = then
    try:
        return look(b, s, d, path, apply, active, then, at, sent, why)
    except Resting as exc:
        # Closed, or its rounds stopped: the work is over or paused, and there is nothing to report until it goes on.
        # The look did run, so it counts as one (the guard would take silence for a dead schedule).
        if apply:
            d.update(last_ok=time.time(), failures=0, error=None, resting=str(exc), shadow_ready=False)
            save(path, d)
        emit(at=at, result="resting", mode=d["mode"], reason=str(exc), sent=sent, uncertain=len(d["pending"]), **because(why))
    except (Exception, SystemExit) as exc:
        if apply and why in REGULAR:
            record_failure(path, exc)
        raise


def note_summaries(b, folder, board, d, keys):
    """Put on the board's record who has been told that its conversation was summarized, by us or by the coordinator that
    took it on, so that nobody tells it again. Only a look does this, on the board it has just checked. Not on record
    (the board changed, or its folder cannot be written), it is tried again at the next look."""
    told = {e["agent"]: e["stamp"] for e in (d["events"][k] for k in keys if k in d["events"]) if e["code"] == "compacted"
            and (e.get("said") or e["state"] in (("sent", "acknowledged", "escalated") if e.get("target") == e["agent"]
                                                   else ("acknowledged",)))}
    try:
        if told:
            b.summaries_told(folder, board, told)
    except (Exception, SystemExit):
        return dict(summaries_unrecorded=len(told))
    return {}


def look(b, s, d, path, apply, active, then, at, sent, why=None):
    """One look at the board: what it finds is told (active), or rehearsed (shadow)."""
    _, folder, board, _, _, _ = snapshot(b, s["board"], s)  # a closed or stopped board rests even with Mail down
    if apply:
        file_taken(b, folder, d, path)
    if apply and "resting" in d:
        # A later failure reloads the latest delivery record from disk.
        del d["resting"]
        save(path, d)
    later, limits, rehearsed = set(), set(), usable_trial(d) if d["mode"] == "shadow" else None
    previous = [*d["events"].values(), *(rehearsed["events"].values() if rehearsed else ())]
    # Authenticate before scan can write run history. A dry run never calls Mail.
    if active:
        m = connect(s, [s["coordinator"]])
    found, ready, compare, retained = scan(b, s["board"], s, active, previous, d["mode"],
                                           d.setdefault("quota_providers", {}), seen=apply, later=later, limits=limits,
                                           stops=d.setdefault("limit_stops", {}), notices=d.get("limit_notices"))
    team_limit(d, found, compare[1], then)
    if not apply:
        return emit(at=at, result="dry-run", flags=list(found.values()))
    if not active:
        m = connect(s, current_targets(s, compare[1]))
    # Even a quiet scan can close events or make a shadow eligible for cutover.
    m.check_instance(s["instance"])
    d["last_mail"] = d["last_scan"] = time.time()
    extra = {}
    if active:
        found.update(test_notices(d, s, compare[1]))
        # Not the coordinator: what is its own has nowhere else to go, so its test notice stays the guard's to show.
        quiet = {who for who, member in compare[1]["members"].items()
                 if member.get("wake", "normal") != "normal" and who != s["coordinator"]}
        # Stopped by a usage limit, however far off its reset: its test notice waits for that, as one at work waits for its
        # turn's end. A week's limit (vvc, 12-25) put a member at a limit on the owner's sticker as one never seen at rest.
        # One whose limit is back and that has not gone on yet (limit_over) is only being told so: its time begins after that.
        stopped = {e["agent"] for e in found.values() if e.get("limit") or e["code"] == "limit_over"}
        groups = advance(d, found, ready, s, then, retained, later, limits, quiet, stopped)
        save(path, d)
        for target, keys in sorted(groups.items()):
            m.recipient(s, target)
            try:
                if not eligible(b, target, s, compare, turn=target in later, stops=d.get("limit_stops"), notices=d.get("limit_notices")):
                    # A normal change of activity holds just this recipient. One that has just begun to work gets its
                    # own summary all the same.
                    keys = [k for k in keys if d["events"][k]["code"] == "compacted" and d["events"][k]["agent"] == target]
                    if not keys or not eligible(b, target, s, compare, turn=True, stops=d.get("limit_stops"), notices=d.get("limit_notices")):
                        continue
            except BoardChanged:
                if not sent:
                    raise
                break  # a just-notified member may already have edited the board
            m.check_instance(s["instance"])
            sent.append(dispatch(m, s, d, path, target, keys, target in ready))
        extra = note_summaries(b, folder, board, d, found)
    else:
        small_matters_back(d, then)
        # The coordinator can be reached, at rest or in a turn (the owner, 12-24): its test notice waits for its rest anyway.
        d["shadow_ready"] = s["coordinator"] in ready or s["coordinator"] in later
        would, held = rehearse(d, found, ready, s, then, retained, later, limits)
        # A test notice that went out while the board was active waits for its reader, as it did (O13): closed here, as
        # one a shadow look does not make, it went out again under another number once the board was active again, and
        # the first number came to nothing. It stays while its reader is still to be tested and still a member at work.
        sent_tests = {k for k in test_notices(d, s, compare[1]) if d["events"].get(k, {}).get("state") in ("sent", "escalated")}
        resolve_absent(d, set(found) | sent_tests, then, retained)
        extra = dict(would_send=would, would_owner=held)
    d.update(last_ok=time.time(), failures=0, flags=len(found), error=None)
    save(path, d)
    marks = [dict(agent=agent, code=code, route=route)
             for agent, code, route in sorted((x["agent"], x["code"], x["route"]) for x in found.values())]
    emit(at=at, result=d["mode"], flags=len(found), marks=marks, sent=sent, uncertain=len(d["pending"]),
         owner=sum(e["state"] == "owner" for e in d["events"].values()), **extra, **because(why))


def team_limit(d, found, members, now):
    """Note (team_limit) when every active member waits for a usage limit's reset, and the latest of those resets: until
    then the guard's sticker says it once and holds back what only follows from it (troubles). The watcher looks on all
    the same, as only a look sees the reset come (one that rested till then would wake nobody)."""
    team = {who for who, member in members["members"].items() if member.get("desired") == "active"}
    until = {e["agent"]: e.get("until") for e in found.values() if e["code"] in ("stalled", "on_prompt") and e.get("limit")}
    if team and team <= set(until) and all(type(until[who]) in (int, float) and until[who] > now for who in team):
        latest = max(until[who] for who in team)
        previous = d.get("team_limit") or {}
        first = previous.get("sticker_until", previous.get("until"))
        d["team_limit"] = dict(until=latest)
        # A reset's estimate can straddle a minute. Keep the first estimate for the sticker key
        # alone, so repeated small changes cannot move the comparison along with them.
        if first is not None and 0 < abs(latest - first) < RESET_JITTER:
            d["team_limit"]["sticker_until"] = first
    elif not (team <= set(until) and d.get("team_limit") and 0 <= now - d["team_limit"]["until"] < TEAM_GRACE):
        d.pop("team_limit", None)  # (its time just gone by, and none of them told to go on yet: a look a minute on does that)


def show_mode(args, path):
    """`watcher mode <board>` alone: the mode as it is, read without the lock (a sandbox may not open it), and who switches
    it. On 12-24 h264's coordinator took the command for a look and, told that a mode was missing, gave one."""
    if not path.exists():
        return emit(result="mode", mode="absent")
    d = read(path)
    require(isinstance(d, dict) and d.get("version") == 3 and d.get("board") == args.board, "wrong-state")
    return emit(result="mode", mode=d.get("mode"), switching=bool(d.get("switching")), changed=d.get("changed"),
                note="the owner switches it (watcher mode %s off, shadow or active); a member of the board does not. Whether it "
                     "still looks: watcher health %s (overdue, attention)" % (args.board, args.board))


def members_do_not_switch(b, board):
    """The owner switches the watcher's mode, not a member of its board: one whose shell names a member ($AGENT_NAME on the
    roster, the coordinator's too) is refused, whatever the mode. The owner's terminal names nobody, and an operator who is
    no member goes on. A roster that cannot be read does not stand in the way (a stop must always be possible)."""
    who = os.environ.get("AGENT_NAME") or ""
    if not who:
        return
    try:
        roster = b.load(board)[2]["members"]
    except (SystemExit, Exception):
        return
    if who in roster:  # the owner typing in a member's window is refused too: say why, and no way around it (an agent
        # may type what it reads, as h264's coordinator did with the usage line on 12-24)
        print("note: this shell is %s's ($AGENT_NAME), a member of board %s: only the owner switches the watcher's mode, from "
              "a terminal of their own. Ask the owner if it has to change" % (who, board), file=sys.stderr)
    require(who not in roster, "members-do-not-switch-the-watcher")


def mode(b, args, s, d, path):
    same = args.to == d["mode"]
    require(not same or args.to in ("off", "shadow"), "already-in-mode")
    if args.to == "off":
        # Old patrols lack the board binding. Repair only the binding fields from
        # a private, validated owner. An unavailable owner must never prevent a stop.
        try:
            owner = read_owner(path.with_name("owner.json"), d["board"], allow_retired=True)
        except (Stop, OSError, ValueError, TypeError, RuntimeError):
            owner = None
        if owner:
            pins = {k: owner[k] for k in ("root", "created", "scope", "instance")}
            d = dict(d, **pins)
    folder, _ = bound_board(b, d, emergency=args.to == "off")
    if same and folder is None:
        # No transition took place. Preserve any unfinished earlier switch exactly.
        return emit(result="stopped-locally", mode="off", schedule_changed=False, mark_updated=False,
                    reason="board-unavailable-retry-off")
    if args.to == "shadow":
        snapshot(b, s["board"], s)
    if args.to == "active":
        require("switching" not in d, "finish-switch-with-off-or-shadow")
        require(args.legacy_off and args.confirm == s["name"], "confirm-name-and-disable-old-scheduler")
        require(d["mode"] == "shadow" and d.get("shadow_ready") and not d["pending"]
                and not d.get("failures") and d.get("last_ok") and d["last_ok"] >= d["changed"]
                and 0 <= time.time()-d["last_ok"] <= d["interval"]*2, "fresh-successful-shadow-required")
        _, folder, board, members, _, _ = snapshot(b, s["board"], s)
        require_mark(b, folder, s, "shadow")
        checked_live(b, board, members, s["instance"], s["targets"])
        m = connect(s, current_targets(s, members))
        health = delivery_health(b)
        live = checked_live(b, board, members, s["instance"], s["targets"])
        _, _, _, members, _, _ = snapshot(b, s["board"], s)
        co = s["coordinator"]
        require(can_receive(b, co, members["members"][co], live, health, s, turn=True), "coordinator-unavailable")
        m.check_instance(s["instance"])
        require(0 <= time.time()-d["last_ok"] <= d["interval"]*2, "fresh-successful-shadow-required")
    # Independently visible to guard even if a crash occurs between the two files.
    now = time.time()
    moving = dict(d, switching={"from": d["mode"], "to": args.to, "at": now})
    save(path, moving)
    changed = moving if same else dict(moving, mode=args.to, changed=now, shadow_ready=False,
                                       last_ok=None, failures=0, error=None)
    if not same:
        changed.pop("resting", None)
        if args.to != "off":
            changed.pop("trial", None)
        if args.to == "active":
            changed.pop("unread", None)
            changed.pop("unread_refs", None)
            changed["untested"] = never_read(d)
    skipped = None
    if args.to == "active":
        # Block legacy rounds before enabling dispatch. A directory fsync may
        # fail after replacement, so restore the old patrol before lifting the block.
        mark_board(b, s, "active")
        try:
            save(path, changed)
        except Exception:
            try:
                if read(path) != moving:
                    save(path, moving)
                mark_board(b, s, "shadow")
                save(path, d)
            except (OSError, ValueError, Stop):
                raise Stop("watcher-mark-rollback-uncertain") from None
            raise
    else:
        if not same:
            save(path, changed)
        if folder is None:
            return emit(result="stopped-locally", mode="off", schedule_changed=False, mark_updated=False,
                        reason="board-unavailable-retry-off")
        skipped = mark_board(b, changed, args.to)
    changed.pop("switching")
    save(path, changed)
    if skipped:
        return emit(result="stopped-locally", mode="off", schedule_changed=False, mark_updated=False, reason=skipped)
    emit(result="mark-refreshed" if same else "mode-changed", mode=args.to, schedule_changed=False)


def handle_event(args, d, path):
    key = next((k for k, e in d["events"].items() if e["id"] == args.id), None)
    require(key is not None, "event-not-found")
    require(not any(key in x["keys"] for x in d["pending"].values()), "review-uncertain-first")
    e = d["events"][key]
    if args.action == "ack":
        require(e["state"] in ("sent", "escalated") and args.ref == e["ref"]
                and args.by == e["target"], "stale-or-unexpected-ack")
        sent = e["since"]
        record(d, e, "acknowledged", time.time())
        tested(d, args.by)
        read_up_to(d, args.by, e["ref"], sent)
    else:
        require(args.confirm == args.board and e["state"] != "dismissed", "check-event-before-dismiss")
        record(d, e, "dismissed", time.time())
    update_rehearsal(d, [key], args.action)
    save(path, d)
    emit(result=e["state"], id=e["id"])


def about(e):
    """What of its member, or of the board, a matter is about: a run, a post's number, a task, a limit. None: its code
    says it all."""
    ahead = 2 if e["agent"] else 1
    rest = e["key"].split(":", ahead)[ahead:]
    if not rest or not rest[0]:
        return None
    at = e.get("stamp")[-1] if isinstance(e.get("stamp"), list) and e["stamp"] else e.get("stamp")
    if type(at) in (int, float) and rest[0] == str(int(at)):  # a summary, or a run without a name: known by its time
        return time.strftime("%m/%d %H:%M", time.localtime(at))
    return rest[0]


def notice_of(d, ref, by):
    """The matters under a notice's number, and what the history tells of it: of one that was sent to ``by``, beyond doubt."""
    mine = {k: e for k, e in d["events"].items() if e.get("ref") == ref}
    # An uncertain send of one of them (the first, or the coordinator's later) is the operator's to settle first.
    require(ref not in d["pending"] and not any(k in batch["keys"] for batch in d["pending"].values() for k in mine),
            "review-uncertain-first")
    told = [h for h in d["history"] if h.get("ref") == ref and h.get("target")]
    require(mine or told, "unknown-ref")
    require(all(x["target"] == by for x in [*mine.values(), *told]), "notice-for-someone-else")
    return mine, told


def tested(d, who):
    """``who`` has taken a notice up, an old one too: our notices reach it, and it needs no test any more. Which of its
    unread notices that reads is read_up_to's to say."""
    if who in d.get("untested", ()):
        d["untested"] = [other for other in d["untested"] if other != who]
    d["read_by"] = sorted({*(d.get("read_by") or ()), who})  # one whose matters were over as well: record() hears of none


def begin(d, mine, by, now, ref=None):
    """``by`` takes up the notice ``ref`` (by default, the one of ``mine``, its matters on record): those still to do
    are begun now."""
    # When the notice went: by its matters that wait for it, or, once they are over, by the history.
    sent = max([e["since"] for e in mine.values() if e["state"] in ("sent", "escalated")]
               + [h["at"] for h in d["history"] if ref and h.get("ref") == ref and h.get("state") in ("sent", "escalated")], default=None)
    for key, e in mine.items():
        if e["state"] in ("sent", "escalated"):
            record(d, e, "acknowledged", now)
            update_rehearsal(d, [key], "ack")
    tested(d, by)
    for number in {ref} if ref else {e.get("ref") for e in mine.values()}:
        read_up_to(d, by, number, sent)


def said_here(d, event_id, by, at):
    """A small matter that the board said in the answer to ``by``'s own command (tell_matters), as our last look kept it for
    ``by`` (waiting): it is told no more. The board's folder is any member's to write, so a note counts only as far as
    that. No state changes: the matter goes to its end as any other (a version before this one would only tell it again,
    with the next notice)."""
    waiting = d.get("waiting")
    keys = waiting.get(by) if isinstance(waiting, dict) and d.get("mode") == "active" else None
    for key in keys if isinstance(keys, list) else ():
        e = d["events"].get(key) if isinstance(key, str) else None
        if e and e["id"] == event_id and e["state"] in ("detected", "sent", "escalated") and not e.get("said"):
            e["said"] = dict(by=by, at=at)
            # No notice's number on it: one sent to its member is still that member's to take up (notice_of).
            add_history(d, id=e["id"], state="said", at=at, agent=e.get("agent"), code=e.get("code"), target=by)
            return


def file_taken(b, folder, d, path):
    """Put on our record what was taken up from a sandbox and left in the board's folder (take). That folder is any member's
    to write, so each note counts only as far as our record knows of such a notice to that member."""
    try:
        notes, done, now = b.taken_left(folder), {}, time.time()
        for ref, note in notes.items():
            by, at = (note.get("by"), b.epoch(note.get("at"))) if isinstance(note, dict) else (None, None)
            if ref.startswith(SAID):
                said_here(d, ref[len(SAID):], by, at if at is not None and at <= now else now)
                done[ref] = note
                continue
            try:
                mine, _ = notice_of(d, ref, by)
            except Stop as exc:
                if str(exc) == "review-uncertain-first":
                    continue  # kept until the operator has settled whether it was sent
            else:
                sent = max((e["since"] for e in mine.values()), default=0)
                begin(d, mine, by, at if at is not None and sent <= at <= now else now, ref)
            done[ref] = note
        if done:
            save(path, d)  # first: cut off here, the notes are found again, and say nothing new
            b.taken_filed(folder, done)
    except OSError:
        pass  # the board's folder cannot be read or written just now: they are there at the next look


def take(args, d, path, leave=None):
    """Whoever got a notice begins with it: its matters, each with what to do, are shown and marked begun in one go.
    ``leave``: how its reader's word is left for our next look, where this record can be read but not written."""
    by = args.by or os.environ.get("AGENT_NAME")
    require(by, "say-who-with-by")
    mine, told = notice_of(d, args.ref, by)
    begin(d, mine, by, time.time(), args.ref)
    receipt = {}
    if leave is None:
        save(path, d)
    else:
        try:
            leave(by)
            receipt["receipt"] = "left-on-the-board"
        except (OSError, SystemExit):  # what it is about matters more
            receipt["receipt"] = "could-not-be-left"

    def shown(state):
        return [dict({k: e[k] for k in ("id", "agent", "code", "action")}, about=about(e)) for e in mine.values() if e["state"] == state]
    # Past its deadline a matter is with the owner as well: it is not begun by this, and says so.
    begun, more = shown("acknowledged"), dict(with_owner=shown("owner")) if shown("owner") else {}
    # Those a post missed may have heard the same another way: then it need not go out again, and its flag is taken off.
    # Not once the watcher is off: the board may have moved to another Mail since, whose posts have the same numbers.
    posts = collections.defaultdict(list)
    for matter in begun if d.get("mode") == "active" else ():
        if matter["code"] == "post_missed" and matter["about"]:
            posts[matter["agent"]].append(matter["about"])
    if posts:
        more["if_nothing_is_needed"] = ["orrery-board rounds %s --ack %s %s --from %s" % (args.board, who, " ".join(numbers), by)
                                        for who, numbers in sorted(posts.items())]
    if begun or more:
        return emit(result="taken" if begun else "with-owner", ref=args.ref, matters=begun, **more, **receipt)
    # Nothing is left of it under this number: over, or handed on to the coordinator meanwhile.
    ids = {h["id"] for h in told if "id" in h}
    on = sorted({e["target"] for e in d["events"].values()
                 if e["id"] in ids and e["state"] != "dismissed" and e.get("target") not in (None, by)})
    emit(result="handed-on" if on else "over", ref=args.ref, matters=[], **(dict(to=on) if on else {}), **receipt)


def resolve(args, d, path):
    require(args.ref in d["pending"], "unknown-pending-ref")
    keys = d["pending"][args.ref]["keys"]
    detail = {}
    if args.verdict == "delivered":
        require(positive(args.mid), "confirm-message-id")
        if "rested_coordinator" not in d["pending"][args.ref]:
            detail["note"] = "the earlier record did not say whether a coordinator was at rest; unread count unchanged"
        accepted(d, args.ref, args.mid, d["pending"][args.ref]["at"])
    else:
        d["pending"].pop(args.ref)
    update_rehearsal(d, keys, "resolve")
    add_history(d, ref=args.ref, verdict=args.verdict, at=time.time())
    save(path, d)
    emit(result="reviewed", ref=args.ref, verdict=args.verdict, **detail)


def notify(root, name):
    """Throttle alerts even when the whole watcher directory has gone missing."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(root)
    with (root/"guard.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return  # another guard is already checking or posting an alert
        last = root/"guard-last.json"
        try:
            stamp = read(last).get("at")
        except (FileNotFoundError, ValueError, AttributeError):
            stamp = None
        now = time.time()
        if valid_time(stamp, now) and now-stamp < 1800:
            return
        # Only the restricted board name, never event or Mail text.
        script = 'display notification "Check watcher health: %s" with title "ORRERY Board"' % name
        subprocess.run(["/usr/bin/osascript", "-e", script], timeout=10, check=True, capture_output=True)
        save(last, {"at": time.time()})


# What the owner reads on a sticker: a member's name (or none) before the words, never a log line or a post.
TROUBLE = {"mail_blocked": "%s に Mail の通知が届いていません", "on_prompt": "%s が画面で答えを待っています",
           "not_running": "%s が止まっています", "not_listed": "%s がダッシュボードに見えません",
           "retired_alive": "%s は退役したのに動いたままです", "stalled": "%s が利用枠かエラーで止まっています",
           "provider_stall": "%s のモデル側が応答していません", "log_unreadable": "%s の計算ログを読めません",
           "test_notice": "%s が見張りの知らせを受け取れていません"}
AT_LIMIT = "%s の画面に、利用枠の選択が出ているようです。枠が戻ったら、Enter を押して「続けて」と送ってください"
LEFT = {"blocked": "作業が止まっている", "quiet": "作業中のまま動きがない", "unanswered": "返事がない",
        "run_ended": "計算が終わったまま", "run_exited": "計算が終わったまま", "run_maybe_ended": "計算が終わったかもしれない",
        "run_failed": "計算が失敗したまま", "log_missing": "計算のログがない", "log_quiet": "計算のログが止まっている",
        "eta_passed": "見込みの時刻を過ぎた", "done_unmarked": "済んだ作業が計画で済みになっていない",
        "status_mismatch": "名簿と計画が合わない", "status_stale": "名簿と実際の様子が合わない",
        "unplanned_work": "計画にない作業をしている", "compacted": "会話が要約された", "rules_unread": "窓口役の決まりが未読", "rules_changed": "新しくなった窓口役の決まりが未読",
        "post_missed": "届いていない投稿がある", "standstill": "だれも動いていない（作業は残っている）",
        "not_begun": "始められる作業に手が付いていない", "idle_work": "作業中のまま休んでいる", "woken_quiet": "写しだけの人が起こされた", "retired": "退役している",
        "state_unknown": "動いているか分からない", "outside": "掲示板の外のメール", "overlap": "担当ファイルの重なり",
        "quota_low": "使用量の残りが少ない", "limit_over": "利用枠が戻ったのに止まったまま"}
FAILED_LOOKS = 2  # one failed look (a dashboard restarting) is not worth a phone's buzz: the next may do
TEST_UNSENT = 1800  # a test notice that could not go out this long (its reader never seen at rest) is the owner's to look at
TEAM_GRACE = 900  # after the whole team's reset, before what still holds is told again (the Board's LIMIT_GRACE)
RESET_JITTER = 300  # keep the sticker's identity for estimates within five minutes of the first one
UNSEEN_APART = 600  # and its reader's state could not be told for this long, by two looks at least


def team_wait(until, now):
    # Till a while after the reset: the look that sees it comes a minute or two later, and tells them to go on.
    # Where the limits cannot be read, that is TEAM_GRACE after the reset (stops_held), so five minutes more.
    return until is not None and now < until + TEAM_GRACE + 300


def sticker_owner(e, team):
    """During a team stop, show only what still needs a person independently of that stop."""
    return e["state"] == "owner" and (not team or e["code"] in TROUBLE and not at_limit(e)
                                      and not (e["code"] == "stalled" and e.get("limit")))


def owner_words(e):
    """The same short words on a sticker and on the page of boards. No log line or post."""
    if at_limit(e):
        return AT_LIMIT % e["agent"]
    if e["code"] == "stalled" and e.get("limit"):
        return limit_words([e])
    if e["code"] in TROUBLE:
        return TROUBLE[e["code"]] % e["agent"]
    return "窓口役で片付いていません：%s%s" % (e["agent"] + " " if e["agent"] else "", LEFT.get(e["code"], e["code"]))


def patrol_for_home(state, now):
    """Only the owner events, agents and times the viewer needs. Keep the rest of patrol.json local."""
    def stamp(t):
        if type(t) not in (int, float) or not 0 < t < 1e10:
            raise ValueError("invalid patrol time")
        return t

    team = stamp(state["team_limit"]["until"]) if state.get("team_limit") is not None else None
    waiting_team = team_wait(team, now)
    stops = {who: (stamp(stop["at"]), stamp(stop["until"])) for who, stop in state.get("limit_stops", {}).items()}
    matters, prompts = [], {}
    for event in state["events"].values():
        if event["state"] != "owner":
            continue
        e = {key: event[key] for key in ("state", "code", "agent", "since")}
        e.update(limit=bool(event.get("limit")), action="")  # never use the free text of a notice
        if not sticker_owner(e, waiting_team):
            continue
        if e["limit"] and event.get("until") is not None:
            e["until"] = stamp(event["until"])
        if at_limit(e):
            prompts[e["agent"]] = e.get("until")
        matters.append(dict(agent=e["agent"], code=e["code"], since=stamp(e["since"]),
                            limit=e["limit"], words=owner_words(e)))
    return dict(matters=matters, team=team, team_waiting=waiting_team, stops=stops, prompts=prompts)


def troubles(summary, state):
    """What needs a person now, as {key: words}: a key for each matter, so that one matter is told once."""
    if summary.get("invalid") or not state:
        return {"record": "見張りの記録を確かめられません"} if summary["attention"] else {}
    found = {"pending:" + ref: "%s への知らせが届いたか分かりません" % batch["target"] for ref, batch in state["pending"].items()}
    if summary["switching"]:
        found["switching"] = "モードの切り替えが途中で止まっています"
    if summary["mode"] == "off":
        return found
    if summary["clock"]:
        found["clock"] = "時計か、記録の時刻がずれています"
    elif summary["overdue"]:
        found["overdue"] = "見回りが止まっています"
    if summary["failures"] >= FAILED_LOOKS:
        found["failures"] = "見回りが続けて失敗しています（%s）" % (summary.get("error") or "理由は不明")
    team = state.get("team_limit") if isinstance(state.get("team_limit"), dict) else {}
    until = team.get("until") if type(team.get("until")) in (int, float) else None
    team = team_wait(until, time.time())
    if summary.get("unread") and not team:  # its reader is stopped as well: it could not take them up
        found["unread:%d" % state["unread"]["first"]] = "%s が見張りの知らせを %d 通続けて受け取っていません" % (state["unread"]["by"], summary["unread"])
    if not summary.get("resting"):
        # A test notice that never went out: its reader was never seen at rest (its state may not be readable on the
        # dashboard). Nobody else is told of it, so the owner looks at its screen.
        for e in state["events"].values():
            # From when its reader was last seen at work or at a limit (held), to the last good look (not the clock: held
            # moves only with a look, and looks may be 30 minutes or more apart): one that works for hours is not the case.
            held = e.get("held") if type(e.get("held")) in (int, float) else 0
            last = state.get("last_ok") if type(state.get("last_ok")) in (int, float) else 0
            # And two looks in a row, UNSEEN_APART from each other at least, could not tell its state: one look that misread
            # a reader at work all along (looks 30 minutes apart) is not the owner's to look at (review 12c), nor are two a
            # minute apart (a look is brought forward when a run is over, up to three times).
            # (A record from before these were counted goes as before.)
            unseen, began = e.get("unseen"), e.get("unseen_since")
            if e["code"] == "test_notice" and e["state"] == "detected" and last - max(e.get("since", last), held) >= TEST_UNSENT \
                    and (type(unseen) is not int or unseen >= 2 and (type(began) not in (int, float) or last - began >= UNSEEN_APART)):
                found["unsent:" + e["id"]] = "%s に試しの知らせを 30 分以上送れていません（休んでいるか分かりません）：画面を見てください" % e["agent"]
    if not summary.get("resting"):
        owners = [e for e in state["events"].values() if sticker_owner(e, team)]
        # First who a usage limit stopped, in one line with when they go on: often the whole team at once, which holds up
        # all the rest (the sticker led with the least of seven matters, vvc 12-25). Then what only a person can do, then
        # what the coordinator left; the longest waiting first.
        limited = sorted((e for e in owners if e["code"] == "stalled" and e.get("limit")), key=lambda e: (e["since"], e["agent"]))
        first, ids = {"event:" + e["id"]: limit_words(limited) for e in limited}, {e["id"] for e in limited}
        if team:
            # The whole team waits for a reset (vvc 12-25: stopped for the night, it had to be turned off by hand): one line,
            # under one key till then, so that one put away stays away; and nothing that only follows from it (what the
            # coordinator could not see to, a member at its limit's question), which comes again after the reset if it
            # still holds. What only a person can do (Mail not reaching someone, say) is said all the same.
            minute = round(state["team_limit"].get("sticker_until", until)) // 60
            first = {"limits:team:%d" % minute: "チームの全員が利用枠の上限で止まっています（%s に戻る見込み）。戻るまで、"
                     "これに続く件は付箋にしません" % clock_words(until)}
        for e in sorted((e for e in owners if e["id"] not in ids),
                        key=lambda e: (not at_limit(e), e["code"] not in TROUBLE, e["since"], not e["agent"], e["agent"])):
            (first if at_limit(e) else found)["event:" + e["id"]] = owner_words(e)
        found = {**first, **found}
    return found


def at_limit(e):
    """Whether a matter waits at the question Claude Code asks at a usage limit."""
    return e["code"] == "on_prompt" and bool(e.get("limit") or "usage limit" in e["action"])


def limit_words(events):
    """One line for the members a usage limit stopped: who (the first few), and when they go on where that is known."""
    names = [e["agent"] for e in events]
    who = "、".join(names) + " " if len(names) <= 3 else "%s ほか %d 体" % ("、".join(names[:2]), len(names) - 2)
    ends = sorted({int(e["until"]) // 60 * 60 for e in events if type(e.get("until")) in (int, float) and 0 < e["until"] < 1e10})
    when = ("（%s に戻る見込み）" % clock_words(ends[0]) if len(ends) == 1 else
            "（%s〜%s に戻る見込み）" % (clock_words(ends[0]), clock_words(ends[-1])) if ends else "")
    return "%sが利用枠の上限で止まっています%s" % (who, when)


def clock_words(at):
    """A time on a sticker, in this Mac's time: 12/28 9:00."""
    t = time.localtime(at)
    return "%d/%d %d:%02d" % (t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min)


def sticker_words(board, words):
    """The sticker's one line and its detail, within what a sticker holds (120 and 240 characters). Words that several
    matters share (the members a usage limit stopped) are said once."""
    words = list(dict.fromkeys(words))
    rest = len(words) - 1
    head, tail = "掲示板 %s：" % board, "（ほか %d 件）" % rest if rest else ""
    room = 120 - len(head) - len(tail)
    first = words[0] if len(words[0]) <= room else words[0][:room - 1] + "…"
    end = "片付くと、この付箋は自動で消えます。返事を読む人はいません。詳しくは Mac で：orrery-board watcher events " + board
    others = "ほか：" + "／".join(words[1:]) + "。" if rest else ""
    room = 240 - len(end)
    return head + first + tail, (others if len(others) <= room else others[:room - 2] + "…。") + end


def quiet_now(span, now):
    """Whether ``span`` (hours such as 0-7, in this Mac's time; "none": never) holds stickers back at ``now``."""
    if span == "none":
        return False
    start, end = (int(part) for part in span.split("-"))
    hour = time.localtime(now).tm_hour
    return start <= hour < end if start <= end else hour >= start or hour < end


def quiet_span(text):
    if text != "none" and not (re.fullmatch(r"\d{1,2}-\d{1,2}", text) and all(int(part) <= 24 for part in text.split("-"))):
        raise argparse.ArgumentTypeError("hours such as 0-7 or 23-7, or none")
    return text


SAMPLE_UP = 600  # how long a sample stays up: long enough to be seen on a phone, and nothing to be put away by hand


class OldSticker(Stop):
    """An old sticker could not be taken back, and nothing needs the owner now: said in the output, and no reason to ring."""


def guard_memo(root):
    """What the guard keeps from one run to the next (guard-sticker.json): the sticker that is up (``note``), those still
    to be taken back (``back``, a sample only ``after`` a while), the matters the owner has put away and that are not over
    yet (``seen``), and since when it has seen no look succeed (``overdue``)."""
    path = root/"guard-sticker.json"
    damaged = "sticker-record-damaged"
    try:
        private(path)
        memo = read(path)
    except FileNotFoundError:
        return dict(note=None, back=[], seen=[], overdue=None)
    except (Stop, ValueError, IsADirectoryError):
        raise Stop(damaged) from None
    require(isinstance(memo, dict) and {"note", "overdue"} <= memo.keys() and any(memo.values()), damaged)
    memo.setdefault("back", [])  # neither was kept at first
    memo.setdefault("seen", [])
    since, now = memo["overdue"], time.time()

    def names(keys):
        return isinstance(keys, list) and all(map(nonempty, keys)) and len(set(keys)) == len(keys)
    require(names(memo["seen"]) and isinstance(memo["back"], list) and (since is None or valid_time(since, now)), damaged)
    for one in ([memo["note"]] if memo["note"] is not None else []) + memo["back"]:
        require(isinstance(one, dict) and matches("bw-[0-9a-f]{16}", one.get("request")) and names(one.get("keys")) and one["keys"]
                and valid_time(one.get("at"), now) and nonempty(one.get("question")) and nonempty(one.get("detail"))
                and type(one.get("stored")) is bool and type(one.setdefault("shown", False)) is bool
                and (one["stored"] or not one["shown"]) and ("after" not in one or valid_time(one["after"], now + SAMPLE_UP)), damaged)
    return memo


def keep_memo(root, memo):
    file = root/"guard-sticker.json"
    if any(memo.values()):
        save(file, memo)
    else:
        file.unlink(missing_ok=True)


def keep_sticker(root, board, state, found, quiet):
    """One sticker tells the owner all that needs them now, each matter once. False only for a stored one that was never
    confirmed shown. A deliberate delay is silent. Errors go to the guard's notification fallback, but not while the
    owner has all there is on a screen, or has put it away."""
    memo, now = guard_memo(root), time.time()
    before, since = deepcopy(memo), memo["overdue"]
    memo["overdue"] = (since or now) if "overdue" in found else None
    if memo["overdue"] and now - memo["overdue"] < state["interval"]:
        # After a login or a wake the looks have not had their turn yet: a whole interval more, then it is told.
        found = {key: words for key, words in found.items() if key != "overdue"}
    held, keys, note = quiet_now(quiet, now), set(found), memo["note"]
    # What is over is let go of before Mail is asked: come again while Mail was away, it is told as new (a fixed key such
    # as failures comes again).
    memo["seen"] = sorted(keys & set(memo["seen"]))
    if note and not set(note["keys"]) <= keys:
        current = keys & set(note["keys"])
        if note["stored"] and current - set(memo["seen"]):
            note["keys"] = sorted(current)  # its words stay as they are, for Mail's idempotent query
        else:  # what is left of it was put away before, or nothing is; or a first request of unknown outcome names something
            # that is over: taken back, also at night
            memo["back"].append(note)
            memo["note"] = note = None
    if memo != before:
        keep_memo(root, memo)
    fresh = keys - set(memo["seen"]) - set(note["keys"] if note else ())
    new, asked = bool(fresh) and not held, note is not None and not held  # one with all there is; what became of the one up
    known = bool(keys) and not fresh and (note is None or note["shown"])  # all of it was put away, or is on a screen
    if not new and not asked and all(one.get("after", 0) > now for one in memo["back"]):
        return True
    try:
        s = read_owner(root/"owner.json", board, state)
        m = Mail(s["port"])
        m.check_instance(s["instance"])
        if new and note:  # its place is taken by the new one, now that Mail answers
            if note["stored"] and m.sticker(s, note)["status"] in ("replied", "dismissed"):
                memo["seen"] = sorted({*memo["seen"], *note["keys"]})  # put away meanwhile
            else:
                memo["back"].append(note)
            memo["note"] = note = None
            keep_memo(root, memo)
        failed = None
        for old in list(memo["back"]):  # each by itself: one that stays up holds back no new one, and is tried again
            if old.get("after", 0) > now:
                continue
            try:
                m.sticker(s, old, close=True)
            except Exception as exc:
                failed = failed or exc
            else:
                memo["back"].remove(old)
                keep_memo(root, memo)
        if new:
            # What the owner has put away before comes last: the headline tells what is new.
            question, detail = sticker_words(board, [found[key] for key in sorted(found, key=set(memo["seen"]).__contains__)])
            note = dict(request="bw-" + secrets.token_hex(8), keys=sorted(keys), at=now, question=question, detail=detail,
                        stored=False, shown=False)
            memo["note"] = note
            keep_memo(root, memo)  # a lost reply must retry the same request
        if new or asked:
            lend(root, s)
            reply = m.sticker(s, note)
            status = reply["status"]
            require(reply["stored"] or status in ("pending", "shown", "replied", "dismissed"), "sticker-" + status)
            if status in ("replied", "dismissed"):
                memo.update(note=None, seen=sorted({*memo["seen"], *note["keys"]}))
                note = None
            else:
                note.update(stored=True, shown=note["shown"] or status == "shown")
            keep_memo(root, memo)
        elif failed:
            raise failed
    except Exception as exc:
        if known:  # only whether it was put away was asked, or an old one taken back: no answer is no news
            return True
        if not keys:
            raise OldSticker(str(exc) if isinstance(exc, Stop) else type(exc).__name__) from None
        raise
    return note is None or note["shown"]


def guard_snapshot(b, board, root, path):
    """Read the same patrol for the summary and sticker, without taking the patrol lock."""
    def contents():
        try:
            private(root)
            private(path)
            return path.read_bytes()
        except FileNotFoundError:
            return None

    try:
        for _ in range(3):
            before = contents()
            summary = b.watcher_patrol_summary(board)
            if before != contents():  # a tick is writing it now
                time.sleep(0.2)
                continue
            if before is None and summary is None:
                return dict(mode="absent", attention=True), None
            if summary is not None and summary.get("invalid"):
                return summary, None
            if before is None or summary is None:
                continue
            state = json.loads(before)
            validate_patrol(state)
            if "switching" in state:
                summary.update(switching=True, attention=True)
            return summary, state
    except (Stop, OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        pass
    return dict(mode="active", invalid=True, attention=True), None


def check_health(b, args, root, path):
    if args.action == "guard" and args.sample:
        require(args.sticker, "sample-needs-sticker")
        private(root)
        with (root/"guard.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # the guard's own run is over in a moment
            s = read_owner(root/"owner.json", args.board)  # as it is now: a retirement may have been first
            m = Mail(s["port"])
            m.check_instance(s["instance"])
            now = time.time()
            note = dict(request="bw-" + secrets.token_hex(8), keys=["sample"], at=now, after=now + SAMPLE_UP, stored=True, shown=False,
                        question="試し：掲示板 %s の見張りからの付箋です" % args.board,
                        detail="届いたことが分かれば十分です。%d 分ほどたつと、見張りが自動で引っ込めます。" % (SAMPLE_UP // 60))
            memo = guard_memo(root)
            memo["back"].append(note)  # first: a sticker whose answer is lost is taken back as well
            keep_memo(root, memo)
            phone = lend(root, s)
            reply = m.sticker(s, note)
            if not reply["stored"]:
                memo["back"].remove(note)
                keep_memo(root, memo)
        emit(result="sample", phone=phone, **reply)
        if not reply["stored"]:  # turned off, too many at once: it is not on its way
            sys.exit(4)
        return
    summary, state = guard_snapshot(b, args.board, root, path)
    told, matters = False, {}
    if args.action == "guard" and args.sticker:
        # Mail carries the sticker to the owner's screens and phone. Should it fail, this Mac says so by itself.
        try:
            matters = troubles(summary, state)
            private(root)
            with (root/"guard.lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    told = True  # another guard is handling it
                else:
                    told = keep_sticker(root, args.board, state, matters, args.quiet)
        except Exception as exc:
            told = isinstance(exc, OldSticker)
            summary["sticker_failed"] = str(exc) if isinstance(exc, Stop) else type(exc).__name__
            if summary["sticker_failed"] == "sticker-record-damaged":
                summary["attention"] = True
    # What waits for the morning as a sticker does not ring on this Mac at night either, whatever became of the sticker.
    night = args.action == "guard" and args.sticker and quiet_now(args.quiet, time.time())
    if matters and not told and not night:
        # A test notice that never got out is a guard-only matter, absent from watcher health.
        summary["attention"] = True
    alert = summary["attention"]
    if args.action == "guard" and args.notify and alert and not told and not night:
        require(sys.platform == "darwin", "local-notifications-macos-only")
        try:
            notify(root, args.board)
        except (OSError, subprocess.SubprocessError, Stop):
            summary["notification_failed"] = True  # still report the underlying alert and exit 4
    emit(**summary)
    if args.action == "guard" and alert:
        sys.exit(4)


def plist(b, args, d, root):
    # Emit only. The operator decides whether, when and where to load it.
    require(not args.notify or args.job == "guard", "notify-only-for-guard")
    require(not args.sticker or args.job == "guard", "sticker-only-for-guard")
    require(not b.launchd_unreadable(sys.executable, b.__file__, __file__), "launchd-unreadable-program")
    log = Path.home()/"Library"/"Logs"
    require(not b.launchd_unreadable(root, log), "launchd-unreadable-state-or-logs")
    require(log.is_dir(), "missing-library-logs")
    if args.job == "tick":
        require(not b.launchd_unreadable(b.registry_path(), b.board_dir(args.board)), "launchd-unreadable-board")
    label = "local.orrery-board.watcher.%s.%s" % (args.board, args.job)
    for suffix in (".log", ".err"):
        output = log/(label + suffix)
        require(not b.launchd_unreadable(output), "launchd-unreadable-" + output.name)
        require(os.access(output.parent, os.W_OK | os.X_OK), "launchd-unwritable-" + output.name)
        if os.path.lexists(output):
            require(output.is_file() and os.access(output, os.W_OK), "launchd-unwritable-" + output.name)
    cmd = [sys.executable, str(Path(b.__file__).resolve()), "watcher", args.job, args.board]
    if args.job == "tick":
        cmd += ["--apply", "--listen"]
    else:
        cmd += (["--notify"] if args.notify else []) + (["--sticker", "--quiet", args.quiet] if args.sticker else [])
    env = {k: os.environ[k] for k in ("ORRERY_BOARD_HOME", "AGENTSTACK_PORT", "ORRERY_BOARD_DASHBOARD", "AGENTSTACK_HOME",
                                      "AGENTSTACK_RUNTIME_DIR", "PATH", "HOME") if os.environ.get(k)}
    for key in ("ORRERY_BOARD_HOME", "AGENTSTACK_HOME", "AGENTSTACK_RUNTIME_DIR"):
        if key in env:
            env[key] = os.path.abspath(os.path.expanduser(env[key]))
    if args.job == "tick" and "AGENTSTACK_HOME" in env:
        require(not b.launchd_unreadable(env["AGENTSTACK_HOME"]), "launchd-unreadable-agentstack-home")
    config = dict(Label=label, ProgramArguments=cmd, EnvironmentVariables=env, RunAtLoad=False,
                  StartInterval=d["interval"] if args.job == "tick" else 300,
                  StandardOutPath=str(log/(label+".log")), StandardErrorPath=str(log/(label+".err")))
    sys.stdout.buffer.write(plistlib.dumps(config))


def retire(b, args, s, ownerfile):
    require(args.confirm == s["name"], "switch-off-clear-pending-and-confirm-name")
    root, rest = ownerfile.parent, {}
    with (root/"guard.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # a guard at it now would put a sticker up, and the credential out, after this
        if s["phase"] != "retired":
            m = Mail(s["port"])
            m.preflight(s["instance"])
            # A lost reply or a local write failure can leave only the server retired.
            if not m.owner(s, allow_retired=True):
                try:  # once retired it cannot take its own stickers back: each is tried by itself
                    memo, left = guard_memo(root), []
                    for one in memo["back"] + ([memo["note"]] if memo["note"] else []):
                        try:
                            m.sticker(s, one, close=True)
                        except Exception:
                            left.append(one)
                    keep_memo(root, dict(note=None, back=left, seen=[], overdue=None))
                except Exception:
                    pass  # leave an unreadable record intact and allow retirement
                r = m.call("retire_agent", agent_name=s["name"], registration_token=s["secret"])
                require(r.get("status") == "retired" and r.get("agent_name") == s["name"]
                        and "project_key" in r and r["project_key"] is None and m.owner(s, allow_retired=True),
                        "retirement-uncertain")
        there = take_home(root, s)  # again on each run, until it is gone
        if there:
            rest = dict(runtime_credential_left=there)
        if s["phase"] != "retired":
            s.pop("secret")
            s["phase"] = "retired"
            save(ownerfile, s)
    # A deleted or read-only board must not leave a retired credential on disk.
    # The same confirmed command can repair just the mark without contacting Mail.
    try:
        reason = mark_board(b, s, "retired")
    except (Exception, SystemExit) as exc:
        # The board loader can also fail on invalid plan or roster data.
        reason = str(exc) if isinstance(exc, Stop) else "watcher-mark-write-failed-retired"
    if reason:
        return emit(result="retired", name=s["name"], mark_updated=False, reason=reason, **rest)
    return emit(result="retired", name=s["name"], mark_updated=True, **rest)


def command(b, args, root, path, readonly=False):
    ownerfile = root/"owner.json"
    if args.action == "enroll":
        return registration(b, args, ownerfile, path)
    try:
        private(path)
    except FileNotFoundError:
        # Enrollment may have stopped just after the owner became ready.
        # Never reconstruct a patrol or bypass validation of an existing one.
        if args.action not in ("check", "retire"):
            raise
        private(ownerfile)
        candidate = read(ownerfile)
        require(isinstance(candidate, dict) and candidate.get("board") == args.board, "not-enrolled")
        first_save = candidate.get("patrol_created") is False
        folder, _ = bound_board(b, candidate, emergency=args.action == "retire" and first_save)
        if candidate.get("phase") == "enrolling":
            raise Stop(enrollment_hint(candidate))
        require(first_save and (folder is None or not own_running_mark(b, folder, candidate)),
                "restore-patrol-and-review-deliveries")
        s = read_owner(ownerfile, args.board, allow_retired=args.action == "retire")
        if args.action == "retire":
            return retire(b, args, s, ownerfile)
        connect(s, [])
        return emit(result="same-owner", id=s["id"], name=s["name"], mode="absent")
    d = read(path)
    require(isinstance(d, dict) and d.get("version") == 3 and d.get("board") == args.board
            and d.get("scope") == "instance" and "project" not in d, "wrong-state")
    if args.action == "tick" and d.get("mode") == "off":
        return emit(result="off")
    if args.action == "mode" and args.to == "off":
        return mode(b, args, None, d, path)  # repairs legacy bindings before checking the board
    # Do this outside the failure recorder: a namesake must not even increment failures.
    recovering = args.action == "retire" and d.get("mode") == "off" and "switching" not in d and not d.get("pending")
    folder, _ = bound_board(b, d, emergency=args.action == "events" or recovering,
                            header_only=args.action == "tick" and args.apply)
    if args.action == "events":
        pending = []
        for batch in d["pending"].values():
            public = {k: batch[k] for k in ("ref", "target", "at", "counts")}
            public["event_ids"] = [d["events"][k]["id"] for k in batch["keys"]]
            pending.append(public)
        trial, rehearsal = usable_trial(d), {}
        if trial:  # what shadow would have told, and whom: to judge a switch to active by
            rehearsal = dict(rehearsal=dict(events=list(trial["events"].values()), history=trial["history"] if args.history else []))
        if d.get("untested"):  # those that have yet to take a notice up; one that has left is asked nothing
            try:
                roster = b.load(args.board)[2]["members"]
            except (Exception, SystemExit):
                roster = {}
            waiting = [who for who in d["untested"] if roster.get(who, {}).get("desired") != "left"]
            rehearsal.update(dict(untested=waiting) if waiting else {})
        # What has nothing to go along with yet, by its reader: said in the answer to that reader's own command.
        waiting = dict(waiting=d["waiting"]) if d.get("waiting") and d["mode"] == "active" else {}
        return emit(mode=d["mode"], events=list(d["events"].values()), pending=pending,
                    history=d["history"] if args.history else [], error=d.get("error"), **waiting, **rehearsal)
    if "switching" in d and args.action == "retire":
        raise Stop("finish-switch-with-off-or-shadow")
    try:
        validate_patrol(d)
        if args.action == "direct":  # it may have been cut off when the owner had more recipients than the patrol
            s = read_owner(ownerfile, args.board)
            require(d["targets"].items() <= s["targets"].items(), "invalid-owner")
            read_owner(ownerfile, args.board, dict(d, targets=s["targets"]))
        if args.action in ("mode", "tick", "check", "retire", "plist"):
            s = read_owner(ownerfile, args.board, d, allow_retired=args.action == "retire")
            if s.get("patrol_created") is not True and s["phase"] == "ready":
                # The first patrol save may have succeeded before the owner
                # update failed. Make that fact durable before any dispatch.
                require(args.action != "tick" or args.apply, "run-check-to-confirm-patrol")
                s["patrol_created"] = True
                save(ownerfile, s)
    except Exception as exc:
        if args.action == "tick" and args.apply and getattr(args, "why", None) in REGULAR:
            record_failure(path, exc)
        raise
    if args.action == "plist":
        if args.job == "tick":
            snapshot(b, args.board, s)
        return plist(b, args, d, root)
    if args.action in ("ack", "dismiss"):
        return handle_event(args, d, path)
    if args.action == "take":
        return take(args, d, path, (lambda by: b.leave_taken(folder, args.ref, by)) if readonly else None)
    if args.action == "resolve":
        return resolve(args, d, path)
    if args.action == "mode":
        return mode(b, args, s, d, path)
    if args.action == "direct":
        return add_direct(b, args, s, d, ownerfile, path)
    if args.action == "tick":
        return patrol(b, s, d, path, args.apply, getattr(args, "why", None))
    if args.action == "check":
        _, folder, board, members, _, _ = snapshot(b, args.board, s)
        require_mark(b, folder, s, d["mode"])
        checked_live(b, board, members, s["instance"], s["targets"])
        connect(s, current_targets(s, members))
        return emit(result="same-owner", id=s["id"], name=s["name"], targets=s["targets"], mode=d["mode"], phone=phone_state(s))
    if args.action == "retire":
        require(d["mode"] == "off" and not d["pending"], "switch-off-clear-pending-and-confirm-name")
        # Older switches did not record an intent. A still-active mark can be
        # the only evidence of an interrupted stop even when patrol says off.
        if s["phase"] != "retired" and folder is not None:
            require(not own_running_mark(b, folder, s), "rerun-mode-off-to-refresh-mark")
        return retire(b, args, s, ownerfile)
    raise Stop("unknown-action")


def main(b, argv):
    p = argparse.ArgumentParser(prog="orrery-board watcher", description=__doc__)
    if any(arg == "--project" or arg.startswith("--project=") for arg in argv):
        p.error("instance scope does not take --project")
    actions = p.add_subparsers(dest="action", required=True)
    for verb in ("preview", "enroll", "direct", "check", "tick", "mode", "events", "take", "ack", "dismiss", "resolve",
                 "health", "guard", "plist", "retire"):
        q = actions.add_parser(verb)
        q.add_argument("board")
        if verb in ("tick", "enroll", "direct"):
            q.add_argument("--apply", action="store_true")
        if verb == "direct":
            q.add_argument("--add", action="append", required=True, metavar="AGENT", help="a member to tell directly from now on")
            q.add_argument("--confirm", help="fingerprint printed without --apply")
        if verb == "tick":
            q.add_argument("--listen", action="store_true", help="with --apply: stay on, look again every interval, and at once "
                                                                "when a run is over or the whole team lies still")
        if verb == "enroll":
            q.add_argument("--port", type=int, default=18765)
            q.add_argument("--direct", action="append", default=[], metavar="AGENT")
            q.add_argument("--interval", type=int, default=1800, help="seconds")
            q.add_argument("--escalate", type=int, default=1800, help="seconds")
            q.add_argument("--confirm", help="fingerprint printed by dry enrollment")
        if verb == "mode":
            q.add_argument("to", nargs="?", choices=("off", "shadow", "active"),
                           help="left out: the mode is shown, and nothing switches (the owner switches it)")
            q.add_argument("--legacy-off", action="store_true", help="operator confirms legacy job disabled")
            q.add_argument("--confirm", help="registered Watcher name for active mode")
        if verb == "events":
            q.add_argument("--history", action="store_true")
        if verb in ("ack", "dismiss"):
            q.add_argument("id")
        if verb == "ack":
            q.add_argument("--ref", required=True)
            q.add_argument("--by", required=True)
        if verb == "take":
            q.add_argument("ref", help="the reference number in the notice's subject (bw-...)")
            q.add_argument("--by", metavar="YOU", help="who got the notice (default: $AGENT_NAME)")
        if verb in ("dismiss", "retire"):
            q.add_argument("--confirm", required=True)
        if verb == "resolve":
            q.add_argument("ref")
            q.add_argument("verdict", choices=("delivered", "not-delivered"))
            q.add_argument("--mid", type=int)
        if verb == "plist":
            q.add_argument("job", choices=("tick", "guard"))
        if verb in ("guard", "plist"):
            q.add_argument("--notify", action="store_true", help="a notification on this Mac (when no sticker tells it)")
            q.add_argument("--sticker", action="store_true", help="an ORRERY sticker to the owner (their screens and phone)")
            q.add_argument("--quiet", type=quiet_span, default="0-7", metavar="H-H",
                           help="hours when a new sticker waits (default 0-7; none: never)")
        if verb == "guard":
            q.add_argument("--sample", action="store_true", help="with --sticker: send only one test sticker now")
    args = p.parse_args(argv)
    if not (args.action == "tick" and args.apply and args.listen):
        return run(b, args)
    try:
        code = stay(b, args)
    except KeyboardInterrupt:  # told to end
        return
    if code:
        sys.exit(code)


def runs_over(b, members, known=()):
    """The runs on the roster that can be seen at a glance to be over (this is asked every few seconds), as {(member, run,
    on the roster since, process)}. ``known``: those that were before. A process number that another process has taken over
    looks as if the run went on; news() knows better."""
    over = set()
    for who, record in members["members"].items():
        for name, run in b.member_runs(record) if record.get("desired") != "left" else ():
            key = (who, name, run.get("running_since"), run.get("pid"))
            if key not in known:
                if run.get("pid"):
                    try:
                        os.kill(int(run["pid"]), 0)
                        continue
                    except PermissionError:
                        continue
                    except (ProcessLookupError, TypeError, ValueError, OverflowError):
                        pass
                else:
                    end = b.run_end(run)
                    if not end or time.time() - end[1] < b.RUN_END_SECONDS:
                        continue
            over.add(key)
    return over


def news(b, name, targets, untested=(), stops=None, notices=None):
    """What a look would tell at once, as {(its key, its stamp)}: the runs that are over, once whoever is to hear of it
    rests, a usage limit that is over for one it stopped, a standstill of the whole team, and the test notice of one still
    to be tested (``untested``) that rests now (one at work all the time, a dsh member, waited hours for the next look
    that found it at rest, vvc 12-25). ``stops``: our record of the members a usage limit stopped (stops_held). None when
    the board is closed or its rounds are stopped."""
    folder, board, members, plan = b.load(name)
    if board.get("closed") or b.read_rounds(folder).get("stopped"):
        return None
    rows = stops_held(b, dict(stops or {}), b.rows_of_mail(board, b.live_states()) or {}, members["members"],
                      plan_acted(b, folder) if stops else None, notices)
    live, now, found = b.limits_back(rows, members), time.time(), set()
    for who, record in members["members"].items():
        hears = who if who in targets else board["coordinator"]
        over = b.limit_over(live.get(who), now) if record.get("desired") == "active" else None
        if over is not None and (hears == who or b.resting_since(live.get(hears)) is not None):
            last = (notices or {}).get(who)
            if not (last and last["stamp"] == over and last["reset"] == b.limit_reset(live[who])
                    and last.get("provider") == b.quota_of(live[who])):
                found.add(("%s:limit_over:%d" % (who, over), over))
        if record.get("desired") == "active" and b.resting_since(live.get(hears)) is not None:
            runs = dict(b.member_runs(record))
            for flag in b.run_flags(record, now, b.resting_since(live.get(who))):
                if flag["code"] in ("run_ended", "run_exited"):
                    name, run = flag.get("run") or "", runs[flag.get("run") or ""]
                    found.add((":".join(filter(None, (who, flag["code"], name))), (run.get("running_since"), run.get("pid"))))
        if (who in untested and who in targets and record.get("desired") == "active" and b.resting_since(live.get(who)) is not None
                and record.get("wake", "normal") == "normal"):  # one kept from waking waits (can_receive)
            found.add((who + ":test_notice", targets[who]))  # as test_notices keys it
    still = b.standstill(folder, board, members, plan, live, now)
    held = any(b.limit_soon(live.get(who), now) for who, record in members["members"].items() if record.get("desired") == "active")
    return found | {("standstill", still["moved"])} if still and still["still"] and not held else found


def heard(d, matter):
    """Whether a piece of news is on the record as told, or, in shadow, as what would have been. One that was only found
    (its recipient had just begun to work, say) is not."""
    key, stamp = matter
    return any(e["key"] == key and e["state"] != "detected" and (e["stamp"] >= stamp if key == "standstill" else (tuple(e["stamp"][:2]) if isinstance(e["stamp"], list) else e["stamp"]) == stamp)
               for e in [*d["events"].values(), *(usable_trial(d) or {"events": {}})["events"].values()])


def stay(b, args):
    """A tick that stays on (--listen): it looks at the board every interval, and at once when there is news. In between it
    only listens: nothing is sent from there, and no lock is held. It ends when a regular look has failed for good, the
    watcher is off, the board rests, or this program was updated: launchd, which starts no second one meanwhile, starts it
    afresh at its next time. Returns the exit code."""
    busy = ended = False
    stamp = members = None

    def end(*_):  # a look that is under way is finished first: one that is cut off may leave a delivery in doubt
        nonlocal ended
        ended = True
        if not busy:
            raise KeyboardInterrupt

    def look(why=None):
        nonlocal busy
        for wait in (0, 10, 30):  # what is wrong may be over in a moment (the dashboard restarting)
            time.sleep(wait)
            args.why, busy, code = why, True, 0
            try:
                run(b, args)
            except SystemExit as exc:  # it said what is wrong
                code = exc.code
            finally:
                busy = False
            if ended:
                raise KeyboardInterrupt
            if not code:
                break
            why = "again" if why in REGULAR else why  # a failure is counted once
        return code

    def state():
        try:
            return read(path)
        except (Exception, SystemExit):
            return {}

    def glance(known=frozenset()):
        nonlocal stamp, members
        try:
            changed = os.stat(b.board_dir(args.board)/"members.json").st_mtime_ns
            if changed != stamp:
                stamp, members = changed, b.load(args.board)[2]
            return runs_over(b, members, known)
        except (Exception, SystemExit):
            return known  # a file being replaced: what stays wrong, the looks report

    def versions():
        try:
            return [(f.st_mtime_ns, f.st_size) for f in map(os.stat, (b.__file__, __file__))]
        except OSError:
            return None  # being replaced

    def over_for_now(d):
        return d.get("mode", "off") == "off" or bool(d.get("resting")) or versions() != program

    before = signal.signal(signal.SIGTERM, end)
    try:
        path, program, due = b.watcher_dir(args.board)/"patrol.json", versions(), time.time()
        while True:
            began, over = time.time(), glance()
            code = look("late" if began > due + STIR else None)  # late: the Mac slept
            d = state()
            if code or over_for_now(d):
                return code
            due, awake, asked, tries = began + d["interval"], time.monotonic() + d["interval"], time.monotonic(), collections.Counter()
            while time.time() < due and time.monotonic() < awake:  # the second, as a clock may be set back
                time.sleep(LISTEN)
                if time.time() >= due:
                    break
                seen = glance(over)
                sudden, over = seen - over, seen
                if sudden:
                    time.sleep(LISTEN)  # a harness that wakes its own agent at a run's end has done so by then
                elif time.monotonic() - asked < STIR:
                    continue
                asked, d = time.monotonic(), state()
                try:
                    untested = d.get("untested", ()) if d.get("mode") == "active" else ()  # shadow sends no test notice
                    known = None if over_for_now(d) else news(b, args.board, d["targets"], untested, d.get("limit_stops"),
                                                             d.get("limit_notices"))
                except (Exception, SystemExit):
                    continue  # the dashboard away, say
                if known is None:
                    return 0
                # What a look cannot tell (its recipient began to work) is news again, but not without end.
                fresh = {matter for matter in known if tries[matter] < TRIES and not heard(d, matter)}
                if fresh:
                    kinds = {"standstill" if key == "standstill" else "limit-over" if ":limit_over:" in key else
                             "test-notice" if key.endswith(":test_notice") else "run-over" for key, _ in fresh}
                    failed = look(kinds.pop() if len(kinds) == 1 else "run-over")
                    for matter in fresh:
                        tries[matter] += TRIES if failed else 1
            if versions() != program:
                return 0
    finally:
        signal.signal(signal.SIGTERM, before)


def run(b, args):
    """One command, under the watcher's lock where it needs it. What stops it is said in one line, and is its exit code."""
    try:
        require(NAME.fullmatch(args.board), "invalid-board")
        os.umask(0o077)
        root = b.watcher_dir(args.board)
        path = root/"patrol.json"
        if args.action in ("guard", "health"):
            return check_health(b, args, root, path)
        if args.action == "preview":
            found, ready, _, _ = scan(b, args.board)
            return emit(result="preview", flags=list(found.values()), ready=sorted(ready))
        if args.action == "mode":
            if args.to is None:  # a look at the mode, not a switch
                # A switch whose mode was left out (its --confirm or --legacy-off given) is no look: say which mode.
                require(not getattr(args, "confirm", None) and not getattr(args, "legacy_off", False), "say-which-mode")
                if not path.exists():
                    b.board_dir(args.board)  # `mode off` with the board left out: "no board named off", exit 1
                return show_mode(args, path)
            members_do_not_switch(b, args.board)  # before the lock: a busy watcher or a sandbox gives the same answer
        if args.action == "enroll":
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
        private(root)
        if args.action == "events":  # patrol.json is replaced atomically
            return command(b, args, root, path)
        try:
            lock, readonly = (root/"lock").open("a"), False
        except OSError as exc:
            # A harness's sandbox may let its agent read here and write only in its project (Codex's workspace-write). It
            # takes its notice all the same, and waits for its turn: a file open for reading can be locked.
            if args.action != "take" or exc.errno not in (errno.EPERM, errno.EACCES, errno.EROFS):
                raise
            lock, readonly = (root/"lock").open(), True
        with lock:
            # A notice is read within seconds, while the look that sent it may still be going on.
            patience = time.monotonic() + (PATIENCE if args.action in ("take", "ack") else 0)
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= patience:
                        raise Stop("watcher-busy-retry-later") from None
                    time.sleep(.2)
            return command(b, args, root, path, readonly)
    except Stop as exc:
        hint = dict(at=stamped(), **because(getattr(args, "why", None))) if args.action == "tick" else {}
        if str(exc) == "board-mail-instance-not-recorded":
            hint["hint"] = ("Run orrery-board status %s first. For an intentional move from project scope, "
                            "use orrery-board rebind %s --from owner." % (args.board, args.board))
        emit(result="stop", reason=str(exc), **hint)
        sys.exit(2)
    except Exception as exc:
        emit(result="error", reason=type(exc).__name__,
             **(dict(at=stamped(), **because(getattr(args, "why", None))) if args.action == "tick" else {}))
        sys.exit(3)
