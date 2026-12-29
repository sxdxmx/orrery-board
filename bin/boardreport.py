#!/usr/bin/env python3
"""Reports for orrery-board. When the owner asks for one, the coordinator writes what happened and what came of it, in
a short Markdown file with blocks. The Board adds the numbers and the charts from its own record, and draws one page
that stands on its own: no outside file, no network. The viewer shows it in a frame that can reach nothing.

Loaded by bin/orrery-board (Python 3.9+, standard library only). docs/report.md says how it is used; the writer's guide,
with every block, is skills/orrery-board/report.md."""
import argparse
import base64
import bisect
import collections
import csv
import datetime
import difflib
import hashlib
import heapq
import html
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

_spec = importlib.util.spec_from_file_location("boardmath", str(Path(__file__).resolve().with_name("boardmath.py")))
boardmath = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(boardmath)

FOLDER = "reports"
SOURCE, PAGE, MATERIAL, SCOPE = "report.md", "index.html", "material.md", "scope.json"
PICTURES = (".png", ".jpg", ".jpeg", ".webp", ".gif")
FILMS = (".mp4", ".mov", ".m4v", ".webm")
PAGE_LIMIT = 24 * 1024 * 1024  # a page heavier than this is slow to open on a phone
PLAIN_LIMIT = 2 * 1024 * 1024  # without sips (macOS), a picture is taken as it is, up to this size
LANES = 6  # rows of bars a lane may take; beyond this they are drawn over one another
THEMES = 12  # lanes of the chart by theme: those worked on longest, the rest together in one more
SEPARATE = 60  # stretches of work up to this many are drawn one by one with their titles; more are joined where they overlap
LONG = {"posts": 120, "tasks": 60, "runs": 40, "signals": 30, "revisions": 40}  # what a material lists at most: beyond this the
# ones that tell most, so that a board of thousands of posts still fits in one reading
WORDS = {
    "ja": dict(report="レポート", good="うまくいったこと", bad="うまくいかなかったこと", then="次に生かすこと", summary="ひと目で",
               timeline="何が、いつ進んだか", by_member="だれが、いつ、何をしていたか", others="そのほか", many="{n} 件の作業", moments="山場", images="できたもの", decisions="オーナーが決めたこと", people="チーム",
               talk="だれが、だれに書いたか", open="残っていること", numbers="数字で見る", tasks="作業", runs="計算", posts="投稿",
               span="始めてから", period="期間", tasks_in="この期間に済んだ作業", people_n="メンバー", tokens="使ったトークン", decisions_n="決定", revisions="計画の見直し", failed="失敗した計算",
               done="{done} / {total}", runs_v="{n} 本", hours="計 {h}", by_hand="記入", before="前", after="後", outcome="その後",
               made="{when} に {who} がまとめた", source="数字と図は、掲示板の記録から Board が計算した。「記入」とある数字は、窓口役が書いたもの。",
               still_open="まだ終わっていない作業", no_open="計画の作業はすべて済んだ", per="{n} 件", film="動画", wrote="書いた人", to="宛先",
               work_bar="作業", run_bar="計算", stopped_bar="止めた計算・失敗した計算", posts_strip="投稿の数", whole="作業と計算の全体の図", of_tasks="済んだ作業 {n}", of_posts="投稿 {n}", enlarge="大きく見る",
               k_overview="まとめ", k_research="研究レポート", k_progress="進みぐあい", k_decision="相談", k_lookback="ふりかえり", contents="目次",
               fig="図 {n}", tab="表 {n}", eq="式 {n}", abstract="要旨", finding="結果 {n}", sure="確か", likely="おそらく", hint="手がかり", why="そう言える理由",
               check="確かめ", got="得た値", against="比べる値", off="ずれ", allowed="許すずれ", passed="合格", missed="届かず", of_check="ここに挙げた {n} 件のうち、{ok} 件が合格",
               limits="限界", effect="結果への影響", reproduce="再現の手がかり", places="どこにあるか", refs="文献", data_of="出どころ",
               by_theme="テーマごとの進み", s_ok="順調", s_late="遅れぎみ", s_stuck="止まっている", done_list="済んだこと", doing_list="動いているもの", waiting_list="待っているもの", todo_list="これから", blocked_list="止まっているもの",
               none_done="この期間に済んだ作業はない", none_doing="いま動いている作業はない", none_waiting="待っている作業はない", none_todo="これからの作業はない", more_of="ほか {n} 件", eta="見込み {t}", since_t="{t} から",
               for_owner="オーナーの返事", before_it="前の作業 {n} 件が済んでから", waits_for="{what}を待つ", pace="進む速さ", pace_all="計画の作業", pace_done="済んだ作業", before_n="前の同じ長さの期間は {n} 件",
               ask="決めてほしいこと", until="いつまでに", if_not="返事がないときは", reply="返事の例", copy="写す", copied="写しました",
               r_best="おすすめのとおり、{letter} 案で進めてください。", r_other="{letter} 案で進めてください。", r_later="まだ決めません。先に（　　　）を知りたいです。", options="案の比べ", best="おすすめ", plus="良い点", minus="気になる点", cost="費用と時間",
               next="次の予定", minutes="読む時間 約 {n} 分", causes="なぜ起きたか", because="それは、なぜ", guess="推測", changes="変えること", who_when="だれが・いつから", proof="どう確かめるか"),
    "en": dict(report="Report", good="What went well", bad="What did not", then="What to keep in mind", summary="At a glance",
               timeline="What moved, and when", by_member="Who did what, and when", others="Other work", many="{n} tasks", moments="Turning points", images="What came of it", decisions="What the owner decided",
               people="Team", talk="Who wrote to whom", open="What is left", numbers="In numbers", tasks="Tasks", runs="Runs", posts="Posts",
               span="Since the start", period="Period", tasks_in="Tasks done in it", people_n="Members", tokens="Tokens used", decisions_n="Decisions", revisions="Plan revisions",
               failed="Failed runs", done="{done} / {total}", runs_v="{n}", hours="{h} in all", by_hand="typed", before="before",
               after="after", outcome="What came of it", made="Written by {who}, {when}",
               source="The Board reckoned the numbers and charts from its own record. Those marked “typed” were written by the coordinator.",
               still_open="Tasks not done yet", no_open="Every task of the plan is done", per="{n}", film="film", wrote="from", to="to",
               work_bar="task", run_bar="run", stopped_bar="run stopped or failed", posts_strip="posts", whole="All the work and the runs, drawn", of_tasks="{n} tasks done", of_posts="{n} posts", enlarge="Enlarge",
               k_overview="Overview", k_research="Research report", k_progress="Progress", k_decision="Decision", k_lookback="Look back", contents="Contents",
               fig="Figure {n}", tab="Table {n}", eq="Equation {n}", abstract="Abstract", finding="Finding {n}", sure="Established", likely="Likely", hint="A hint", why="Why we can say so",
               check="Checks", got="found", against="compared with", off="off by", allowed="allowed", passed="passed", missed="missed", of_check="{ok} of the {n} listed here passed",
               limits="Limits", effect="what it does to the result", reproduce="To do it again", places="Where to find it", refs="References", data_of="from",
               by_theme="By theme", s_ok="On track", s_late="Falling behind", s_stuck="Stuck", done_list="Done", doing_list="Under way", waiting_list="Waiting", todo_list="To come", blocked_list="Stopped",
               none_done="No task was finished in this period", none_doing="No task is under way", none_waiting="No task is waiting", none_todo="No task is left", more_of="{n} more", eta="expected {t}", since_t="since {t}",
               for_owner="the owner's answer", before_it="after {n} other(s)", waits_for="waits for {what}", pace="Pace", pace_all="tasks planned", pace_done="tasks done", before_n="{n} in the same time before",
               ask="To be decided", until="by", if_not="Without an answer", reply="An answer to copy", copy="Copy", copied="Copied",
               r_best="Go ahead with {letter}, as you recommend.", r_other="Go ahead with {letter}.", r_later="Not yet. First I would like to know (   ).", options="The options", best="Recommended", plus="for", minus="against", cost="cost and time",
               next="What comes next", minutes="about {n} min to read", causes="Why it happened", because="and why was that?", guess="a guess", changes="What changes", who_when="who, from when", proof="how to tell"),
}


KINDS = ("overview", "research", "progress", "decision", "lookback")  # what a report is for; the first is the usual one
NUMBERED = {"figure": "fig", "plot": "fig", "equation": "eq", "table": "tab", "conditions": "tab", "check": "tab"}  # numbered through the page


class Trouble(Exception):
    """The report cannot be drawn as written: why, and where."""


# ── the record ────────────────────────────────────────────────────────────────────────────────────────────────────

OUT = ("dropped", "removed")  # no longer the plan's to do: a task given up, and one taken off the plan (it is in no count)


def a_task(ident, at, item=None):
    """A task as a report keeps it, first seen at ``at`` (as the plan had it, ``item``). When one that was at work or done
    already had begun or ended is not known (began, done); ``by``: the time by which it was done, then."""
    item = item or {}
    return {"id": ident, "title": item.get("title") or "", "owner": item.get("owner"), "status": item.get("status") or "todo", "since": None,
            "added": at, "done": None, "by": at if item.get("status") == "done" else None, "reopened": 0, "blocked": 0, "began": None, "in": True}


def spans_of(b, history, end, base=None):
    """Each task as the plan's history tells it, and the stretches it was being worked on: [{task, owner, start, stop}].
    ``base``: the plan that the history starts from, for a board whose plan is older than its history (its first line has
    no changes to tell). A task taken off the plan is kept as removed, for the work done on it till then."""
    tasks, spans = {}, []
    start = b.epoch(history[0].get("at")) if history and base else None
    for item in b.normal_plan(base)["tasks"] if start is not None else ():
        tasks[item["id"]] = task = a_task(item["id"], start, item)
        task.update(added=b.epoch(item.get("added_at") or "") or start, since=start if task["status"] == "working" else None)

    def close(task, at):
        if task["since"] is not None:
            spans.append({"task": task["id"], "owner": task["owner"], "start": task["since"], "stop": max(at, task["since"])})
            task["since"] = None

    for entry in history:
        at = b.epoch(entry.get("at"))
        for edit in entry.get("edits") or []:
            if at is None or not isinstance(edit, dict) or edit.get("kind") != "task" or not edit.get("id"):
                continue
            after = edit.get("after") if isinstance(edit.get("after"), dict) else {}
            if edit.get("action") == "remove":
                if edit["id"] in tasks:
                    close(tasks[edit["id"]], at)
                    tasks[edit["id"]].update(status="removed", thread=(edit.get("before") or {}).get("thread"))
                continue
            if edit["id"] not in tasks or tasks[edit["id"]]["status"] == "removed":  # (another task by an old one's id)
                tasks[edit["id"]] = a_task(edit["id"], at)
            task = tasks[edit["id"]]
            task["title"] = after.get("title") or task["title"]
            owner = after.get("owner") if "owner" in after else edit.get("owner") or task["owner"]
            status = after.get("status") or ("dropped" if edit.get("action") == "drop" else task["status"])
            if owner != task["owner"] and task["since"] is not None:
                close(task, at)  # handed over: the first one's stretch ends here
                task["owner"] = owner
                if status == "working":
                    task["since"] = at
            task["owner"] = owner
            if status != task["status"]:
                if status == "working":
                    task["reopened"] += task["status"] == "done"
                    task["since"], task["began"] = at, task["began"] or at
                else:
                    close(task, at)
                    task["blocked"] += status == "blocked"
                    task["done"], task["by"] = at if status == "done" else None, None
                task["status"] = status
    for task in tasks.values():
        close(task, end)
    return tasks, sorted(spans, key=lambda span: span["start"])


def since_when(b, text):
    """The time a report starts from: 7d or 36h ago, or an ISO time or date."""
    found = re.fullmatch(r"(\d{1,4})\s*([dh])", text.strip())
    at = b.time.time() - int(found.group(1)) * (86400 if found.group(2) == "d" else 3600) if found else b.epoch(text.strip())
    if at is None:
        raise Trouble("--since takes 7d, 36h, or a date such as 2026-12-16, not %r" % text)
    return at


def themes_named(plan, asked):
    """The ids of the plan's themes (threads) that ``asked`` names, by id or title."""
    known, found = {thread["id"]: thread.get("title") or thread["id"] for thread in plan["threads"]}, []
    for one in asked or ():
        match = [key for key, title in known.items() if one in (key, title)] or [key for key, title in known.items() if one.lower() in title.lower()]
        if len(match) != 1:
            raise Trouble("%s theme %r in the plan. Themes: %s" % ("more than one" if match else "there is no", one, ", ".join(
                "%s (%s)" % (key, title) for key, title in known.items()) or "none"))
        found += match
    return found


def of_themes(b, themes, tasks, spans, runs, posts, history, decisions):
    """Only what belongs to some themes of the plan: their tasks, the work and the runs for them, and the posts, plan
    changes and decisions that name one of them."""
    tasks = {key: task for key, task in tasks.items() if task["theme"] in themes}
    if not tasks:
        raise Trouble("no task of the plan belongs to %s" % ", ".join(themes))
    names = re.compile(r"(?<![\w-])(?:%s)(?![\w-])" % "|".join(re.escape(key) for key in sorted([*tasks, *themes], key=len, reverse=True)))
    cited = set(re.findall(r"\bD\d+\b", " ".join(str(task.get("note") or "") for task in tasks.values())))
    return (tasks, [span for span in spans if span["task"] in tasks], [run for run in runs if run.get("for") in tasks],
            [post for post in posts if names.search("%s %s" % (post.get("subject"), post.get("body")))],
            [entry for entry in history if any(isinstance(edit, dict) and edit.get("id") in {*tasks, *themes} for edit in entry.get("edits") or [])],
            [item for item in decisions if str(item.get("id")) in cited or names.search("%s %s" % (item.get("quote"), item.get("note")))])


def gather(b, name, fresh=True, since=None, themes=()):
    """All a report may draw on, from the board's own record (and, where it answers, the dashboard); with ``since``,
    what happened from then on; with ``themes``, what belongs to these themes of the plan."""
    directory, board, members, plan = b.load(name)
    plan, roster = b.normal_plan(plan), members["members"]
    mail = None
    if fresh:
        try:
            mail = b.board_mail(name, with_outside=False)
        except (SystemExit, OSError, ValueError) as error:
            print("note: the newest posts could not be gathered (%s); the report uses those the board keeps" % error, file=sys.stderr)
    # The first successful query may itself record the Mail. Keep the checked result even
    # when writing its cache failed. A fallback must belong to the board as it is now.
    current = b.read_json(directory / "board.json", {})
    if b.board_moved(board, current):
        raise Trouble("the board moved while the report was gathering its posts. Try again")
    saved = mail is None or bool(mail.get("stale"))
    gathered = b.saved_posts(directory, current) if saved else mail["posts"]
    posts = sorted((p for p in gathered if b.is_number(p.get("ts_unix"))), key=lambda p: p["ts_unix"])
    history, runs, decisions = b.read_history(directory), b.read_runs(directory), b.read_decisions(directory)
    begin = b.epoch(board.get("created_at")) or (posts[0]["ts_unix"] if posts else b.time.time())
    closed = board.get("closed") if isinstance(board.get("closed"), dict) else {}
    stamps = [post["ts_unix"] for post in posts] + [b.epoch(entry.get("at")) for entry in history] + [b.epoch(run.get("ended")) for run in runs]
    end = max([stamp for stamp in stamps if stamp] + [begin + 60])
    if closed.get("at") and b.epoch(closed["at"]):
        end = min(max(end, begin + 60), b.epoch(closed["at"]) + 60) if b.epoch(closed["at"]) > begin else end
    posts = [post for post in posts if post["ts_unix"] <= end]
    named = {int(post["id"]): post for post in posts}  # any of them may be cited, whatever part of the board the report covers
    tasks, spans = spans_of(b, history, end, b.read_version(directory, history[0].get("version")) if history and history[0].get("kind") == "baseline" else None)
    planned = {task["id"]: task for task in plan["tasks"]}
    # The plan has the last word on which tasks there are and how each stands: a change by hand, or one cut off before its
    # history line, is in no edit. When it was done is not known then.
    for task_id, now in planned.items():
        if task_id not in tasks or tasks[task_id]["status"] == "removed":
            tasks[task_id] = dict(a_task(task_id, end, now), added=b.epoch(now.get("added_at") or "") or end)
        elif tasks[task_id]["status"] != (now.get("status") or "todo"):
            tasks[task_id].update(status=now.get("status") or "todo", done=None, by=end if now.get("status") == "done" else None)
    for task_id in tasks.keys() - planned.keys():
        tasks[task_id]["status"] = "removed"
    for task_id, task in tasks.items():
        now = planned.get(task_id, {})
        task.update(title=now.get("title") or task["title"], theme=now.get("thread") or task.get("thread"), verified=bool(now.get("evidence")), note=now.get("note"), now=now)
    themes, unfinished = themes_named(plan, themes), {key for key, task in tasks.items() if task["status"] not in ("done", *OUT)}
    if themes:
        tasks, spans, runs, posts, history, decisions = of_themes(b, themes, tasks, spans, runs, posts, history, decisions)
        moved = [task["began"] or task["added"] for task in tasks.values()] + [span["start"] for span in spans] + [b.epoch(run.get("began")) or end for run in runs]
        begin = max(begin, min(moved))
        end = max([begin + 60] + [span["stop"] for span in spans] + [task["done"] or 0 for task in tasks.values()] + [b.epoch(run.get("ended")) or 0 for run in runs]
                  + [post["ts_unix"] for post in posts])
        posts = [post for post in posts if post["ts_unix"] >= begin]
    done_at, whole = sorted(task["done"] for task in tasks.values() if task["status"] == "done" and task["done"]), (begin, end)
    paced = [(task["added"], (task["done"] or task["by"]) if task["status"] == "done" else None) for task in tasks.values() if task["status"] not in OUT]
    if since is not None and since > begin:
        if since > end:
            raise Trouble("nothing has happened on board %s since %s" % (name, clock(since, True)))
        end = max(end, since + 60)
        begin, posts = since, [post for post in posts if post["ts_unix"] >= since]
        runs = [run for run in runs if (b.epoch(run.get("ended")) or 0) >= since]
        history = [entry for entry in history if (b.epoch(entry.get("at")) or 0) >= since]
        spans = [dict(span, start=max(span["start"], since)) for span in spans if span["stop"] > since]
        busy = {span["task"] for span in spans}
        for key, task in tasks.items():  # in the period: worked on or finished in it (a title changed since is no work)
            task["in"] = key in busy or (task["done"] or 0) >= since
    rows = b.rows_of_mail(board, b.live_states()) or {}
    try:
        used = {item["agent"]: sum(model["total"] for model in item["models"].values()) for item in b.usage_report(
            name, since_text=None if since is None else datetime.datetime.fromtimestamp(since).astimezone().isoformat())["agents"] if item["counted"]}
    except (SystemExit, OSError, ValueError, KeyError):
        used = {}
    if themes:
        used = {}  # nobody counts tokens by theme
    kept = []
    for run in runs:
        start, stop = b.epoch(run.get("began")), b.epoch(run.get("ended"))
        if stop:
            kept.append({"agent": run.get("agent"), "name": run.get("run") or run.get("what") or "", "what": run.get("what") or run.get("run") or "",
                         "start": min(max(begin, start or stop), stop), "stop": stop, "exit": run.get("exit"), "for": run.get("for")})
    wrote, done = collections.Counter(post.get("sender") for post in posts), collections.Counter()
    for task in tasks.values():
        done[task["owner"]] += task["status"] == "done" and task["in"]
    if themes:  # those who had a hand in them
        hands = {item.get("owner") or item.get("agent") for item in spans + kept} | {task["owner"] for task in tasks.values()} | set(wrote)
        roster = {agent: record for agent, record in roster.items() if agent in hands}
    gone = {item.get("owner") or item.get("agent") for item in spans + kept} - set(roster) - {None}  # worked here, no longer listed
    roster = dict(roster, **{agent: {"desired": "left"} for agent in gone})
    order = sorted(roster, key=b.coordinator_first(board, roster))
    people = [{"name": agent, "role": roster[agent].get("role") or "", "left": roster[agent].get("desired") == "left",
               "model": (rows.get(agent) or {}).get("model"), "posts": wrote[agent], "done": done[agent], "tokens": used.get(agent),
               "coordinator": agent == board.get("coordinator")} for agent in order]
    talk = collections.Counter()
    for post in posts:
        for reader, how in (post.get("recipients") or {}).items():
            if isinstance(how, dict) and how.get("kind") == "to" and reader != post.get("sender"):
                talk[(post.get("sender"), reader)] += 1
    undone, everything = [task for task in tasks.values() if task["status"] not in ("done", *OUT)], dict(tasks)
    tasks = {key: task for key, task in tasks.items() if task["in"]}
    live = [task for task in tasks.values() if task["status"] not in OUT]
    return b.SimpleNamespace(
        name=name, directory=directory, dir=Path(board.get("dir") or directory.parent.parent), goal=plan["goal"], begin=begin, end=end,
        coordinator=board.get("coordinator"), posts=posts, saved_posts=saved, by_id=named, tasks=tasks, live=live, spans=spans,
        runs=kept, all_decisions=decisions, people=people, themes={item["id"]: item.get("title") or item["id"] for item in plan["threads"]},
        planned=[(task["theme"], task["status"]) for task in everything.values() if task["status"] not in OUT],
        decisions=[item for item in decisions if since is None or (b.epoch(item.get("at")) or 0) >= since], talk=talk, tokens=sum(used.values()) or None, history=history,
        revisions=[entry for entry in history if entry.get("bumped") and entry.get("why")],
        done=sum(task["status"] == "done" for task in live), undone=undone, unfinished=unfinished, period=since is not None, closed=bool(closed), whole=whole, paced=paced,
        scope=[plan_theme.get("title") or plan_theme["id"] for plan_theme in plan["threads"] if plan_theme["id"] in themes],
        before=sum(since - (end - since) <= at < since for at in done_at) if since is not None else None)


# ── words and numbers ─────────────────────────────────────────────────────────────────────────────────────────────

def esc(text):
    return html.escape(str(text if text is not None else ""), quote=True)


def clock(stamp, day=False):
    at = datetime.datetime.fromtimestamp(stamp)
    return at.strftime("%m-%d %H:%M" if day else "%H:%M")


def length(seconds, lang):
    minutes = int(round(seconds / 60.0))
    if minutes < 60:
        return "%d 分" % minutes if lang == "ja" else "%d min" % minutes
    if minutes < 48 * 60:
        hours, rest = divmod(minutes, 60)
        if lang == "ja":
            return "%d 時間" % hours + (" %d 分" % rest if rest else "")
        return "%d h" % hours + (" %d min" % rest if rest else "")
    days = seconds / 86400.0
    return ("%.1f 日" if lang == "ja" else "%.1f days") % days


def count(number, lang):
    """A large number as a person says it: 3.0 億, 1,204 万, 296 M."""
    if lang == "ja":
        if number >= 1e8:
            return "%.1f 億" % (number / 1e8)
        if number >= 1e5:
            return "{:,.0f} 万".format(number / 1e4)
    else:
        for size, unit in ((1e9, "B"), (1e6, "M")):
            if number >= size:
                return "%.1f %s" % (number / size, unit) if number < 10 * size else "%.0f %s" % (number / size, unit)
    return "{:,.0f}".format(number)


def facts(record, lang):
    """The numbers a writer may name in the text as {{name}}: the Board fills them in, so nobody copies one wrong."""
    ran = sum(run["stop"] - run["start"] for run in record.runs)
    long = record.end - record.begin > 86400
    return {"span": length(record.end - record.begin, lang), "begin": clock(record.begin, True), "end": clock(record.end, long),
            "tasks.done": str(record.done), "tasks.total": str(len(record.live)), "posts": count(len(record.posts), lang),
            "runs": str(len(record.runs)), "runs.time": length(ran, lang), "runs.failed": str(sum(run["exit"] not in (None, 0) for run in record.runs)),
            "people": str(len(record.people)), "tokens": count(record.tokens, lang) if record.tokens else "–",
            "decisions": str(len(record.decisions)), "revisions": str(len(record.revisions)), "coordinator": record.coordinator or "",
            "tasks.left": str(len(record.undone)), "tasks.doing": str(len(state_of(record, "doing"))), "tasks.waiting": str(len(state_of(record, "waiting"))),
            "tasks.todo": str(len(state_of(record, "todo")))}


def state_of(record, state):
    """The tasks that are done (in the period), under way, waiting (for somebody's answer, or a time) or to come (what comes
    before them is not done, or nobody has begun), what moved last first."""
    if state == "done":
        return sorted((task for task in record.live if task["status"] == "done"), key=lambda task: task["done"] or 0, reverse=True)
    open_ = record.unfinished  # of the whole plan: what a theme waits for may lie outside it

    def held(task):
        if task["status"] in ("working", "review") and not task["now"].get("needs"):
            return "doing"
        if any(other in open_ for other in task["now"].get("after") or []) and task["status"] in ("todo", "waiting"):
            return "todo"  # its turn has not come: an answer it needs is not asked for yet
        return "waiting" if task["status"] in ("waiting", "blocked") or task["now"].get("needs") else "todo"
    return sorted((task for task in record.undone if held(task) == state), key=lambda task: task["began"] or task["added"], reverse=state != "todo")


def language(text):
    return "ja" if re.search(r"[぀-ヿ一-鿿]", text) else "en"


# ── what the writer reads ─────────────────────────────────────────────────────────────────────────────────────────

def signals(record):
    """Where things may not have gone as planned, what weighs most first: a writer looks here for what did not go well."""
    said = []
    for task in record.live:
        worked = sum(span["stop"] - span["start"] for span in record.spans if span["task"] == task["id"])
        if task["reopened"]:
            said.append((3, worked, "済んだはずの作業がやり直しになった：%s「%s」（%d 回）" % (task["id"], task["title"], task["reopened"])))
        if task["blocked"]:
            said.append((3, worked, "止まったことのある作業：%s「%s」" % (task["id"], task["title"])))
    said += [(2, 0, "やめた作業：%s「%s」" % (task["id"], task["title"])) for task in record.tasks.values() if task["status"] == "dropped"]
    said += [(3, run["stop"] - run["start"], "失敗した計算（または止めた計算）：%s「%s」 %s–%s、exit %s" % (
        run["agent"], run["name"], clock(run["start"], True), clock(run["stop"]), run["exit"])) for run in record.runs if run["exit"] not in (None, 0)]
    said += [(2, post["ts_unix"] - record.end, "直し・失敗に触れた投稿：#%s %s：%s" % (post["id"], post.get("sender"), subject(post)))
             for post in record.posts if TROUBLED.search(subject(post))]
    stamps = sorted({post["ts_unix"] for post in record.posts} | {span["start"] for span in record.spans} | {span["stop"] for span in record.spans})
    gaps = sorted(((later - sooner, sooner) for sooner, later in zip(stamps, stamps[1:])), reverse=True)[:3]
    said += [(3, gap, "長く動きがなかった時間：%s から %s" % (clock(at, True), length(gap, "ja"))) for gap, at in gaps if gap > max(1800, 0.05 * (record.end - record.begin))]
    return [text for _, _, text in sorted(said, key=lambda item: (-item[0], -item[1]))]


TROUBLED = re.compile(r"訂正|修正|直し|誤り|間違|まちが|やり直|失敗|中止|差し戻|不合格|不一致|FAIL|fix|wrong|retry|redo", re.I)
MARKED = re.compile(r"\[(?:done|decision|plan|owner|blocked|start|adopted)\b", re.I)


def subject(post):
    """A post's subject without the board's own mark."""
    return re.sub(r"^\[[^\]]*\]\s*", "", str(post.get("subject") or ""))


def telling(record, most):
    """The posts a writer should see the subjects of, in their order: all of them, or on a long board those that tell most
    (what was done, decided, planned or put right, then the coordinator's)."""
    if len(record.posts) <= most:
        return record.posts
    weigh = lambda post: (3 * bool(MARKED.search(subject(post))) + 2 * bool(TROUBLED.search(subject(post))) + (post.get("sender") == record.coordinator), post["ts_unix"])
    return sorted(sorted(record.posts, key=weigh, reverse=True)[:most], key=lambda post: post["ts_unix"])


NAMED = re.compile(r"(?<![\w/.-])((?:~?/)?(?:[\w.+-]+/)*[\w+-][\w.+-]*\.(?:png|jpe?g|webp|gif|mp4|mov|m4v|webm|csv|tsv|md|txt|json|log))(?![\w-])", re.I)
CITED = re.compile(r"(?:doi\.org/|doi:\s*)(10\.\d{4,9}/[^\s)\]」、。]+)|\b(arXiv:\s*\d{4}\.\d{4,5})", re.I)


def files_of(record):
    """The project's files a report may rest on, newest first: pictures and films, tables of numbers (CSV), and the reports
    that the plan names, each with the task it came of. What the plan or a post names is found where it lies; besides, the
    newest of the usual folders."""
    if getattr(record, "files", None):
        return record.files
    found, sizes = collections.OrderedDict(), {}  # {path: (when it was written, named, the task)}

    def take(path, named, task=None):
        try:
            path = path.resolve()
            if path in found or not path.is_file() or not (record.dir.resolve() in path.parents):
                return
            stat = path.stat()
        except (OSError, RuntimeError):
            return
        if stat.st_mtime >= record.begin - 60:
            found[path], sizes[path] = (stat.st_mtime, named, task), stat.st_size

    def content(path):
        """What tells a table from another of the same name: a sweep writes many that are as long as one another."""
        try:
            with open(path, "rb") as handle:
                return path.name, sizes[path], hashlib.sha256(handle.read(65536)).digest()
        except OSError:
            return path
    said = [(" ".join(str(item) for field in ("artifacts", "evidence", "briefs", "note") for item in (
        task["now"].get(field) if isinstance(task["now"].get(field), list) else [task["now"].get(field) or ""])), task) for task in {**record.tasks, **{task["id"]: task for task in record.undone}}.values()]
    said += [(str(post.get("body") or ""), None) for post in reversed(record.posts)]
    for text, task in said:
        for name in NAMED.findall(text):
            take(Path(name).expanduser() if name.startswith(("/", "~")) else record.dir / name, True, task)
    for folder in ("deliverables", "figures", "results", "out", "reports", "."):
        looked, places = 0, [(0.0, str(record.dir / folder))]
        while places and looked < 40000:  # the places changed last first: an old sweep of thousands of files hides nothing
            place = heapq.heappop(places)[1]
            try:
                here = sorted(((-entry.stat(follow_symlinks=False).st_mtime, entry.name, entry) for entry in os.scandir(place) if not entry.name.startswith((".", "__"))))
            except OSError:
                continue
            looked, here = looked + len(here), [entry for _, _, entry in here]
            if folder != ".":
                for entry in here:
                    if entry.is_dir(follow_symlinks=False) and not re.match(r"node_modules|venv|tests?$|test_|cache|frames?$|tmp$", entry.name):
                        heapq.heappush(places, (-entry.stat(follow_symlinks=False).st_mtime, entry.path))
            for ends, most in ((PICTURES + FILMS, 4), ((".csv", ".tsv"), 3)) + ((((".md",), 3),) if folder in ("deliverables", "reports") else ()):
                for entry in [entry for entry in here if entry.name.lower().endswith(ends)][:most]:
                    take(Path(entry.path), False)
    newest = sorted(found.items(), key=lambda item: -item[1][0])
    of = lambda ends: [(path, at, named, task) for path, (at, named, task) in newest if path.name.lower().endswith(ends)]
    tables, once = of((".csv", ".tsv")), {}
    for item in tables:
        once.setdefault(content(item[0]), item)  # the newest of several copies
    record.files = of(PICTURES + FILMS), list(once.values()), [item for item in of((".md",)) if item[3] or not item[2]]
    return record.files


def pictures_of(record, most=40):
    """Pictures and films the team made while the board ran, those it named first, no folder more than a few times."""
    listed, folders = [], collections.Counter()
    for path, _, _, _ in sorted(files_of(record)[0], key=lambda item: (not item[2], -item[1])):
        folders[path.parent] += 1
        if folders[path.parent] <= 6:
            listed.append(path)
    return listed[:most]


def table_line(record, path, at):
    """A CSV file in a line: its columns and how many rows, for whoever wants to draw it."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as handle:
            head, rows = "", 0
            for line in handle:
                if not head and line.strip() and not line.startswith("#"):
                    head = line.strip()
                elif head and line.strip():
                    rows += 1
                if rows > 2000000:
                    break
    except OSError:
        return None
    names = [name.strip() for name in re.split(r"[,\t;]", head)]
    return "- `%s`（%s、%d 行）：%s%s" % (path.relative_to(record.dir.resolve()), clock(at, True)[:5], rows, ", ".join(names[:14]), " … 全部で %d 列" % len(names) if len(names) > 14 else "")


def active(record):
    """How long somebody worked or something ran: stretches less than 20 minutes apart count as one."""
    stretches = sorted([(span["start"], span["stop"]) for span in record.spans + record.runs] + [(post["ts_unix"], post["ts_unix"]) for post in record.posts])
    total, start, stop = 0.0, None, None
    for first, last in stretches:
        if start is None or first > stop + 1200:
            total, start, stop = total + (stop - start if start is not None else 0), first, last
        else:
            stop = max(stop, last)
    return total + (stop - start if start is not None else 0)


HOLDS = {"progress": dict(posts=40, runs=12, tasks=40, revisions=12), "decision": dict(posts=80, runs=20)}  # a shorter report needs less to read


def digest(b, record, kind=KINDS[0]):
    """The board's record in one file of a few pages, for the coordinator to write from (it holds no post's body)."""
    known, long, most = facts(record, "ja"), record.end - record.begin > 86400, dict(LONG, **HOLDS.get(kind, {}))
    lines = ["# 材料：掲示板 %s（%s）" % (record.name, WORDS["ja"]["k_" + kind]), "", "Board が記録から作った。レポートを書くために読む。直さなくてよい。", "",
             "- 目標：%s" % record.goal]
    if getattr(record, "saved_posts", False):
        lines.append("- 最新分を確認できなかったため、保存済みの投稿だけを使用した。")
    if record.scope:
        lines.append("- 範囲：計画のテーマ「%s」だけ（投稿は、そのテーマの作業を名指ししているもの）" % "」「".join(record.scope))
    lines += ["- 期間：%s から %s（%s。だれかが動いていた時間は、合わせて %s）" % (known["begin"], known["end"], known["span"], length(active(record), "ja")),
              "- 作業：済み %s / %s、計画の見直し %s 回、決定 %s 件%s" % (known["tasks.done"], known["tasks.total"], known["revisions"], known["decisions"],
                                                        "" if record.before is None else "（前の同じ長さの期間に済んだ作業は %d 件）" % record.before),
              "- 投稿 %s、計算 %s 本（計 %s。順番を待った時間も入る。うち %s 本は、失敗か、わざと止めたもの）、トークン %s" % (
                  known["posts"], known["runs"], known["runs.time"], known["runs.failed"], known["tokens"])]

    def part(title, rows, limit=None, more="", head=()):
        """A part of the material; ``rows`` beyond ``limit`` are only counted, with where to read them."""
        if rows:
            lines.extend(["", "## " + title, ""] + list(head) + rows[:limit] + (["", "（ほかに %d 件%s）" % (len(rows) - limit, more)] if limit and len(rows) > limit else []))
    pictures, tables, papers = files_of(record)
    where = lambda path: path.relative_to(record.dir.resolve())
    asked = re.findall(r"[一-鿿]{2,}|[ァ-ヺー]{2,}|[A-Za-z0-9][\w.-]+", getattr(record, "about", ""))
    fits = lambda item: sum(word in "%s %s %s" % (item[0], item[3]["title"] if item[3] else "", text_of(item[0])[:300]) for word in asked) if asked else 0
    shown, groups = [], collections.Counter()
    for path, at, _, task in sorted(papers, key=lambda item: (-fits(item), -item[1])):  # what fits the words it was asked with, then the newest
        groups[task["theme"] if task else "handed over"] += 1
        if groups[task["theme"] if task else "handed over"] <= (5 if len(record.themes) > 1 and not record.scope else 14):
            shown.append("- `%s`（%s%s）" % (where(path), clock(at, True)[:5], "、作業「%s」" % task["title"][:60] if task else ""))
    part("先に読む報告（計画に書いてあるファイル、新しい順）。大事な数字と理由は、投稿よりここにあることが多い", shown, 30)
    if kind in ("progress", "decision"):
        def standing(task):
            now, waits = task["now"], [str(other) for other in task["now"].get("after") or [] if other in record.unfinished]
            return "- `%s` %s（%s、%s%s%s%s）" % (task["id"], task["title"], task["owner"] or "担当なし", task["status"], "、返事を待つ相手：%s" % now["needs"] if now.get("needs") else "",
                                              "、先に済むのを待つ：%s" % ", ".join(waits) if waits else "", "、見込み %s" % clock(b.epoch(now["eta"]), True) if b.epoch(now.get("eta")) else "")
        for state, title in (("doing", "いま動いている作業"), ("waiting", "待っている作業"), ("todo", "これからの作業")):
            part(title, [standing(task) for task in state_of(record, state)], 25)
    part("うまくいかなかったことの手がかり", ["- " + text for text in signals(record)] or ["- 記録からは見つからない"], most["signals"])
    part("計画の見直し", ["- %s v%s：%s" % (clock(b.epoch(entry["at"]), long), entry.get("version"), entry["why"]) for entry in record.revisions][::-1],
         most["revisions"], "。orrery-board plan %s --history" % record.name)
    themes = collections.OrderedDict()
    for task in sorted(record.live, key=lambda task: task["began"] or task["added"]):
        themes.setdefault(task["theme"], []).append(task)
    part("テーマごとの進み（1 つだけのレポートにするなら、--theme に ID を書く）", ["- `%s` %s：済み %d / %d" % (theme or "–", record.themes.get(theme) or "（テーマなし）", sum(task["status"] == "done" for task in tasks), len(tasks))
                          for theme, tasks in themes.items()] if len(themes) > 1 else [])
    rows = []
    for task in sorted(record.live, key=lambda task: task["began"] or task["added"]):
        own = [span for span in record.spans if span["task"] == task["id"]]
        took = sum(span["stop"] - span["start"] for span in own)
        rows.append((task["status"] != "done", bool(task["reopened"] or task["blocked"]), took, "| `%s` %s | %s | %s | %s | %s |" % (
            task["id"], task["title"].replace("|", "/"), task["owner"] or "–",
            "%s–%s" % (clock(own[0]["start"], long), clock(own[-1]["stop"], long)) if own else "–", length(took, "ja") if own else "–", task["status"])))
    kept = {id(row) for row in sorted(rows, key=lambda row: row[:3], reverse=True)[:most["tasks"]]}
    part("作業" + ("" if len(rows) <= most["tasks"] else "（終わっていないもの、やり直したもの、長くかかったものから %d 件。全部で %d 件）" % (most["tasks"], len(rows))),
         [row[3] for row in rows if id(row) in kept], head=["| 作業 | 担当 | 始まり–終わり | かかった時間 | 状態 |", "| --- | --- | --- | --- | --- |"])
    ran = sorted(record.runs, key=lambda run: (run["exit"] not in (None, 0), run["stop"] - run["start"]), reverse=True)[:most["runs"]]
    part("計算" + ("" if len(record.runs) <= most["runs"] else "（失敗したものと、長かったものから %d 本。全部で %d 本）" % (most["runs"], len(record.runs))),
         ["- %s %s：%s（%s–%s、%s%s）" % (run["agent"], run["name"], run["what"][:120], clock(run["start"], long), clock(run["stop"], long),
                                       length(run["stop"] - run["start"], "ja"), "" if run["exit"] is None else "、exit %s" % run["exit"])
          for run in sorted(ran, key=lambda run: run["start"])])
    part("オーナーの決定", ["- %s %s：「%s」%s" % (
        item.get("id"), str(item.get("at"))[5:16].replace("T", " "), str(item.get("quote") or "").replace("\n", " ")[:160],
        "（%s）" % str(item["note"]).replace("\n", " ")[:80] if item.get("note") else "") for item in record.decisions][::-1],
         most["revisions"], "。orrery-board decide %s --list" % record.name)
    told = telling(record, most["posts"])
    part("投稿（中身は orrery-board posts %s --id <番号> で読む%s）" % (
        record.name, "" if len(told) == len(record.posts) else "。全部で %d 件のうち、完了・決定・計画・直しにかかわる %d 件" % (len(record.posts), len(told))),
         ["- #%s %s %s：%s" % (post["id"], clock(post["ts_unix"], long), post.get("sender"), subject(post)[:160]) for post in told])
    if kind == "research":
        cited = collections.OrderedDict((found.group(1) or found.group(2), None) for post in record.posts for found in CITED.finditer(str(post.get("body") or "")))
        part("投稿に出てくる文献（番号は、書く前に自分で確かめる）", ["- %s" % name for name in cited], 30)
    if kind in ("research", "decision", "progress"):
        part("グラフにできる表（CSV、新しい順）", [line for line in (table_line(record, path, at) for path, at, _, _ in sorted(tables, key=lambda item: (not item[2], -item[1]))[:14]) if line])
    when = {path: at for path, at, _, _ in pictures}
    part("使えそうな絵と動画（プロジェクトのフォルダから見た場所。計画や投稿に出てくるものを先に、新しい順）", ["- %s（%s）" % (where(path), clock(when[path], True)[:5]) for path in pictures_of(record)])
    return "\n".join(lines) + "\n"


def skeleton(record, kind=KINDS[0]):
    """The file the coordinator fills in: the order that this kind is read in, and what each part is for. What the owner is
    to decide comes right after the title; how it was done in detail comes last."""
    shown = [path.relative_to(record.dir.resolve()) for path in pictures_of(record) if path.suffix.lower() in PICTURES] if kind in ("overview", "research", "lookback") else []
    cover = "::: cover image=%s\n:::\n\n" % shown[0] if shown and kind != "research" else ""
    words = "::: words\n- <この板だけの言葉> | <ふつうの言葉。先に 5〜10 行書く。ページには出ない>\n:::\n\n"
    ask = "::: ask title=\"<決めてほしいことを、1 文で。なければ「いま決めてほしいことはありません」と書く>\"\n<決めるのに要ること。1〜3 文。なければ、次に伺うのはいつ、何についてか>\n:::\n\n"
    good = "::: good title=\"<うまくいったこと>\" post=<番号> next=\"<次も続けること>\"\n<何が起きて、なぜうまくいったか。2〜3 文>\n:::\n\n"
    bad = "::: bad title=\"<うまくいかなかったこと>\" post=<番号> next=\"<次に生かすこと>\"\n<何が起き、いつ気づき、なぜそうなり、どう直したか。2〜3 文>\n:::\n\n"
    return {
        "overview": "# <何ができたか、何が分かったかを、1 文で>\n\n> <それがどれくらい確かか、何に使えるか。題をくり返さない。1〜2 文>\n\n" + words + cover + ask
        + "## 何をしたか\n\n<はじめて読む人のために、何を、なぜ、どうやって作ったか（調べたか）を 3〜5 文で>\n\n"
          "::: summary\n- <分かったこと・できたこと 1>\n- <分かったこと 2>\n- <分かったこと 3>\n:::\n\n"
          "::: numbers show=\"span tasks posts runs tokens\"\n:::\n\n"
        + ("::: images title=\"できたもの\"\n- %s | <何の絵か>\n:::\n\n" % shown[0] if shown else "")
        + "::: reproduce title=\"できたものの場所\"\n- <何か> | <ファイルの場所>\n:::\n\n"
          "## うまくいったこと・いかなかったこと\n\n" + good + bad
        + "::: timeline\n- <時刻> | <山場をひとことで> | <何が変わったか>\n:::\n\n::: open\n- <残っていること、次にすること>\n:::\n",
        "research": "# <分かったことを、1 文で。残っていることがあれば、それも>\n\n> <どの条件で、どこまで確かか。題をくり返さない。1〜2 文>\n\n" + words + ask
        + "::: abstract\n- 問い | <何を知りたかったか>\n- 方法 | <どう調べたか>\n- 結果 | <何が分かったか。大事な数字を 1 つか 2 つ>\n- 意味 | <何が言えるか。何はまだ言えないか>\n:::\n\n"
          "## 背景\n\n<なぜ調べたか。前は何が分かっていて、何が足りなかったか。3〜5 文>\n\n"
          "## 結果\n\n::: finding title=\"<言えること 1>\" level=<確か、おそらく、手がかり のどれか> why=\"<そう言える理由。だれが、どの方法で確かめたか>\" post=<番号>\n<根拠を 2〜4 文>\n:::\n\n"
        + "::: figure src=%s\n<どこを見ると、何が分かるか>\n:::\n\n" % (shown[0] if shown else "<絵の場所>")
        + "## 確かめ\n\n::: check title=\"<何との比べ>\" post=<番号>\n- <量> | <得た値> | <比べる値> | <許すずれ（2 % など）> | <比べた相手（理論、実験、別の計算）>\n:::\n\n"
          "## 限界\n\n::: limits\n- <確かめていないこと、使えない範囲> | <それが結果にどう効くか>\n:::\n\n"
          "## うまくいかなかったこと\n\n" + bad
        + "## 次の一手\n\n- <次に何をすると、何が分かるか>\n\n"
          "## 方法のくわしいこと\n\n<どう計算した（測った）か。ほかの人がやり直せるように>\n\n::: conditions title=\"計算の条件\"\n- <何> | <値と単位>\n:::\n\n"
          "::: reproduce\n- <何をするか> | <コマンドや、ファイルの場所>\n:::\n",
        "progress": "# <いまの調子を、1 文で。何が進み、何を待っているか>\n\n" + words
        + "::: status level=<順調、遅れぎみ、止まっている のどれか>\n<そう言える理由。いちばん大事なこと。1〜2 文>\n:::\n\n" + ask
        + "<何のための仕事か。1〜2 文。オーナーは板をいくつも持っていて、題だけでは思い出せない>\n\n"
          "::: numbers show=\"span tasks\"\n- <いちばん大事な数字> | <値> | <前の値や、許す線>\n:::\n\n"
          "::: tasks show=\"themes done doing waiting todo\"\n- <作業の ID> | <ふつうの言葉で、何をしたか・しているか>\n:::\n\n"
          "::: next\n- <いつ> | <何が終わるか、何が分かるか>\n:::\n" + ("\n::: pace\n:::\n" if len(record.paced) >= 6 and record.whole[1] - record.whole[0] >= 86400 else ""),
        "decision": "# <決めてほしいことを、1 文の問いで>\n\n> <おすすめと、その理由を、1〜2 文で>\n\n" + words
        + "::: ask\n<何の話か。なぜ、いま決めるのか。2〜4 文。期限（until=\"…\"）と、決めないとどうなるか（if-not=\"…\"）は、本当にあるときだけ、上の行に足す>\n:::\n\n"
          "::: reply\n:::\n\n"
          "::: options best=<A、B、C のどれか>\n- <案の名前> | <良い点> | <気になる点> | <費用と時間>\n- <案の名前> | <良い点> | <気になる点> | <費用と時間>\n:::\n\n"
          "## おすすめの理由\n\n<数字で比べる。どの点を重く見たか。3〜5 文>\n\n"
          "::: limits title=\"まだ分かっていないこと\"\n- <分かっていないこと> | <選んだあとで、どう効くか>\n:::\n\n"
          "## 決めたあとにすること\n\n- <まず何をするか。いつ分かるか。戻れるか>\n",
        "lookback": "# <いちばん大きな学びを、1 文で>\n\n> <何が起きて、何を変えるか。1〜2 文>\n\n" + words + cover + ask
        + "## 何が起きたか\n\n<はじめて読む人のために、何をしていて、何が起き、何を失ったか。3 文>\n\n"
          "::: causes title=\"<どの出来事か>\" post=<番号>\n- <起きたこと>\n- <なぜ、そうなったか>\n- <それは、なぜか>\n:::\n\n"
          "::: changes\n- <変えること> | <だれが、いつから> | <できているかを、どう確かめるか>\n:::\n\n"
          "## 続けること\n\n" + good
        + "::: timeline\n- <時刻> | <起きたこと> | <気づいたか、どう動いたか>\n:::\n\n::: open\n- <残っていること>\n:::\n",
    }[kind]


# ── the writer's file ─────────────────────────────────────────────────────────────────────────────────────────────

OPEN = re.compile(r"^:::+\s*([a-z][a-z-]*)\s*(.*?)\s*$")
SHUT = re.compile(r"^:::+\s*$")
GIVEN = re.compile(r"([a-z][a-z-]*)\s*[=＝]\s*(?:\"([^\"]*)\"|“([^”]*)”|「([^」]*)」|(\S+))")
UNFILLED = re.compile(r"<[^<>\n]{0,160}[぀-ヿ一-鿿][^<>\n]{0,160}>")


ALIASES = {("figure", "image"): "src", ("plot", "src"): "data", ("images", "src"): "title", ("cover", "src"): "image"}  # what a hand writes for it


def parse(text):
    """The report as [(kind, line, …)]: head (text), text (Markdown), block (name, attributes, body). What cannot be
    read stops the build, with its line."""
    title = lead = None
    nodes, plain, at, open_block = [], [], 1, None

    def flush():
        if any(line.strip() for line in plain):
            nodes.append(("text", at, "\n".join(plain).strip("\n")))
        plain.clear()

    lines = text.replace("\r\n", "\n").split("\n")
    for number, line in enumerate(lines, 1):
        if open_block is not None:
            if SHUT.match(line):
                nodes.append(("block",) + open_block[:3] + ("\n".join(open_block[3]).strip("\n"),))
                open_block = None
            elif OPEN.match(line) and OPEN.match(line).group(1) in BLOCKS:
                raise Trouble("line %d: block %s (line %d) is not closed: end it with a line of ::: before the next one" % (number, open_block[1], open_block[0]))
            else:
                open_block[3].append(line)
            continue
        found = OPEN.match(line)
        if found:
            flush()
            name, rest = found.groups()
            if name not in BLOCKS:
                near = difflib.get_close_matches(name, BLOCKS, 1, 0.6)
                raise Trouble("line %d: there is no block %r%s. Blocks: %s" % (number, name, ": did you mean %s?" % near[0] if near else "", ", ".join(sorted(BLOCKS))))
            given = {key: next((value for value in values if value), "") for key, *values in GIVEN.findall(rest)}
            left = GIVEN.sub("", rest).strip()
            if left:
                raise Trouble("line %d: cannot read %r after ::: %s (write key=value, with \"…\" round words with spaces)" % (number, left, name))
            given = {ALIASES.get((name, key), key): value for key, value in given.items()}
            unknown = sorted(set(given) - set(BLOCKS[name][1]))
            if unknown:
                raise Trouble("line %d: block %s takes %s, not %s" % (number, name, ", ".join(BLOCKS[name][1]) or "nothing", ", ".join(unknown)))
            open_block = (number, name, given, [])
        elif SHUT.match(line):
            raise Trouble("line %d: ::: closes no block" % number)
        elif title is None and line.startswith("# "):
            title = line[2:].strip()
        elif lead is None and title is not None and not nodes and line.startswith(">"):
            lead = line.lstrip("> ").strip()
            continue
        elif lead is not None and not nodes and not plain and line.startswith(">"):
            lead += line.lstrip("> ").strip()
        elif line.startswith("## "):
            flush()
            nodes.append(("head", number, line[3:].strip()))
        else:
            if not any(before.strip() for before in plain):  # its first line with words on it
                plain.clear()
                at = number
            plain.append(line)
    if open_block is not None:
        raise Trouble("line %d: block %s is never closed (end it with a line of :::)" % (open_block[0], open_block[1]))
    flush()
    if not title:
        raise Trouble("the report has no title: its first line is '# …'")
    return title, lead or "", nodes


WHOLE = r"`[^`\n]*`|(?<![\\$\w])\$(?![\s$])(?:[^$\n\\]|\\.)+?(?<!\s)\$(?![\w$])"  # code and formulas


def cells_of(line):
    """A line's cells, parted by | (or a wide ｜), but by none inside `code` or a formula."""
    cells = [""]
    for index, piece in enumerate(re.split("(%s)" % WHOLE, line)):
        first, *more = [piece] if index % 2 else re.split(r"[|｜]", piece)
        cells[-1] += first
        cells += more
    return [cell.strip() for cell in cells]


def rows_in(body):
    """The '- a | b | c' lines of a block, as lists of cells; a line that is not one is an error."""
    rows = []
    for line in body.split("\n"):
        if not line.strip():
            continue
        if not re.match(r"\s*[-*]\s+", line):
            raise Trouble("%r is not a line of the list: begin it with '- '" % line.strip()[:60])
        rows.append(cells_of(re.sub(r"^\s*[-*]\s+", "", line)))
    return rows


def segments(data):
    """A JPEG's parts before its picture: (marker, where it begins, where it ends)."""
    at = 2
    while at + 4 <= len(data) and data[at] == 0xFF and data[at + 1] != 0xDA:
        size = int.from_bytes(data[at + 2:at + 4], "big")
        yield data[at + 1], at, at + 2 + size
        at += 2 + size


def turn_of(data):
    """How far a camera's JPEG is to be turned clockwise to stand upright (its Exif orientation), in degrees."""
    for marker, start, stop in segments(data) if data[:2] == b"\xff\xd8" else ():
        part = data[start + 4:stop]
        if marker != 0xE1 or part[:6] != b"Exif\0\0" or part[6:8] not in (b"II", b"MM"):
            continue
        tiff, order = part[6:], "little" if part[6:8] == b"II" else "big"
        first = int.from_bytes(tiff[4:8], order)
        for index in range(int.from_bytes(tiff[first:first + 2], order)):
            entry = tiff[first + 2 + 12 * index:first + 14 + 12 * index]
            if int.from_bytes(entry[:2], order) == 0x0112:
                return {3: 180, 6: 90, 8: 270}.get(int.from_bytes(entry[8:10], order), 0)
    return 0


def bare(data):
    """The picture without what a camera, a phone or a program wrote beside it: where and when it was taken, with what,
    by whom. The colours' own data stays."""
    if data[:2] == b"\xff\xd8":
        kept, last = [data[:2]], 2
        for marker, start, stop in segments(data):
            if marker in (0xE0, 0xE2, 0xEE) or not (0xE0 <= marker <= 0xEF or marker == 0xFE):
                kept.append(data[start:stop])
            last = stop
        return b"".join(kept) + data[last:]
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        kept, at = [data[:8]], 8
        while at + 12 <= len(data):
            size, kind = int.from_bytes(data[at:at + 4], "big"), data[at + 4:at + 8]
            if kind[:1].isupper() or kind in (b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"sBIT", b"bKGD", b"pHYs"):
                kept.append(data[at:at + 12 + size])
            at += 12 + size
        return b"".join(kept)
    return data


def lighter(source, width, work):
    """The picture no wider than ``width`` and light enough for a page, made with macOS's sips (elsewhere: as it is). A
    drawing with thin lines, or one that lets the ground through, stays a PNG where that is not too heavy."""
    if not shutil.which("sips"):
        return source
    turn = turn_of(source.read_bytes()) if source.suffix.lower() in (".jpg", ".jpeg") else 0
    if turn:  # turned for good: what said how to turn it goes with the rest (bare)
        upright = work / "upright.jpg"
        if subprocess.run(["sips", "-r", str(turn), str(source), "--out", str(upright)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60).returncode == 0:
            source = upright
    told = subprocess.run(["sips", "-g", "pixelWidth", "-g", "hasAlpha", str(source)], capture_output=True, text=True, timeout=60).stdout
    size = re.search(r"pixelWidth: (\d+)", told)
    wide, clear, heavy = bool(size) and int(size.group(1)) > width, "hasAlpha: yes" in told, source.stat().st_size
    png = source.suffix.lower() == ".png" and (clear or heavy <= 500000)
    if png and not wide and heavy <= PLAIN_LIMIT / 2:
        return source
    for kind in ("png", "jpeg") if png else ("jpeg",):
        made = work / ("lighter." + kind)
        done = subprocess.run(["sips", "-s", "format", kind] + (["-s", "formatOptions", "82"] if kind == "jpeg" else [])
                              + (["--resampleWidth", str(width)] if wide else []) + [str(source), "--out", str(made)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        if done.returncode == 0 and made.exists() and (kind == "jpeg" or made.stat().st_size <= PLAIN_LIMIT / 2):
            return made
    return source


def first_look(path, work):
    """A film's first look as a picture in ``work`` (ffmpeg, else what macOS shows of it), or None."""
    frame = work / "frame.png"
    if shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-v", "error", "-ss", "1", "-i", str(path), "-frames:v", "1", str(frame)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    if not frame.exists() and shutil.which("qlmanage"):
        subprocess.run(["qlmanage", "-t", "-s", "1600", "-o", str(work), str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        frame = next(iter(work.glob("*.png")), frame)
    return frame if frame.exists() else None


class Drawing:
    """One report being drawn: the record, the words, and what is worth telling the writer."""

    def __init__(self, b, record, folder, lang, kind=KINDS[0]):
        self.b, self.record, self.folder, self.lang, self.w, self.kind = b, record, folder, lang, WORDS[lang], kind
        self.known, self.notes, self.faces, self.read, self.looked = facts(record, lang), [], {}, {}, 0  # read: the numbers of files looked into
        self.long = record.end - record.begin > 86400
        self.headed = False  # a "## " line stands right above: the block then leaves its own usual heading out
        self.at, self.findings, self.chapter = 0, 0, ""  # the line of the block being drawn, the findings before it, the chapter it is in
        self.places, self.names = {}, {}  # the numbered things: {line: (fig, 2, its name)} and {(fig, its name): 2}
        self.sources, self.cited = collections.OrderedDict(), set()  # {key: (number, text)} of the references, and those the text names
        self.card, self.first = {}, None  # what the viewer's card shows of the report; the first picture used

    def look_ahead(self, nodes):
        """Give the figures, tables and formulas their numbers, and read the references, before anything is drawn: the text
        may name one that comes later."""
        counts = collections.Counter()
        for node in nodes:
            if node[0] != "block":
                continue
            _, line, name, given, body = node
            if name == "options":
                try:
                    _, named, chosen = options_in(given, body)
                except Trouble as error:
                    raise Trouble("line %d (options): %s" % (line, error)) from None
                self.card["options"] = [[letter, re.sub(r"[*`$]", "", what), index == chosen] for index, (letter, what) in enumerate(named)]
            if name == "refs":
                for row in pairs(body, "refs", "a short key | author, title, journal, year, DOI"):
                    key = row[0].lstrip("@")
                    if not re.fullmatch(r"[\w.:-]+", key) or key in self.sources:
                        raise Trouble("line %d (refs): %r is no key of its own (letters and figures, each once)" % (line, row[0]))
                    self.sources[key] = (len(self.sources) + 1, " | ".join(row[1:]))
            what, own = NUMBERED.get(name), given.get("name")
            if not what or not (own or what == "eq" or self.kind == "research" and (what == "fig" or given.get("title"))):
                continue
            if own and (not re.fullmatch(r"[\w-]+", own) or (what, own) in self.names):
                raise Trouble("line %d (%s): name=%s %s" % (line, name, own, "is taken" if (what, own) in self.names else "may hold letters, figures and hyphens"))
            counts[what] += 1
            self.places[line] = (what, counts[what], own or str(counts[what]))
            self.names[(what, own or str(counts[what]))] = counts[what]

    def numbered(self):
        """The anchor and the words (図 2) of the block being drawn, or two empty texts where it has no number."""
        if self.at not in self.places:
            return "", ""
        what, number, name = self.places[self.at]
        return "%s-%s" % (what, name), self.w[what].format(n=number)

    def titled(self, given, word, label):
        title = given.get("title") or ("" if self.headed or not word else self.w[word])
        return "　".join(part for part in (label, title) if part) if self.lang == "ja" else ". ".join(part for part in (label, title) if part)

    def rests(self, given):
        """Where numbers that were written down come from: marked as typed, with the posts and files they are from."""
        refs = re.findall(r"\d+", given.get("post") or "")
        for number in refs:
            self.post(number)
        if not refs and not given.get("source"):
            self.notes.append("line %d: say where these numbers come from (post=… or source=\"a file\"), and the Board looks whether they are there" % self.at)
        return '<i class="hand">%s</i>%s%s' % (esc(self.w["by_hand"]), "<span>%s</span>%s" % (esc(self.w["data_of"]), self.sourced(given["source"])) if given.get("source") else "", "".join(self.link(number) for number in refs))

    def refs(self, given):
        """The posts and files that something written rests on, for whoever wants to look."""
        for number in re.findall(r"\d+", given.get("post") or ""):
            self.post(number)
        said = "".join(self.link(number) for number in re.findall(r"\d+", given.get("post") or "")) + self.sourced(given.get("source"))
        return '<p class="refs">%s</p>' % said if said else ""

    def sourced(self, text):
        """Where from: a file by its name, as small as a post's number (its place shows when pointed at); words as they are."""
        out, at, plain = "", 0, lambda piece: re.sub(r"^と、?\s*|\s*と$", "", piece.strip(" 、,"))
        for found in NAMED.finditer(text or ""):
            words = plain(text[at:found.start()])
            out += ("<span>%s</span>" % self.inline(words) if words else "") + '<span class="ref file" tabindex="0" data-tip="%s">%s</span>' % (esc(found.group(0)), esc(Path(found.group(0)).name))
            at = found.end()
        rest = plain((text or "")[at:])
        return out + ("<span>%s</span>" % self.inline(rest) if rest else "")

    # words ──
    def post(self, number, what="post"):
        if getattr(self.record, "earlier_mail", False):
            raise Trouble("%s #%s belongs to an earlier Mail. Start a new report with --new and check the references" % (what, number))
        found = self.record.by_id.get(int(number))
        if found is None:
            raise Trouble("%s #%s is not on this board" % (what, number))
        return found

    def link(self, number):
        post = self.post(number)
        tip = "%s %s：%s" % (clock(post["ts_unix"], self.long), post.get("sender"), re.sub(r"^\[[^\]]*\]\s*", "", str(post.get("subject") or "")))
        return '<button type="button" class="ref" data-post="%d" data-tip="%s">#%d</button>' % (int(number), esc(tip), int(number))

    def inline(self, text):
        """The small Markdown inside a line: `code`, **bold**, #post and {{number}}; all else is shown as written."""
        kept = []

        def keep(piece):
            kept.append(piece)
            return "\x00%d\x00" % (len(kept) - 1)

        def known(found):
            if found.group(1) not in self.known:
                raise Trouble("there is no number {{%s}}. Numbers: %s" % (found.group(1), ", ".join(self.known)))
            return keep(esc(self.known[found.group(1)]))

        def place(found):
            what, name = {"table": "tab"}.get(found.group(1), found.group(1)), found.group(2)
            if (what, name) not in self.names:
                raise Trouble("{{%s:%s}} names nothing here (there are: %s)" % (found.group(1), name, ", ".join("%s:%s" % key for key in self.names) or "none: give the figure a name=…"))
            return keep('<button type="button" class="to" data-to="%s-%s">%s</button>' % (what, esc(name), esc(self.w[what].format(n=self.names[(what, name)]))))

        def formula(found):
            try:
                return keep(boardmath.mathml(found.group(1)))
            except boardmath.Unknown as error:
                raise Trouble("the formula $%s$ cannot be read: %s" % (found.group(1), error)) from None

        def cite(found):
            out = ""
            for key in re.findall(r"@([\w.:-]+)", found.group(0)):
                if key not in self.sources:
                    raise Trouble("[@%s]: refs holds no such key (there are: %s)" % (key, ", ".join(self.sources) or "none"))
                self.cited.add(key)
                out += '<button type="button" class="cite" data-to="ref-%s" data-tip="%s">[%d]</button>' % (esc(key), esc(re.sub(r"[*`$]", "", self.sources[key][1])), self.sources[key][0])
            return keep(out)
        text = re.sub(r"(?<![\d.,])0\.0000+[1-9]\d*(?![\d.])", lambda found: shown_number(float(found.group(0)), max(3, len(found.group(0).lstrip("0.")))), str(text).replace("\x00", ""))
        text = re.sub(r"`([^`\n]+)`", lambda found: keep("<code>%s</code>" % esc(found.group(1))), text)
        text = re.sub(r"(?<![\\$\w])\$(?![\s$])((?:[^$\n\\]|\\.)+?)(?<!\s)\$(?![\w$])", formula, text)
        text = re.sub(r"\{\{\s*(fig|table|tab|eq):([\w-]+)\s*\}\}", place, text)
        text = re.sub(r"\[@[\w.:-]+(?:\s*[;,、]\s*@[\w.:-]+)*\]", cite, text)
        text = re.sub(r"\{\{\s*([a-z.]+)\s*\}\}", known, text)
        text = re.sub(r"(?<![\w#&])#(\d{1,9})\b", lambda found: keep(self.link(found.group(1))) if int(found.group(1)) in self.record.by_id else found.group(0), text)
        text = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", esc(text))
        return re.sub("\x00(\\d+)\x00", lambda found: kept[int(found.group(1))], text)

    def prose(self, text):
        """Paragraphs, lists, '### ' lines, and formulas that stand on a line of their own ($$ … $$)."""
        out, items, para, ordered = [], [], [], [False]

        def end():
            if para:
                out.append("<p>%s</p>" % "<br>".join(self.inline(line) for line in para))
            if items:
                tag = "ol" if ordered[0] else "ul"
                out.append("<%s>%s</%s>" % (tag, "".join("<li>%s</li>" % self.inline(item) for item in items), tag))
            para.clear(), items.clear()
        shown = re.split(r"^\s*\$\$(.+?)\$\$\s*$", text, flags=re.S | re.M)
        for index in range(1, len(shown), 2):
            try:
                shown[index] = boardmath.mathml(shown[index], True)
            except boardmath.Unknown as error:
                raise Trouble("the formula $$%s$$ cannot be read: %s" % (shown[index].strip(), error)) from None
        for index, line in ((index, line) for index, part in enumerate(shown) for line in (part.split("\n") if index % 2 == 0 else [part])):
            if index % 2:
                end()
                out.append('<div class="formula">%s</div>' % line)
            elif not line.strip():
                end()
            elif re.match(r"\s*(?:[-*]|\d{1,2}[.)])\s+", line):
                numbered = bool(re.match(r"\s*\d", line))
                if para or items and ordered[0] != numbered:
                    end()
                ordered[0] = numbered
                items.append(re.sub(r"^\s*(?:[-*]|\d{1,2}[.)])\s+", "", line))
            elif line.startswith("### "):
                end()
                out.append("<h3>%s</h3>" % self.inline(line[4:]))
            else:
                if items:
                    end()
                para.append(line.strip())
        end()
        return "".join(out)

    # pictures ──
    def file(self, text):
        """A file of the project (or of the report's own folder); nothing outside them goes into a page."""
        given = Path(text).expanduser()
        for base in (self.record.dir, self.folder):
            path = (given if given.is_absolute() else base / given).resolve()
            if path.is_file():
                if not any(root.resolve() == path.parent or root.resolve() in path.parents for root in (self.record.dir, self.folder)):
                    raise Trouble("%s lies outside the project folder: copy it into %s first" % (text, self.folder))
                return path
        raise Trouble("there is no file %s in %s" % (text, self.record.dir))

    def picture(self, text, width):
        """A picture (or a film's first look) as a data: address no wider than ``width``, and whether it is a film."""
        path = self.file(text)
        film = path.suffix.lower() in FILMS
        if not film and path.suffix.lower() not in PICTURES:
            raise Trouble("%s is neither a picture nor a film (%s)" % (text, " ".join(PICTURES + FILMS)))
        with tempfile.TemporaryDirectory() as work:
            source = first_look(path, Path(work)) if film else path
            if source is None:
                raise Trouble("no first look of the film %s could be made: give a picture of it instead" % text)
            self.first = self.first or path
            source = lighter(source, width, Path(work))
            data = bare(source.read_bytes())
            if len(data) > PLAIN_LIMIT:
                raise Trouble("%s is %.1f MB: make a smaller copy of it" % (text, len(data) / 1e6))
            kind = {".png": "png", ".webp": "webp", ".gif": "gif"}.get(source.suffix.lower(), "jpeg")
        return "data:image/%s;base64,%s" % (kind, base64.b64encode(data).decode("ascii")), film

    def figure(self, text, caption, width, cls=""):
        address, film = self.picture(text, width)
        badge = '<span class="film">▶ %s</span>' % esc(self.w["film"]) if film else ""
        said = "<figcaption>%s</figcaption>" % self.inline(caption) if caption else ""
        return ('<figure class="%s"><button type="button" class="shot" aria-label="%s"><img src="%s" alt="%s" loading="lazy">%s</button>%s</figure>'
                % (cls, esc(self.w["enlarge"]), address, esc(re.sub(r"[*`]", "", caption)), badge, said))

    def section(self, name, inner, title=None, cls="", anchor=""):
        head = title if title is not None else "" if self.headed else self.w.get(name, "")
        if head == self.chapter:  # said by the chapter already, with a few words in between
            head = ""
        return '<section class="block %s %s"%s>%s%s</section>' % (name, cls, ' id="%s"' % anchor if anchor else "", "<h2>%s</h2>" % self.inline(head) if head else "", inner)


# ── the blocks ────────────────────────────────────────────────────────────────────────────────────────────────────

def summary(d, given, body):
    rows = rows_in(body)
    if not 1 <= len(rows) <= 5:
        raise Trouble("summary holds one to five lines, not %d" % len(rows))
    return d.section("summary", "<ol>%s</ol>" % "".join("<li><div>%s</div></li>" % d.inline(" | ".join(row)) for row in rows), given.get("title"))


def figure_of(shown):
    """A number as it is set large: the figures at full size, the words between them small (2 時間 5 分, 3.1 億)."""
    return re.sub(r"(<[^>]+>|&#?\w+;)|([^\d.,+−~/<>&–-]+)", lambda found: found.group(1) or ("<small>%s</small>" % found.group(2) if found.group(2).strip() else found.group(2)), shown)


def ring(done, total):
    part = done / total if total else 0
    return ('<svg class="ring" viewBox="0 0 44 44" aria-hidden="true"><circle cx="22" cy="22" r="18"/><circle class="on" cx="22" cy="22" r="18" '
            'stroke-dasharray="%.2f 113.1" transform="rotate(-90 22 22)"/></svg>' % (part * 113.1))


def numbers(d, given, body):
    r, w, known = d.record, d.w, d.known
    failed = int(known["runs.failed"])
    tiles = {
        "span": (w["period"] if r.period else w["span"], known["span"], "%s – %s" % (known["begin"], known["end"]), ""),
        "tasks": (w["tasks_in"] if r.period else w["tasks"], w["done"].format(done=r.done, total=len(r.live)), "", ring(r.done, len(r.live))),
        "posts": (w["posts"], known["posts"], "", ""),
        "runs": (w["runs"], w["runs_v"].format(n=len(r.runs)), w["hours"].format(h=known["runs.time"]) if r.runs else "", ""),
        "failed": (w["failed"], w["runs_v"].format(n=failed), "", ""),
        "people": (w["people_n"], known["people"], "", ""),
        "tokens": (w["tokens"], known["tokens"], "", ""),
        "decisions": (w["decisions_n"], known["decisions"], "", ""),
        "revisions": (w["revisions"], known["revisions"], "", ""),
    }
    asked = [{"tasks.done": "tasks", "tasks.total": "tasks", "runs.time": "runs", "runs.failed": "failed"}.get(name, name)
             for name in re.split(r"[\s,、]+", given.get("show") or "span tasks posts runs tokens")]
    wrong = [name for name in asked if name and name not in tiles]
    if wrong:
        raise Trouble("numbers show=… takes %s, not %s" % (" ".join(tiles), " ".join(wrong)))
    cells = [tiles[name] + (False,) for name in asked if name and not (name == "tokens" and not r.tokens)]
    for row in rows_in(body):  # - what | value | more
        if len(row) < 2:
            raise Trouble("a number is '- what | value | more', not %r" % " | ".join(row))
        cells.append((row[0], row[1], row[2] if len(row) > 2 else "", "", True))
    drawn = "".join('<div class="cell"><span class="what">%s%s</span><span class="value">%s%s</span><span class="more">%s</span></div>' % (
        d.inline(what), '<i class="hand">%s</i>' % esc(w["by_hand"]) if hand else "", extra, "<span>%s</span>" % figure_of(d.inline(value)), d.inline(more))
        for what, value, more, extra, hand in cells)
    wide = {6: 3, 7: 4, 8: 4, 9: 3, 10: 5}.get(len(cells), min(5, len(cells)) or 1)  # full rows: no figure alone on the last one
    return d.section("numbers", '<div class="cells" style="--n:%d">%s</div>%s' % (wide, drawn, d.refs(given)), given.get("title", ""))


def card(d, given, body, good):
    if not given.get("title"):
        raise Trouble("%s needs title=\"…\"" % ("good" if good else "bad"))
    refs = [found for found in re.findall(r"\d+", given.get("post", ""))]
    for number in refs:
        d.post(number)
    picture = d.figure(given["image"], given.get("caption", ""), 900) if given.get("image") else ""
    then = '<p class="then"><b>%s</b>%s</p>' % (esc(d.w["then"]), d.inline(given["next"])) if given.get("next") else ""
    if not refs and not given.get("source") and not re.search(r"(?<!\w)#\d+", body):
        d.notes.append("%s \"%s\" names nothing it rests on (post=… or source=…)" % ("good" if good else "bad", given["title"]))
    return '<article class="card %s"><h3>%s</h3>%s%s%s%s</article>' % (
        "good" if good else "bad", d.inline(given["title"]), picture, d.prose(body), then,
        d.refs(given))


def stamp_of(d, text):
    """The time a moment names: 20:14, 12-22 20:14, or an ISO time."""
    r = d.record
    found = re.fullmatch(r"(?:(?:(\d{4})-)?(\d{1,2})-(\d{1,2})[ T])?(\d{1,2}):(\d{2})(?::\d{2})?", text.strip())
    if not found:
        raise Trouble("cannot read the time %r (write 20:14 or 12-22 20:14)" % text)
    year, month, day, hour, minute = found.groups()
    first = datetime.datetime.fromtimestamp(r.begin)
    if month:
        at = datetime.datetime(int(year or first.year), int(month), int(day), int(hour), int(minute)).timestamp()
        if not year and at < r.begin - 86400 * 180:
            at = datetime.datetime(first.year + 1, int(month), int(day), int(hour), int(minute)).timestamp()
    elif r.end - r.begin > 86400:
        raise Trouble("%s of which day? The board runs over several: write %s %s" % (text, clock(r.end, True)[:5], text.strip()))
    else:
        at = first.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0).timestamp()
        if at < r.begin - 60:
            at += 86400
    if not r.begin - 120 <= at <= r.end + 120:
        raise Trouble("%s lies outside the board's time (%s to %s)" % (text, clock(r.begin, True), clock(r.end, True)))
    return min(max(at, r.begin), r.end)


def packed(bars):
    """Bars that overlap go to rows of their own: [(row, bar)] and the number of rows."""
    ends, placed = [], []
    for bar in sorted(bars, key=lambda bar: (bar["start"], bar["stop"])):
        row = next((index for index, end in enumerate(ends) if end <= bar["start"]), None)
        if row is None:
            row = len(ends) if len(ends) < LANES else min(range(len(ends)), key=ends.__getitem__)
            if row == len(ends):
                ends.append(0)
        ends[row] = max(ends[row], bar["stop"])
        placed.append((row, bar))
    return placed, max(1, len(ends))


def ticks(begin, end):
    """Round times to mark, about eight of them."""
    steps = [300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800, 1209600, 2592000]
    step = next((step for step in steps if (end - begin) / step <= 8), steps[-1])
    zone = datetime.datetime.fromtimestamp(begin).astimezone().utcoffset().total_seconds()
    first = (int((begin + zone) // step) + 1) * step - zone
    return [first + step * index for index in range(int((end - first) // step) + 1)], step


def lanes_of(d, by):
    """The chart's lanes, each as its head, its stretches of work and its runs: one for a theme of the plan (what a reader
    from outside asks after), or one for a member."""
    r = d.record
    if by == "member":
        return [("%s<span>%s</span>" % (face(d, person["name"]), esc(person["name"])), spans, runs) for person, spans, runs in (
            (person, [span for span in r.spans if span["owner"] == person["name"]], [run for run in r.runs if run["agent"] == person["name"]]) for person in r.people)
            if spans or runs]
    if by != "theme":
        raise Trouble("timeline by=… is theme or member, not %s" % by)
    if not any(task["theme"] for task in r.tasks.values()):
        return lanes_of(d, "member")
    held = collections.OrderedDict((theme, ([], [])) for theme in list(r.themes) + [None])
    for span in r.spans:
        held[r.tasks[span["task"]]["theme"] if r.tasks[span["task"]]["theme"] in held else None][0].append(span)
    for run in r.runs:
        theme = r.tasks.get(run["for"], {}).get("theme")
        held[theme if theme in held else None][1].append(run)
    worked = lambda theme: sum(item["stop"] - item["start"] for group in held[theme] for item in group)
    long = set(sorted((theme for theme in held if theme is not None), key=worked, reverse=True)[:THEMES])
    lanes = []
    for theme, (spans, runs) in list(held.items()):
        if theme is not None and theme not in long:
            held[None][0].extend(spans), held[None][1].extend(runs)
    for theme, (spans, runs) in held.items():
        if (theme in long or theme is None) and (spans or runs):
            team = [name for name, _ in collections.Counter(item.get("owner") or item.get("agent") for item in spans + runs).most_common() if name][:4]
            lanes.append(('<div class="theme"><strong>%s</strong><span class="faces">%s</span></div>' % (
                esc(r.themes.get(theme) or d.w["others"]), "".join('<span data-tip="%s">%s</span>' % (esc(name), face(d, name)) for name in team)), spans, runs))
    return lanes


def joined(d, bars):
    """Stretches that touch or overlap as one bar that names them: a long board's hundreds would be a grey field."""
    slack, made = (d.record.end - d.record.begin) / 400, []
    for bar in sorted(bars, key=lambda bar: bar["start"]):
        if made and bar["start"] <= made[-1]["stop"] + slack:
            made[-1]["stop"] = max(made[-1]["stop"], bar["stop"])
            made[-1]["all"].setdefault(bar["task"], bar["title"])
        else:
            made.append(dict(bar, all=collections.OrderedDict([(bar["task"], bar["title"])])))
    for bar in made:
        names = list(bar["all"].values())
        if len(names) > 1:
            bar["label"] = d.w["many"].format(n=len(names))
            bar["title"] = "%s：%s%s" % (bar["label"], " ／ ".join(name[:40] for name in names[:5]), " …" if len(names) > 5 else "")
    return made


def timeline(d, given, body):
    r = d.record
    whole = max(1.0, r.end - r.begin)

    def left(at):
        return 100.0 * (min(max(at, r.begin), r.end) - r.begin) / whole
    marks, step = ticks(r.begin, r.end)
    axis = "".join('<span style="left:%.2f%%">%s</span>' % (left(at), datetime.datetime.fromtimestamp(at).strftime("%m-%d" if step >= 86400 else "%H:%M"))
                   for at in marks if left(at) < 97)
    grid = "".join('<i style="left:%.2f%%"></i>' % left(at) for at in marks)
    bins = 60
    held = collections.Counter(min(bins - 1, int(bins * (post["ts_unix"] - r.begin) / whole)) for post in r.posts if r.begin <= post["ts_unix"] <= r.end)
    most = max(held.values(), default=1)
    strip = "".join('<i style="left:%.2f%%;height:%.0f%%" data-tip="%s"></i>' % (
        100.0 * index / bins, 100.0 * n / most, esc("%s–%s　%s %s" % (clock(r.begin + whole * index / bins, d.long), clock(r.begin + whole * (index + 1) / bins, d.long), d.w["posts"], n)))
        for index, n in sorted(held.items()))
    moments = []
    for row in rows_in(body):
        if len(row) < 2:
            raise Trouble("a moment is '- 20:14 | what happened', not %r" % " | ".join(row))
        moments.append((stamp_of(d, row[0]), row[1], " | ".join(row[2:])))
    moments.sort(key=lambda moment: moment[0])
    pins, last, level = "", -99.0, 0
    for index, (at, what, _) in enumerate(moments, 1):
        level = (level + 1) % 3 if left(at) - last < 2.4 else 0
        last = left(at)
        pins += '<b class="pin l%d" style="left:%.2f%%" data-tip="%s">%d</b>' % (level, left(at), esc("%s　%s" % (clock(at, d.long), re.sub(r"[*`]", "", what))), index)
    lanes = ""
    for head, spans, runs in lanes_of(d, given.get("by") or "theme"):
        bars = [dict(span, kind="task", title=r.tasks[span["task"]]["title"], label=r.tasks[span["task"]]["title"]) for span in spans]
        if len(r.spans) > SEPARATE:
            bars = joined(d, bars)
        runs = [dict(run, kind="run", title=run["what"], label=run["name"]) for run in runs]
        drawn, high = "", 0
        for group, tall in ((bars, 22), (runs, 10)):
            placed, rows = packed(group) if group else ([], 0)
            for row, bar in placed:
                wide = max(0.35, left(bar["stop"]) - left(bar["start"]))
                failed = bar["kind"] == "run" and bar["exit"] not in (None, 0)
                tip = "%s　%s–%s（%s）%s" % (bar["title"], clock(bar["start"], d.long), clock(bar["stop"], d.long), length(bar["stop"] - bar["start"], d.lang),
                                         "　exit %s" % bar["exit"] if failed else "")
                drawn += '<span class="bar %s%s" style="left:%.2f%%;width:%.2f%%;top:%dpx" data-tip="%s">%s</span>' % (
                    bar["kind"], " failed" if failed else "", left(bar["start"]), wide, high + row * (tall + 3), esc(tip),
                    "<em>%s</em>" % esc(bar["label"]) if bar["kind"] == "task" and wide > 3 else "")
            high += rows * (tall + 3)
        lanes += '<div class="lane"><div class="who">%s</div><div class="track" style="height:%dpx">%s%s</div></div>' % (head, max(high, 22), grid, drawn)
    told = "".join('<li><b class="pin">%d</b><time>%s</time><div><strong>%s</strong>%s</div></li>' % (
        index, clock(at, d.long), d.inline(what), "<p>%s</p>" % d.inline(more) if more else "") for index, (at, what, more) in enumerate(moments, 1))
    chart = ('<div class="chart"><div class="lane head"><div class="who"></div><div class="track pins">%s</div></div>'
             '<div class="lane head"><div class="who small">%s</div><div class="track strip">%s</div></div>%s'
             '<div class="lane head"><div class="who"></div><div class="track axis">%s</div></div>'
             '<p class="key"><i class="task"></i>%s<i class="run"></i>%s%s</p></div>' % (
                 pins, esc(d.w["posts_strip"]), strip, lanes, axis, esc(d.w["work_bar"]), esc(d.w["run_bar"]),
                 '<i class="run failed"></i>%s' % esc(d.w["stopped_bar"]) if any(run["exit"] not in (None, 0) for run in r.runs) else ""))
    if told:
        chart = "<ol class=\"moments\">%s</ol>%s" % (told, chart if given.get("by") else '<details class="whole"><summary>%s</summary>%s</details>' % (esc(d.w["whole"]), chart))
    return d.section("timeline", chart, given.get("title") or (d.w["by_member"] if given.get("by") == "member" and not d.headed else None))


def face(d, name):
    """The member's portrait as the dashboard has it, else initials."""
    if name not in d.faces:
        found = d.b.portrait(name)
        d.faces[name] = "data:image/png;base64,%s" % base64.b64encode(bare(found)).decode("ascii") if found and len(found) < 300000 else None
    initials = "".join(re.findall(r"[A-Z]", name))[:2] or name[:2]
    return '<span class="face" aria-hidden="true">%s</span>' % ('<img src="%s" alt="">' % d.faces[name] if d.faces[name] else esc(initials))


def images(d, given, body):
    rows = rows_in(body)
    if not rows:
        raise Trouble("images holds lines of '- file | what it shows'")
    wide = given.get("layout") == "wide" or len(rows) == 1
    drawn = "".join(d.figure(row[0], " | ".join(row[1:]), 1600 if wide else 1100) for row in rows)
    return d.section("images", '<div class="shots n%d">%s</div>' % (1 if wide else min(3, len(rows)) if len(rows) != 4 else 2, drawn), given.get("title"))


def compare(d, given, body):
    if not given.get("before") or not given.get("after"):
        raise Trouble("compare needs before=… and after=… (two pictures of the same size)")
    first, second = d.picture(given["before"], 1400)[0], d.picture(given["after"], 1400)[0]
    names = [d.inline(given.get(key) or d.w[word]) for key, word in (("before-label", "before"), ("after-label", "after"))]
    return d.section("compare", '<div class="wipe"><img src="%s" alt=""><img class="over" src="%s" alt=""><span class="tag a">%s</span><span class="tag b">%s</span>'
                     '<input type="range" min="0" max="100" value="50" aria-label="%s"><i class="edge"></i></div>%s' % (
                         second, first, names[0], names[1], esc(re.sub("<[^>]+>", "", " / ".join(names))), d.prose(body)), given.get("title", ""))


def table(d, given, body):
    lines = [line.strip().strip("|｜") for line in body.split("\n") if line.strip()]
    if len(lines) < 2 or not re.fullmatch(r"[\s|:-]+", lines[1]):
        raise Trouble("table holds a Markdown table: a line of heads, a line of ---, then the rows")
    head, rows = cells_of(lines[0]), [cells_of(line) for line in lines[2:]]
    wrong = next((row for row in rows if len(row) != len(head)), None)
    if wrong:
        raise Trouble("a row of the table has %d cells, its head %d: %s" % (len(wrong), len(head), " | ".join(wrong)[:80]))
    figure = re.compile(r"[−+±~約<>≤≥-]*\s*[\d,.]+(?:\s*/\s*[\d,.]+|\s*[^\s\d]{1,8})?|[—–-]|")  # a number with its unit: such a column stands to the right
    right = [bool(rows) and any(re.search(r"\d", row[index]) for row in rows) and all(figure.fullmatch(row[index].strip("*")) for row in rows) for index in range(len(head))]
    cells = lambda tag, row: "".join("<%s%s>%s</%s>" % (tag, ' class="n"' if right[index] else "", d.inline(cell), tag) for index, cell in enumerate(row))
    anchor, label = d.numbered()
    rests = '<p class="from">%s</p>' % d.rests(given) if any(right) or given.get("post") or given.get("source") else ""  # one of words alone needs none
    return d.section("table", '<div class="wide"><table><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>%s' % (
        cells("th", head), "".join("<tr>%s</tr>" % cells("td", row) for row in rows), rests), d.titled(given, None, label), anchor=anchor)


def bars(d, given, body):
    rows = []
    for row in rows_in(body):  # - what | number | more
        found = re.search(r"-?[\d,]*\.?\d+(?:[eE][-+]?\d+)?", row[1].replace("−", "-")) if len(row) > 1 else None
        if not found:
            raise Trouble("a bar is '- what | number | more', not %r" % " | ".join(row))
        rows.append((row[0], float(found.group(0).replace(",", "")), row[1], " | ".join(row[2:])))
    if not rows or any(value < 0 for _, value, _, _ in rows):
        raise Trouble("bars holds lines of '- what | number | more', none below zero")
    most = max(value for _, value, _, _ in rows) or 1
    unit = given.get("unit", "")
    drawn = "".join('<div class="row" data-tip="%s"><span class="what">%s</span><span class="line"><i style="width:%.2f%%"></i></span><span class="value">%s%s</span></div>' % (
        esc(more or "%s %s%s" % (what, shown, unit)), d.inline(what), 100 * value / most, d.inline(shown), esc(" " + unit if unit else "")) for what, value, shown, more in rows)
    return d.section("bars", '<div class="rows">%s</div><p class="from">%s</p>' % (drawn, d.rests(given)), given.get("title", ""))


def decisions(d, given, body):
    told = {row[0]: " | ".join(row[1:]) for row in rows_in(body)}
    items = {str(item.get("id")): item for item in d.record.all_decisions}
    asked = re.split(r"[\s,、]+", given["show"].strip()) if given.get("show") else [str(item.get("id")) for item in d.record.decisions]
    wrong = [name for name in list(told) + asked if name not in items]
    if wrong:
        raise Trouble("no decision %s on this board (there are: %s)" % (", ".join(wrong), ", ".join(items) or "none"))
    if not asked:
        d.notes.append("decisions: none is on record here, so nothing is shown")
        return ""
    drawn = "".join('<li><time>%s</time><blockquote>%s</blockquote>%s</li>' % (
        esc(clock(d.b.epoch(items[name].get("at")) or d.record.begin, d.long)), "<br>".join(esc(line) for line in str(items[name].get("quote") or "").strip().split("\n")[:12]),
        '<p class="then"><b>%s</b>%s</p>' % (esc(d.w["outcome"]), d.inline(told[name])) if told.get(name) else "") for name in asked)
    return d.section("decisions", "<ol>%s</ol>" % drawn, given.get("title"))


def quote(d, given, body):
    post = d.post(given.get("post") or "0", "quote post=")
    plain = lambda text: re.sub(r"[\s*`>#|-]+", "", str(text))
    if len(plain(body)) < 2 or plain(body) not in plain(post.get("body")):
        raise Trouble("the words quoted are not in post #%s as written there: copy them exactly" % given.get("post"))
    return '<section class="block quote"><blockquote>%s</blockquote><p class="by">%s%s %s</p></section>' % (
        d.prose(body), face(d, post.get("sender") or "?"), esc(post.get("sender")), d.link(post["id"]))


def people(d, given, body):
    said = {row[0]: " | ".join(row[1:]) for row in rows_in(body)}
    names = {person["name"] for person in d.record.people}
    wrong = sorted(set(said) - names)
    if wrong:
        raise Trouble("%s: not on this board's roster" % ", ".join(wrong))
    drawn = "".join('<li>%s<div><strong>%s</strong><span class="role">%s</span>%s<span class="did">%s%s%s</span></div></li>' % (
        face(d, person["name"]), esc(person["name"]), esc(person["role"]), "<p>%s</p>" % d.inline(said[person["name"]]) if said.get(person["name"]) else "",
        esc(d.w["of_tasks"].format(n=person["done"])), " · " + esc(d.w["of_posts"].format(n=person["posts"])),
        " · " + esc(person["model"]) if person["model"] else "") for person in d.record.people)
    return d.section("people", "<ul>%s</ul>" % drawn, given.get("title"))


def talk(d, given, body):
    """Who wrote to whom: a dot for each pair, as large as the number of posts sent to that one (not as a copy)."""
    r = d.record
    names = [person["name"] for person in r.people if any(person["name"] in pair for pair in r.talk)]
    if len(names) < 2:
        d.notes.append("talk: too few posts name whom they are to, so nothing is shown")
        return ""
    most = max(r.talk.values())
    head = "".join("<th>%s<span>%s</span></th>" % (face(d, name), esc(name)) for name in names)
    rows = ""
    for sender in names:
        rows += "<tr><th>%s<span>%s</span></th>%s</tr>" % (face(d, sender), esc(sender), "".join(
            "<td class=\"self\"></td>" if reader == sender else '<td>%s</td>' % (
                '<i style="--s:%.2f" data-tip="%s → %s　%d"></i>' % (max(0.22, (r.talk[(sender, reader)] / most) ** 0.5), esc(sender), esc(reader), r.talk[(sender, reader)])
                if r.talk[(sender, reader)] else "") for reader in names))
    return d.section("talk", '<div class="wide"><table><thead><tr><th class="corner">%s → %s</th>%s</tr></thead><tbody>%s</tbody></table></div>%s' % (
        esc(d.w["wrote"]), esc(d.w["to"]), head, rows, d.prose(body)), given.get("title"))


def left_open(d, given, body):
    """What is left, in the writer's words. The plan's own titles are written for the team: they are there to unfold."""
    rows, undone, listed = rows_in(body), d.record.undone, ""
    if given.get("list") != "no" and undone:
        listed = '<details><summary>%s（%s）</summary><ul class="tasks">%s</ul></details>' % (esc(d.w["still_open"]), esc(d.w["per"].format(n=len(undone))), "".join(
            "<li>%s%s</li>" % (esc(task["title"]), '<span class="role">%s</span>' % esc(task["owner"]) if task["owner"] else "") for task in undone[:300]))
        if not rows:
            d.notes.append("line %d: open says nothing in your words: add '- what is left, or to be decided'" % d.at)
    elif given.get("list") != "no" and not d.record.scope:
        listed = '<p class="none">✓ %s</p>' % esc(d.w["no_open"])
    return d.section("open", ("<ul>%s</ul>" % "".join("<li>%s</li>" % d.inline(" | ".join(row)) for row in rows) if rows else "") + listed, given.get("title"))


def note(d, given, body):
    return '<section class="block note">%s%s</section>' % ("<h3>%s</h3>" % d.inline(given["title"]) if given.get("title") else "", d.prose(body))


# ── blocks for a research report ──────────────────────────────────────────────────────────────────────────────────

MAIN = {"結果", "分かったこと", "result", "results", "finding", "findings"}  # the line of an abstract that counts most
LEVELS = {"sure": 3, "likely": 2, "hint": 1}
SAID = {"確か": "sure", "おそらく": "likely", "手がかり": "hint", "順調": "ok", "遅れぎみ": "late", "止まっている": "stuck"}  # the page's own words for them
POWERS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")


def pairs(body, what, shape="… | …", least=2):
    rows = rows_in(body)
    wrong = next((row for row in rows if len(row) < least or not all(row[:least])), None)
    if wrong or not rows:
        raise Trouble("a line of %s is '- %s'%s" % (what, shape, ", not %r" % " | ".join(wrong) if wrong else ""))
    return rows


def abstract(d, given, body):
    rows = pairs(body, "abstract", "問い | …")
    if len(rows) > 6:
        raise Trouble("abstract holds up to six lines, not %d" % len(rows))
    return d.section("abstract", "<dl>%s</dl>" % "".join('<div%s><dt>%s</dt><dd>%s</dd></div>' % (
        ' class="main"' if row[0].strip().lower() in MAIN else "", d.inline(row[0]), d.inline(" | ".join(row[1:]))) for row in rows), given.get("title"))


def finding(d, given, body):
    if not given.get("title"):
        raise Trouble("finding needs title=\"…\": what can be said, in one sentence")
    level = SAID.get(given.get("level") or "", given.get("level") or "")
    if level not in LEVELS:
        raise Trouble("finding needs level=sure (somebody else, or another way, came to the same), likely (it stands to reason, and is not checked) or hint (a guess from elsewhere)")
    if level == "sure" and not given.get("why") and not given.get("post") and not given.get("source"):
        raise Trouble("level=sure says on what it rests: why=\"…\" (who, or what other way, came to the same) or post=…; else it is likely")
    d.findings += 1
    refs = re.findall(r"\d+", given.get("post", ""))
    for number in refs:
        d.post(number)
    if not given.get("why"):
        d.notes.append("line %d: finding \"%s\" does not say why it is %s (why=\"…\")" % (d.at, given["title"], level))
    dots = "".join('<i%s></i>' % (' class="on"' if index < LEVELS[level] else "") for index in range(3))
    return ('<section class="block finding %s"><p class="no">%s<span class="level">%s%s</span></p><h3>%s</h3>%s%s%s</section>' % (
        level, esc(d.w["finding"].format(n=d.findings)), dots, esc(d.w[level]), d.inline(given["title"]), d.prose(body),
        '<p class="then"><b>%s</b>%s</p>' % (esc(d.w["why"]), d.inline(given["why"])) if given.get("why") else "",
        d.refs(given)))


def captioned(d, inner, body, cls=""):
    """A figure of the text: what it shows, its number, and what to see in it."""
    anchor, label = d.numbered()
    said = d.prose(body)
    head = '<b class="no">%s</b>' % esc(label) if label else ""
    said = said.replace("<p>", "<p>" + head, 1) if said.startswith("<p>") else ("<p>%s</p>" % head if head else "") + said
    return '<section class="block fig %s"%s>%s<div class="caption">%s</div></section>' % (cls, ' id="%s"' % anchor if anchor else "", inner, said)


def drawn_figure(d, given, body):
    asked = given.get("src") or ""
    if not asked:
        raise Trouble("figure needs src=… (a picture of the project)")
    try:
        d.file(asked)
        names = [asked]  # one whose name may hold a space
    except Trouble:
        names = [name for name in re.split(r"[\s、]+", asked.strip()) if name]
    if len(names) > 6:
        raise Trouble("a figure holds up to six pictures, not %d" % len(names))
    if not body.strip():
        d.notes.append("line %d: the figure does not say what to see in it" % d.at)
    shots = ""
    for index, name in enumerate(names):
        address, film = d.picture(name, 1600 if len(names) == 1 else 1000)
        shots += '<div>%s<button type="button" class="shot" aria-label="%s"><img src="%s" alt="%s" loading="lazy">%s</button></div>' % (
            '<b class="panel">(%s)</b>' % "abcdef"[index] if len(names) > 1 else "", esc(d.w["enlarge"]), address,
            esc(re.sub(r"[*`$]", "", body)[:200]), '<span class="film">▶ %s</span>' % esc(d.w["film"]) if film else "")
    return captioned(d, '<div class="panels n%d">%s</div>' % (min(len(names), 3) if len(names) != 4 else 2, shots), body, "wide" if len(names) > 1 else "")


VALUE = re.compile(  # a power of ten (1.2 × 10⁻³, 10^5, 3\times10^{-3}), else a number as it stands (−4,096, 1.2e-3,
    # 2.5e-3V: a unit may follow an exponent at once, and its sign may be the minus of mathematics)
    # but the letters and figures of a commit's hash are no unit: 5e7b247)
    r"([-−－+]?)(?:(?:(\d[\d,]*(?:\.\d+)?|\.\d+)(?:\s|\\[,;: ])*(?:[×x*·⋅]|\\times|\\cdot)(?:\s|\\[,;: ])*)?10(?:\s?\^\s?\{?([-−+]?\d+)\}?|([⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+))"
    r"|(\d[\d,]*(?:\.\d+)?|\.\d+)(?:[eE]([-+−–－]?\d+)(?!\d|\.\d|[a-f]+\d))?)")
LEFT_EXPONENT = re.compile(  # what a power of ten that was not read leaves behind (2.5e-3.5, 2.5 E-3, 2.5D-3, 2.5×10-3, 2.5*10**-3)
    r"[eE][-+−–－‐]?\d|\s+[eE][-+−–－‐]\d|D[-+−]\d|(?:\s|\\[,;: ])*(?:[×x*·⋅]|\\times|\\cdot)(?:\s|\\[,;: ])*10\s*(?:\*\*|\^|[-−–－‐]\s?\d)")
UNCERTAINTY = re.compile(r"(?:\s*(?:±|\+/?-|\\pm)\s*[\d.,]+(?:[eE][-+−]?\d+)?|\(\d+\))?[\s$]*")
UNIT_LETTER = r"[A-Za-zμΩ°%‰Åぁ-んァ-ヺー一-鿿々]"
UNIT_POWER = r"(?:\^[+-]?\d+|\d+)?"
UNIT_PART = UNIT_LETTER + "+" + UNIT_POWER
UNIT_JOIN = r"(?:\s*[/·]\s*|\s+)"
UNIT_GROUP = r"\(\s*" + UNIT_PART + "(?:" + UNIT_JOIN + UNIT_PART + r")*\s*\)" + UNIT_POWER
UNIT_FACTOR = "(?:" + UNIT_PART + "|" + UNIT_GROUP + ")"
UNIT = re.compile(UNIT_FACTOR + "(?:" + UNIT_JOIN + UNIT_FACTOR + ")*")


def worth(found):
    """The number that a match of VALUE stands for; None beyond any that a report compares."""
    sign, times, power, raised, plain, exponent = found.groups()
    try:
        size = int(re.sub("[−–－]", "-", power or (raised or "").translate(POWERS) or exponent or "0"))
    except ValueError:  # an incomplete superscript, or too many digits
        return None
    if abs(size) > 300:
        return None
    value = (-1 if sign in ("-", "−", "－") else 1) * float((times or plain or "1").replace(",", "")) * 10.0 ** size
    return value if math.isfinite(value) else None


def value_in(text):
    """The first number of a cell, or None without one, or when part of its exponent is left unread (a check must not pass
    on the number before it: 2.5e-3.5 V is no 2.5)."""
    text = str(text)
    found = VALUE.search(text)
    if not found:
        return None
    end = found.end()
    if found.group(3) and (text[found.start(3) - 1] == "{") != (text[end - 1] == "}"):
        return None
    if (found.group(3) or found.group(4)) and re.match(r"\.\d", text[end:]):
        return None
    if LEFT_EXPONENT.match(text, end) or found.group(5) == "10" and re.match(r"\s*\^", text[end:]):
        return None
    # A unit next to an out-of-range exponent never turns its mantissa into a value in its own right.
    return worth(found)


def unit_in(text):
    """The unit written right after the first number of a cell ('' without one), as one and the same however it is typed
    (℃ and °C, the two µ, ％ and %)."""
    text = str(text)
    found = VALUE.search(text)
    if not found:
        return ""
    # Keep a signed superscript distinct from a range such as 2.5V-3V, and m s⁻¹ distinct from ms⁻¹.
    tail = unicodedata.normalize("NFKC", text[found.end():].replace("⁻", "^-").replace("⁺", "^+"))
    tail = re.sub(r"\\(?:mathrm|text)\{([^{}]+)\}", r"\1", tail.replace("−", "-"))
    tail = re.sub(r"\\[,;: ]", " ", tail).replace("\\%", "%")
    tail = re.sub(r"\^\{([+-]?\d+)\}", r"^\1", tail)
    tail = re.sub(r"(?<=[A-Za-zμΩ°%‰Å\d])[⋅∙・](?=[A-Za-zμΩÅ])", "·", tail)  # N⋅m, N・m
    # cm-3 and s-1 without a raised figure are powers too; 2.5V-3V, where the same unit follows, is a range.
    tail = re.sub(r"(?<![A-Za-zμΩ°%‰Å])([A-Za-zμΩ°%‰Å]+)-(\d{1,2})(?![\d.]|\s*\1(?![A-Za-z]))", r"\1^-\2", tail)
    tail = tail[UNCERTAINTY.match(tail).end():]
    # A range can give its unit once at the end (10-20 %), or repeat it (2.5V-3V).
    tail = re.sub(r"^[-–〜~]\s*\d+(?:\.\d+)?\s*", "", tail)
    tail = re.sub(r"[。.,\s$`]*$", "", tail).removesuffix("**")
    tail = re.sub(r"(?:\s*(?:程度|以下|以上|以内|未満|ほど|前後))?[。.,\s$`]*$", "", tail)
    if unicodedata.normalize("NFKC", text[:found.start()]).endswith("("):
        tail = tail.removesuffix(")").rstrip()
    tail = re.sub(r"(?<=" + UNIT_LETTER + r")\s+-([0-9]+)(?=\s|$)", r"^-\1", tail)
    tail = re.sub(r"(?<=" + UNIT_LETTER + r")-(?=" + UNIT_LETTER + ")", "·", tail)
    unit = UNIT.match(tail)
    rest = tail[unit.end():] if unit else tail
    if rest and not (unit and re.fullmatch(
            r"\s*(?:[-–〜~]|±|\+/?-|\\pm)\s*(?:\d[\d,]*(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?\s*" + re.escape(unit.group()),
            rest)):
        raise Trouble("%r has an incomplete or unsupported unit: write the values in one unit or use a table" % text)
    if not unit:
        return ""
    parts = re.sub(r"\s*([/·()])\s*", r"\1", unit.group())
    return re.sub(r"\s+", "·", parts).replace("^+", "").replace("^", "")


def one_unit(row, *cells):
    """Numbers are held against one another in one unit, as far as their cells name one: 2.5 mV is never a pass for 2.5 V."""
    parsed = list(map(unit_in, cells))
    shares = any("%" in unit or "‰" in unit for unit in parsed)
    units = list(dict.fromkeys(unit or "(no unit)" for unit in parsed if unit or shares))
    if len(units) > 1:
        raise Trouble("%r compares %s: write them in one unit" % (" | ".join(row), " with ".join(units)))


def shown_number(value, digits=3):
    if value == 0:
        return "0"
    size = abs(value)
    if 1e-3 <= size < 1e5:
        text = "%.*f" % (max(0, digits - 1 - int(math.floor(math.log10(size)))), size)
        return ("−" if value < 0 else "") + (text.rstrip("0").rstrip(".") if "." in text else text)
    power = int(math.floor(math.log10(size)))
    return "%s%s × 10%s" % ("−" if value < 0 else "", ("%.*f" % (digits - 1, size / 10.0 ** power)).rstrip("0").rstrip("."), str(power).translate(str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")))


def check(d, given, body):
    """Numbers held against what they should be. The Board reckons how far they are off, and whether that is allowed."""
    shape = "what | found | compared with | allowed (2 %) | with what (theory, an experiment …), or: what | off by | allowed | with what"
    if given.get("none"):
        return nothing(d, "check", given["none"])
    rows, held = pairs(body, "check", shape, 1), ""
    passed = 0
    for row in rows:
        if len(row) not in (4, 5):
            raise Trouble("%r has %d cells: write %s" % (" | ".join(row), len(row), shape))
        plain = len(row) == 4  # the difference itself is given
        what, limit = row[0], row[2] if plain else row[3]
        allowed = value_in(limit)
        # A tolerance in % is relative. A rate such as %/s is a unit in its own right.
        relative = not plain and allowed is not None and unit_in(limit) in ("%", "(%)")
        if plain:
            off, text = value_in(row[1]), row[1]
        else:
            got, ought = value_in(row[1]), value_in(row[2])
            off = None if got is None or ought is None or relative and ought == 0 else 100 * (got / ought - 1) if relative else got - ought
            text = "" if off is None else "%s%s%s" % ("+" if off > 0 else "", shown_number(off), " %" if relative else "")
        if off is None or allowed is None:
            raise Trouble("%r cannot be reckoned: write %s, with numbers (or use a table)" % (" | ".join(row), shape))
        one_unit(row, *(row[1:3] if plain or relative else row[1:4]))  # what is allowed as well, unless it is a share of the number
        good = abs(off) <= abs(allowed) * (1 + 1e-9)
        passed += good
        part = 100 * min(1.0, abs(off) / abs(allowed)) if allowed else (0 if good else 100)
        held += ('<div class="line %s"><span class="what">%s</span><span class="pair">%s</span><span class="off">%s</span><span class="room"><i style="width:%.1f%%"></i></span>'
                 '<span class="allowed"><small>%s</small>%s</span><span class="verdict">%s</span></div>' % (
                     "ok" if good else "no", d.inline(what),
                     "<small>%s</small>" % d.inline(row[3]) if plain else '%s<small>%s</small>%s<small>%s</small>' % (d.inline(row[1]), esc(d.w["against"]), d.inline(row[2]), d.inline(row[4])),
                     d.inline(text), part, esc(d.w["allowed"]), d.inline(limit), esc(d.w["passed" if good else "missed"])))
    head = '<div class="line head"><span class="what"></span><span class="pair">%s</span><span class="off">%s</span><span class="room"></span><span class="allowed">%s</span><span class="verdict"></span></div>' % (
        esc(d.w["got"] + " / " + d.w["against"]) if any(len(row) > 4 for row in rows) else "", esc(d.w["off"]), esc(d.w["allowed"]))
    anchor, label = d.numbered()
    said = '<p class="tally">%s</p><p class="from">%s</p>' % (esc(d.w["of_check"].format(n=len(rows), ok=passed)), d.rests(given))
    return d.section("check", '<div class="lines">%s%s</div>%s' % (head, held, said), d.titled(given, "check", label), anchor=anchor)


def conditions(d, given, body):
    rows = pairs(body, "conditions", "what | how much")
    anchor, label = d.numbered()
    return d.section("conditions", "<dl>%s</dl>" % "".join("<div><dt>%s</dt><dd>%s</dd></div>" % (d.inline(row[0]), d.inline(" | ".join(row[1:]))) for row in rows),
                     d.titled(given, None, label), anchor=anchor)


def limits(d, given, body):
    if given.get("none"):
        return nothing(d, "limits", given["none"])
    rows = pairs(body, "limits", "a limit | what it does to the result")
    return d.section("limits", '<div class="twos"><div class="line head"><span></span><span>%s</span></div>%s</div>' % (esc(d.w["effect"]), "".join(
        '<div class="line"><span>%s</span><span>%s</span></div>' % (d.inline(row[0]), d.inline(" | ".join(row[1:]))) for row in rows)), given.get("title"))


def folded(d, name, inner, title):
    """What only somebody who goes into it needs: there, and folded away."""
    return '<section class="block %s"><details><summary>%s</summary>%s</details></section>' % (name, d.inline(title), inner)


def reproduce(d, given, body):
    rows = pairs(body, "reproduce", "what | the command or file")
    listed = "<dl>%s</dl>" % "".join("<div><dt>%s</dt><dd><code>%s</code></dd></div>" % (d.inline(row[0]), esc(" | ".join(row[1:]).replace("`", ""))) for row in rows)
    if d.kind != "research" and len(rows) <= 4:  # where the things are
        return d.section("reproduce", listed, given.get("title") or (None if d.headed else d.w["places"]))
    return folded(d, "reproduce", listed, given.get("title") or d.w["reproduce" if d.kind == "research" else "places"])


def refs(d, given, body):
    d.cited_in_list = True
    return folded(d, "references", "<ol>%s</ol>" % "".join('<li id="ref-%s"><b>[%d]</b><span>%s</span></li>' % (esc(key), number, d.inline(text)) for key, (number, text) in d.sources.items()),
                  given.get("title") or d.w["refs"])


def equation(d, given, body):
    lines = body.split("\n")
    first = next((index for index, line in enumerate(lines) if re.match(r"\s*[-*]\s+.*\|", line)), len(lines))
    try:
        drawn = boardmath.mathml("\n".join(lines[:first]), True)
    except boardmath.Unknown as error:
        raise Trouble("the formula cannot be read: %s" % error) from None
    anchor, label = d.numbered()
    rows = pairs("\n".join(lines[first:]), "equation", "a sign | what it stands for") if first < len(lines) else []
    signs = "<dl>%s</dl>" % "".join("<div><dt>%s</dt><dd>%s</dd></div>" % (
        d.inline(row[0] if "$" in row[0] else "$%s$" % row[0]), d.inline(" | ".join(row[1:]))) for row in rows) if rows else ""
    return '<section class="block equation"%s><div class="formula"><div>%s</div>%s</div>%s</section>' % (
        ' id="%s"' % anchor if anchor else "", drawn, '<span class="no">(%s)</span>' % esc(re.sub(r"\D", "", label)) if label else "", signs)


def table_of(d, given, body):
    """The numbers of a plot as ({column: [texts]}, the caption, where they come from): a CSV file of the project, or a
    small table written in the block above its caption."""
    if not given.get("data"):
        lines = body.split("\n")
        rows = [cells_of(line.strip().strip("|")) for line in lines if line.strip().startswith("|")]
        rest = "\n".join(line for line in lines if not line.strip().startswith("|"))
        if len(rows) < 3:
            raise Trouble("plot needs data=a CSV file of the project, or a table (| x | y |) in the block")
        rows = [row for row in rows if not re.fullmatch(r"[\s:|-]+", "|".join(row))]
        if not rows:
            raise Trouble("the table has no columns or rows to plot")
        return {name: [row[index] if index < len(row) else "" for row in rows[1:]] for index, name in enumerate(rows[0])}, rest, None
    path = d.file(given["data"])
    if path.stat().st_size > 64e6:
        raise Trouble("%s is %.0f MB: make a smaller table of it for the plot" % (given["data"], path.stat().st_size / 1e6))
    lines = [line for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines() if line.strip()]
    at = next((index for index, line in enumerate(lines) if not line.lstrip().startswith("#")), len(lines))
    head = lines[at] if at < len(lines) else ""
    sign = next((sign for sign in ("\t", ",", ";") if sign in head), None)
    cells = lambda line: [cell.strip() for cell in (next(csv.reader([line], delimiter=sign)) if sign else line.split())]
    names = cells(head)
    if names and all(number_of(cell) is not None for cell in names):  # no line of names: they may stand in the remark above, else they are 1, 2, 3
        above = cells(lines[at - 1].lstrip("# ")) if at else []
        names = above if len(above) == len(names) else [str(index + 1) for index in range(len(names))]
        at -= 1
    held = [cells(line) for line in lines[at + 1:] if not line.lstrip().startswith("#")]
    return {name: [row[index] if index < len(row) else "" for row in held] for index, name in enumerate(names)}, body, given["data"]


def number_of(text):
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def rows_where(columns, asked):
    """Which rows a plot takes: where="material=Au volts>=100"."""
    size = max((len(cells) for cells in columns.values()), default=0)
    keep = list(range(size))
    for name, how, value in re.findall(r"([^\s=<>!]+)\s*(<=|>=|!=|=|<|>)\s*(\"[^\"]*\"|\S+)", asked or ""):
        if name not in columns:
            raise Trouble("where: there is no column %r (there are: %s)" % (name, ", ".join(list(columns)[:20])))
        right = value.strip('"')
        ought = number_of(right)

        def fits(cell):
            found = number_of(cell)
            if how in ("=", "!="):
                same = found is not None and ought is not None and math.isclose(found, ought, rel_tol=1e-9, abs_tol=1e-15) or cell == right
                return same == (how == "=")
            return found is not None and ought is not None and {"<": found < ought, ">": found > ought, "<=": found <= ought, ">=": found >= ought}[how]
        keep = [index for index in keep if fits(columns[name][index])]
    return keep


def round_ticks(low, high, most=6):
    """Round values from low to high."""
    step = 10.0 ** math.floor(math.log10((high - low) / most or 1))
    step = next(step * times for times in (1, 2, 2.5, 5, 10) if (high - low) / (step * times) <= most)
    first = math.ceil(low / step - 1e-9)
    return [round(step * (first + index), 12) for index in range(int((high - low) / step + 1e-6) + 2) if step * (first + index) <= high + step * 1e-6]


def axis(values, log, zero=False):
    """How an axis runs: its ends, its marks, and a function that gives a value's place on it, from 0 to 1."""
    values = [value for value in values if value is not None and (not log or value > 0)]
    if not values:
        raise Trouble("nothing to draw: no number%s in what the plot takes" % (" above zero (its axis is logarithmic)" if log else ""))
    low, high = min(values), max(values)
    if log:
        low, high = math.log10(low), math.log10(high)
        pad = max((high - low) * .04, .02)
        low, high = low - pad, high + pad
        whole = [power for power in range(math.floor(low), math.ceil(high) + 1) if low <= power <= high]
        marks = [10.0 ** power for power in whole] if len(whole) >= 3 else [
            times * 10.0 ** power for power in range(math.floor(low), math.ceil(high) + 1) for times in (1, 2, 5) if low <= math.log10(times * 10.0 ** power) <= high]
        return [(mark, (math.log10(mark) - low) / (high - low)) for mark in marks[::max(1, len(marks) // 8)]], lambda value: (math.log10(value) - low) / (high - low) if value > 0 else None
    if zero and low > 0 and low < .4 * high:
        low = 0.0
    pad = (high - low) * .05 or abs(high) * .05 or 1.0
    low, high = low if low == 0 else low - pad, high + pad
    return [(mark, (mark - low) / (high - low)) for mark in round_ticks(low, high)], lambda value: (value - low) / (high - low)


def thinned(points, most=700):
    """A long line with fewer points: the highest and lowest of each stretch, so that nothing that stands out is lost."""
    if len(points) <= most:
        return points
    kept, size = [], len(points) / (most / 2)
    for part in range(int(most / 2)):
        some = range(int(part * size), min(len(points), int((part + 1) * size) or 1))
        held = [index for index in some if points[index][1] is not None]
        if held:
            kept += sorted({min(held, key=lambda index: points[index][1]), max(held, key=lambda index: points[index][1])})
    return [points[index] for index in sorted({0, *kept, len(points) - 1})]


def plot(d, given, body):
    columns, said, source = table_of(d, given, body)
    if not any(columns.values()):
        raise Trouble("%s has no columns or rows to plot" % (source or "the table"))
    listed = lambda text: [name.strip() for name in (text.split("|") if "|" in text else text.split()) if name.strip()]
    x = given.get("x") or next(iter(columns))
    names = listed(given.get("y") or "") or [name for name in columns if name != x]
    missing = [name for name in [x, *names, *listed(given.get("err") or "")] if name not in columns and name != "-"]
    if missing:
        raise Trouble("%s has no column %s (there are: %s)" % (source or "the table", ", ".join(missing), ", ".join(list(columns)[:20])))
    if len(names) > 4:
        raise Trouble("a plot holds up to four lines, not %d: name the ones that matter (y=\"…\")" % len(names))
    labels = [label.strip() for label in given["labels"].split("|")] if given.get("labels") else names
    if len(labels) != len(names):
        raise Trouble("labels names %d lines, y %d" % (len(labels), len(names)))
    log, keep = given.get("log") or "", rows_where(columns, given.get("where"))

    def scale(key):
        if key not in given:
            return 1.0
        raw = given[key].strip()
        found = VALUE.fullmatch(raw)
        balanced = not (found and found.group(3) and (raw[found.start(3) - 1] == "{") != (raw[-1] == "}"))
        factor = worth(found) if found and balanced else None
        if factor is None:
            raise Trouble("%s=%r must be a number" % (key, given[key]))
        return factor

    xscale, yscale = scale("xscale"), scale("yscale")
    value = lambda name, index, times: None if number_of(columns[name][index]) is None else number_of(columns[name][index]) * times
    errors, dots = listed(given.get("err") or ""), listed(given.get("points") or "")
    lines = []
    for index, name in enumerate(names):
        points = [(value(x, row, xscale), value(name, row, yscale), value(errors[index], row, yscale) if index < len(errors) and errors[index] != "-" else None) for row in keep]
        lines.append(thinned([point for point in points if point[0] is not None]))
    reference = [part.strip() for part in given["ref"].split("|")] if given.get("ref") else []
    across = axis([point[0] for line in lines for point in line], "x" in log)
    up = axis([point[1] for line in lines for point in line] + ([value_in(reference[0])] if reference else [])
              + [point[1] + way * point[2] for line in lines for point in line if point[1] is not None and point[2] is not None for way in (-1, 1)], "y" in log, True)
    place = lambda px, py: (100 * across[1](px), 100 - 100 * up[1](py)) if across[1](px) is not None and up[1](py) is not None else None
    if reference and (value_in(reference[0]) is None or up[1](value_in(reference[0])) is None):
        raise Trouble("ref=\"%s\" is a number that the axis holds, and its name: ref=\"2.5 | the usual one\"" % given["ref"])
    drawn = "".join('<path class="grid" d="M%.2f 0V100"/>' % (100 * at) for _, at in across[0]) + "".join('<path class="grid" d="M0 %.2fH100"/>' % (100 - 100 * at) for _, at in up[0])
    if reference:
        drawn += '<path class="ref" d="M0 %.2fH100"/>' % (100 - 100 * up[1](value_in(reference[0])))
    held = []
    for index, line in enumerate(lines):
        put = [place(point[0], point[1]) if point[1] is not None else None for point in line]
        only_dots = names[index] in dots or labels[index] in dots
        path, on = "", False
        for at in put:
            path += "%s%.2f %.2f" % ("L" if on else "M", at[0], at[1]) if at else ""
            on = bool(at)
        for point in line:
            if point[1] is not None and point[2] is not None:
                ends = [place(point[0], point[1] + way * point[2]) for way in (-1, 1)]
                if all(ends):
                    drawn += '<path class="err c%d" d="M%.2f %.2fV%.2f"/>' % (index + 1, ends[0][0], ends[0][1], ends[1][1])
        if not only_dots:
            drawn += '<path class="curve c%d" d="%s"/>' % (index + 1, path)
        if only_dots or len(line) <= 40:
            drawn += '<path class="dots c%d%s" d="%s"/>' % (index + 1, "" if only_dots else " small", "".join("M%.2f %.2fh0" % at for at in put if at))
        held.append([[shown_number(point[0], 4), shown_number(point[1], 4), round(at[0], 2), round(at[1], 2)] for point, at in zip(line, put) if at])
    key = "".join('<span><i class="c%d%s"></i>%s</span>' % (index + 1, " dot" if names[index] in dots or labels[index] in dots else "", d.inline(label)) for index, label in enumerate(labels)) if len(names) > 1 else ""
    if reference:
        key += '<span><i class="ref"></i>%s</span>' % d.inline(reference[1] if len(reference) > 1 else reference[0])
    marks = "".join('<span class="x" style="left:%.2f%%">%s</span>' % (100 * at, esc(shown_number(mark))) for mark, at in across[0])
    marks += "".join('<span class="y" style="top:%.2f%%">%s</span>' % (100 - 100 * at, esc(shown_number(mark))) for mark, at in up[0])
    inner = ('<div class="plot" data-lines="%s" data-names="%s"><p class="yname">%s</p>%s<div class="field"><svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="%s">%s</svg>%s'
             '<b class="spot" hidden></b></div><p class="xname">%s</p></div>' % (
                 esc(json.dumps(held, separators=(",", ":"), ensure_ascii=False)), esc(json.dumps([re.sub(r"[*`$]", "", label) for label in labels], ensure_ascii=False)),
                 d.inline(given.get("ylabel") or (names[0] if len(names) == 1 else "")), '<p class="key">%s</p>' % key if key else "",
                 esc(re.sub(r"[*`$]", "", said)[:200]), drawn, marks, d.inline(given.get("xlabel") or x)))
    if not (given.get("ylabel") and given.get("xlabel")):
        d.notes.append("line %d: say what the axes are, with units (xlabel=\"…\" ylabel=\"…\")" % d.at)
    where = '<p class="from">%s</p>' % (d.rests(given) if source is None else "<span>%s</span>%s%s" % (esc(d.w["data_of"]), d.sourced(source), "".join(d.link(number) for number in re.findall(r"\d+", given.get("post") or ""))))
    return captioned(d, inner, said).replace('</div></section>', where + '</div></section>')


# ── blocks for how things stand, for a decision, and for looking back ─────────────────────────────────────────────

def status(d, given, body):
    level = SAID.get(given.get("level") or "", given.get("level") or "")
    if level not in ("ok", "late", "stuck"):
        raise Trouble("status needs level=ok (on track), late (falling behind) or stuck")
    d.card.setdefault("status", level)
    d.card.setdefault("said", " ".join(body.split())[:300])  # on the card where the report has no line of its own under the title
    r = d.record
    counts = [(d.w["doing_list"], len(state_of(r, "doing"))), (d.w["waiting_list"], len(state_of(r, "waiting"))), (d.w["blocked_list"], sum(task["status"] == "blocked" for task in r.undone)), (d.w["todo_list"], len(state_of(r, "todo")))]
    return '<section class="block status %s"><p class="word"><i>%s</i>%s</p><div>%s<p class="counts">%s</p></div></section>' % (  # the plan's own numbers beside the word: it cannot hide them
        level, {"ok": "✓", "late": "◷", "stuck": "!"}[level], esc(d.w["s_" + level]), d.prose(body), "".join("<span>%s <b>%d</b></span>" % (esc(word), n) for word, n in counts if n))


def waited_for(d, task):
    """What a task waits for: what comes before it as long as that is not done, then an answer."""
    before = sum(other in d.record.unfinished for other in task["now"].get("after") or [])
    needs = task["now"].get("needs")
    return d.w["before_it"].format(n=before) if before else "" if not needs else d.w["waits_for"].format(what=d.w["for_owner"] if needs == d.b.OWNER else str(needs))


def tasks(d, given, body):
    """The plan as it stands. A title in the plan is written for the team, so only what the writer put into plain words is
    shown; the rest is counted, and there to unfold."""
    words = {}
    for row in rows_in(body):
        if len(row) < 2:
            raise Trouble("a line of tasks is '- a task's id | what it is, in plain words', not %r" % " | ".join(row))
        words[row[0].strip("`")] = " | ".join(row[1:])
    asked = [name for name in re.split(r"[\s,、]+", given.get("show") or "done doing waiting") if name]
    wrong = [name for name in asked if name not in ("themes", "done", "doing", "waiting", "todo")]
    if wrong:
        raise Trouble("tasks show=… takes themes done doing waiting todo, not %s" % " ".join(wrong))
    r, out, shown = d.record, "", set()
    if "themes" in asked:
        held = collections.OrderedDict((theme, [0, 0]) for theme in r.themes)
        for theme, status_ in r.planned:
            if theme in held:
                held[theme][0] += status_ == "done"
                held[theme][1] += 1
        out += '<div class="group themes"><h3>%s</h3>%s</div>' % (esc(d.w["by_theme"]), "".join(
            '<div class="row"><span class="what">%s</span><span class="line"><i style="width:%.1f%%"></i></span><span class="value">%d / %d</span></div>' % (d.inline(words[theme]) if theme in words else esc(r.themes[theme]), 100 * done / total, done, total)
            for theme, (done, total) in held.items() if total))
    for state in (state for state in asked if state != "themes"):
        held = state_of(r, state)
        told, rest, lines = [task for task in held if task["id"] in words], [task for task in held if task["id"] not in words], ""
        shown |= {task["id"] for task in told}
        for task in told:
            waits, since = waited_for(d, task) if state in ("waiting", "todo") else "", task["began"] if state == "doing" else None
            eta = d.b.epoch(task["now"].get("eta")) if task["now"].get("eta") and state != "done" else None
            more = [clock(task["done"], True)] if state == "done" and task["done"] else [d.w["since_t"].format(t=clock(since, True))] if since else []
            more += [waits] if waits else []
            more += [d.w["eta"].format(t=clock(eta, True))] if eta else []
            lines += '<li><div>%s</div><p class="role">%s%s</p></li>' % (d.inline(words[task["id"]]), '%s<span>%s</span>' % (face(d, task["owner"]), esc(task["owner"])) if task["owner"] else "",
                                                                       "".join("<span>%s</span>" % d.inline(text) for text in more))
        if rest and told:
            lines += '<li class="rest"><details><summary>%s</summary><ul>%s</ul></details></li>' % (esc(d.w["more_of"].format(n=len(rest))), "".join("<li>%s</li>" % esc(task["title"]) for task in rest[:200]))
        elif rest:
            lines += '<li class="rest"><details><summary>%s</summary><ul>%s</ul></details></li>' % (esc(d.w["per"].format(n=len(rest))), "".join("<li>%s</li>" % esc(task["title"]) for task in rest[:200]))
        if not held and state in ("waiting", "todo"):
            continue  # nothing to tell
        extra = "<small>%s</small>" % esc(d.w["before_n"].format(n=r.before)) if state == "done" and r.before is not None else ""
        out += '<div class="group %s"><h3>%s<b>%d</b>%s</h3>%s</div>' % (state, esc(d.w[state + "_list"]), len(held), extra, "<ul>%s</ul>" % lines if lines else '<p class="none">%s</p>' % esc(d.w["none_" + state]))
    unknown = [name for name in words if name not in r.tasks and name not in r.themes and not any(name == task["id"] for task in r.undone)]
    if unknown:
        raise Trouble("%s: no such task in what this report covers" % ", ".join(unknown))
    unseen = [name for name in words if name not in shown and not (name in r.themes and "themes" in asked)]
    if unseen:
        d.notes.append("line %d: %s: in none of the lists asked for (show=\"%s\")" % (d.at, ", ".join(unseen), " ".join(asked)))
    if not words:
        d.notes.append("line %d: tasks shows no task in plain words: add '- id | what it is' for the ones that matter" % d.at)
    return d.section("tasks", out, given.get("title", ""))


def coming(d, given, body):
    rows = pairs(body, "next", "when | what will be known then")
    return d.section("next", "<ol>%s</ol>" % "".join('<li><time>%s</time><div>%s</div></li>' % (d.inline(row[0]), d.inline(" | ".join(row[1:]))) for row in rows), given.get("title") or (None if d.headed else d.w["next"]))


def pace(d, given, body):
    """How many tasks the plan held and how many were done, as time went."""
    r = d.record
    begin_, end_ = r.whole
    if len(r.paced) < 6 or end_ - begin_ < 86400:
        d.notes.append("line %d: pace is left out: too few tasks, or less than a day, to draw it" % d.at)
        return ""
    moves = sorted([(added, 1, 0) for added, _ in r.paced] + [(done, 0, 1) for _, done in r.paced if done])
    steps, planned, ready = [(begin_, 0, 0)], 0, 0
    for at, more, done in moves:
        planned, ready = planned + more, ready + done
        steps.append((max(at, begin_), planned, ready))
    steps.append((end_, planned, ready))
    left = lambda at: 100.0 * (at - begin_) / (end_ - begin_)
    high = lambda count: 100 - 96.0 * count / planned
    line = lambda which: "M0 100" + "".join("H%.2fV%.2f" % (left(step[0]), high(step[which])) for step in steps)
    marks, step = ticks(begin_, end_)
    names = "".join('<span class="x" style="left:%.2f%%">%s</span>' % (left(at), datetime.datetime.fromtimestamp(at).strftime("%m-%d" if step >= 86400 else "%H:%M")) for at in marks if left(at) < 97)
    names += "".join('<span class="y" style="top:%.2f%%">%d</span>' % (high(count), count) for count in round_ticks(0, planned, 4) if count == int(count))
    shade = '<rect class="period" x="%.2f" y="0" width="%.2f" height="100"/>' % (left(r.begin), left(r.end) - left(r.begin)) if r.period else ""
    drawn = "".join('<path class="grid" d="M%.2f 0V100"/>' % left(at) for at in marks) + shade + '<path class="area" d="%sH100V100Z"/><path class="curve c1" d="%s"/><path class="curve c0" d="%s"/>' % (line(2), line(2), line(1))
    return d.section("pace", '<div class="plot"><p class="key"><span><i class="c0"></i>%s</span><span><i class="c1"></i>%s</span></p><div class="field low"><svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">%s</svg>%s</div></div>%s' % (
        esc(d.w["pace_all"]), esc(d.w["pace_done"]), drawn, names, d.prose(body)), given.get("title"))


def nothing(d, name, why):
    """A block that has nothing to show, and says so in a line of its own."""
    return '<section class="block none-here"><b>%s</b>%s</section>' % (esc(d.w[name]), d.inline(why))


def ask(d, given, body):
    asked = given.get("title") or ""
    if given.get("none") is not None or not given.get("until") and len(asked) < 40 and re.search(r"(?:ありません|ない|なし)。?$|^(?:nothing|none)\b", asked, re.I):
        return nothing(d, "ask", given.get("none") or "%s%s" % (asked if asked.endswith(("。", ".")) else asked + ("。" if d.lang == "ja" else "."), " " + body.strip() if body.strip() else ""))
    facts_ = "<div><dt>%s</dt><dd>%s</dd></div>" % (esc(d.w["if_not"]), d.inline(given["if-not"])) if given.get("if-not") else ""
    until = '<span class="until">%s<b>%s</b></span>' % (esc(d.w["until"]), d.inline(given["until"])) if given.get("until") else ""
    if given.get("until"):
        d.card.setdefault("until", given["until"])
    return '<section class="block ask"><p class="no">%s%s</p>%s%s%s</section>' % (
        esc(d.w["ask"]), until, "<h3>%s</h3>" % d.inline(asked) if asked else "", d.prose(body), "<dl>%s</dl>" % facts_ if facts_ else "")


def options_in(given, body):
    """The options as written, [(letter, name)] (the letters go by their order), and which is the best one."""
    rows, named = pairs(body, "options", "a name | for | against | cost and time"), []
    if len(rows) > 6:
        raise Trouble("options holds up to six, not %d" % len(rows))
    for index, row in enumerate(rows):
        found = re.match(r"(?:案\s*)?([A-F])(?:\s*案)?(?:[\s　.．:：)）、]+)(.+)", row[0])
        named.append(("ABCDEF"[index], found.group(2) if found and found.group(1) == "ABCDEF"[index] else row[0]))
    best = re.sub(r"^案\s*|\s*案$", "", (given.get("best") or "").strip())
    chosen = next((index for index, (letter, name) in enumerate(named) if best and best in (letter, name, rows[index][0])), None)
    if best and chosen is None:
        raise Trouble("best=%s is none of the options (%s)" % (best, ", ".join("%s %s" % one for one in named)))
    return rows, named, chosen


def options(d, given, body):
    rows, named, chosen = options_in(given, body)
    if chosen is None:
        d.notes.append("line %d: options names no best one: say which you would take (best=\"A\")" % d.at)
    listed = lambda text, sign, cls: "".join('<li class="%s"><i>%s</i><span>%s</span></li>' % (cls, sign, d.inline(part.strip())) for part in re.split(r"。|(?<=\.)\s+(?=[A-Z])", text) if part.strip(" .") and part.strip() not in ("-", "–", "—"))
    drawn = ""
    for index, row in enumerate(rows):
        cells = row[1:] + [""] * (3 - len(row[1:]))
        drawn += '<li class="%s"><p class="name"><b>%s</b><span>%s</span>%s</p><ul>%s%s</ul>%s</li>' % (
            "best" if index == chosen else "", esc(named[index][0]), d.inline(named[index][1]), '<em>%s</em>' % esc(d.w["best"]) if index == chosen else "",
            listed(cells[0], "＋", "for"), listed(cells[1], "−", "against"), '<p class="cost">%s</p>' % d.inline(" | ".join(cells[2:])) if cells[2] else "")
    return d.section("options", '<ol style="--n:%d">%s</ol>%s' % (min(3, len(rows)) if len(rows) != 4 else 2, drawn, d.refs(given)), given.get("title"))


def reply(d, given, body):
    rows = [" | ".join(row) for row in rows_in(body)]
    if not rows and d.card.get("options"):  # from the options themselves
        best = next((letter for letter, _, is_best in d.card["options"] if is_best), None)
        rows = ([d.w["r_best"].format(letter=best)] if best else []) + [d.w["r_other"].format(letter=letter) for letter, _, is_best in d.card["options"] if not is_best] + [d.w["r_later"]]
    if not rows:
        raise Trouble("reply holds lines of '- an answer the owner can copy' (after options, it may stay empty)")
    return d.section("reply", "<ul>%s</ul>" % "".join('<li><span>%s</span><button type="button" class="copy" data-copy="%s" data-done="%s">%s</button></li>' % (
        d.inline(row), esc(re.sub(r"[*`]", "", row)), esc(d.w["copied"]), esc(d.w["copy"])) for row in rows), given.get("title"))


def causes(d, given, body):
    rows = rows_in(body)
    if not 1 <= len(rows) <= 6:
        raise Trouble("causes holds one to six lines, each the reason for the one above it ('- what happened | why', or '- why')")
    out = ""
    for index, row in enumerate(rows):
        out += '%s<li><strong>%s</strong>%s</li>' % ('<li class="why" aria-hidden="true">%s</li>' % esc(d.w["because"]) if index else "", d.inline(row[0]), "<p>%s</p>" % d.inline(" | ".join(row[1:])) if len(row) > 1 else "")
    refs = re.findall(r"\d+", given.get("post", ""))
    for number in refs:
        d.post(number)
    if not refs and not given.get("source"):
        d.notes.append("line %d: causes names nothing it rests on: the page says that it is a guess (post=… or source=…)" % d.at)
    return d.section("causes", '<ol>%s</ol>%s' % (out, d.refs(given) or '<p class="refs"><i class="hand">%s</i></p>' % esc(d.w["guess"])), given.get("title"))


def changes(d, given, body):
    rows = pairs(body, "changes", "what changes | who, from when | how to tell that it works", 1)
    cell = lambda word, text: '<p><b>%s</b>%s</p>' % (esc(d.w[word]), d.inline(text)) if text else ""
    if any(len(row) < 2 for row in rows):
        d.notes.append("line %d: a change without who and from when is seldom made ('- what | who, from when | how to tell')" % d.at)
    return d.section("changes", "<ol>%s</ol>" % "".join('<li><strong>%s</strong><div>%s%s</div></li>' % (
        d.inline(row[0]), cell("who_when", row[1] if len(row) > 1 else ""), cell("proof", " | ".join(row[2:]))) for row in rows), given.get("title"))


BLOCKS = {
    "cover": (None, ("image",)), "summary": (summary, ("title",)), "numbers": (numbers, ("show", "title", "post", "source")),
    "good": (lambda d, given, body: card(d, given, body, True), ("title", "post", "source", "next", "image", "caption")),
    "bad": (lambda d, given, body: card(d, given, body, False), ("title", "post", "source", "next", "image", "caption")),
    "timeline": (timeline, ("title", "by")), "images": (images, ("title", "layout")),
    "compare": (compare, ("before", "after", "before-label", "after-label", "title")), "table": (table, ("title", "name", "post", "source")),
    "bars": (bars, ("title", "unit", "post", "source")), "decisions": (decisions, ("show", "title")), "quote": (quote, ("post",)),
    "people": (people, ("title",)), "talk": (talk, ("title",)), "open": (left_open, ("title", "list")), "note": (note, ("title",)),
    "abstract": (abstract, ("title",)), "finding": (finding, ("title", "level", "why", "post", "source")), "figure": (drawn_figure, ("name", "src")),
    "plot": (plot, ("name", "data", "where", "x", "y", "labels", "points", "err", "xlabel", "ylabel", "xscale", "yscale", "log", "ref", "post", "source")),
    "equation": (equation, ("name",)), "conditions": (conditions, ("title", "name")), "check": (check, ("title", "name", "post", "source", "none")), "limits": (limits, ("title", "none")),
    "reproduce": (reproduce, ("title",)), "refs": (refs, ("title",)), "words": (None, ()),
    "status": (status, ("level",)), "tasks": (tasks, ("show", "title")), "next": (coming, ("title",)), "pace": (pace, ("title",)),
    "ask": (ask, ("title", "until", "if-not", "none")), "options": (options, ("best", "title", "post", "source")), "reply": (reply, ("title",)),
    "causes": (causes, ("title", "post", "source")), "changes": (changes, ("title",)),
}


# ── how it reads ──────────────────────────────────────────────────────────────────────────────────────────────────

FULL = {"overview": 1500, "research": 3500, "progress": 800, "decision": 1000, "lookback": 1500}  # characters that are read in one go (Japanese)
PER_MINUTE, PER_WORD = 500, 2.3  # characters read in a minute; an English word takes the time of about two of them
NEEDED = {  # without these a report of the kind is no such report: {block: what to do about it}
    "ask": "say what the owner is to decide (::: ask title=\"…\" and :::); when there is nothing, say that (title=\"いま決めてほしいことはありません\")",
    "check": "a research report holds its numbers against theory, an experiment or another way of reckoning (::: check); when nothing was: ::: check none=\"why not\"",
    "limits": "say what was not looked at, and where the result does not hold (::: limits)",
    "status": "say first whether it is on track (::: status level=ok, late or stuck)",
    "options": "there is nothing to choose from (::: options)",
    "changes": "what will be done otherwise, by whom, from when (::: changes)",
}
NEEDS = {"overview": ("ask",), "research": ("ask", "check", "limits"), "progress": ("status", "ask"), "decision": ("ask", "options"), "lookback": ("ask", "changes")}
WANTED = {  # what a reader of each kind looks for besides: (any of these blocks, what to say when none is there)
    "overview": [(("bad",), "nothing that went badly is told: look at the hints in the material again")],
    "research": [(("finding",), "no finding: say each thing that can be said in a block of its own, with how sure it is")],
    "progress": [(("tasks",), "no tasks: what is done, under way and waiting")],
    "decision": [(("reply",), "no reply: ::: reply and ::: alone give the owner answers to copy, made from the options")],
    "lookback": [(("causes",), "no causes: why did it happen?")],
}
SKIPPED = ("reproduce", "refs", "equation", "words", "quote", "plot", "conditions", "cover")  # not read as sentences
PLAIN = ("good", "bad", "finding", "ask", "status", "note", "figure")  # their bodies are sentences, as the text itself
SHOUTED = re.compile(r"(?<![A-Za-z0-9_])(?:PASS(?:ED)?|FAIL(?:ED)?|DONE|NG|TODO|WIP|ETA|SHA|exit)(?![A-Za-z0-9_])")
CODED = re.compile(r"(?<![\w/#@.{:-])(?:[A-Za-z][\w-]*(?:/[\w.-]+)+|[\w-]+\.(?:py|md|csv|json|npz|npy|sh|png|jpg|mp4|log|txt|toml|yaml|c|cpp|jl)|[A-Za-z]+_[A-Za-z0-9_]+|(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40})(?![\w/])")
COUNTED = re.compile(r"(?:指示|課題|項目|段階|ゲート|フェーズ|ラウンド|タスク|ステップ|Gate|Phase|Round|Step|Task|Stage)\s?[A-Z]?\d{1,3}[a-z]?(?![\d.]|\s*[%％]|つ|個|回|本|件|枚|人|目|種|通)", re.I)  # 指示 1, Gate 2: a number the team gave
SHORT = re.compile(r"(?<![A-Za-z0-9_./\d -])(?=[A-Za-z0-9.-]*[A-Z][A-Za-z0-9.-]*[A-Z])[A-Z][A-Za-z0-9]*(?:[.-][A-Za-z0-9]+)*(?![A-Za-z0-9_/])")  # SEI, BT.709
KNOWN = {"GPU", "CPU", "PC", "AI", "API", "CSV", "PDF", "HTML", "URL", "ID", "OK", "USB", "SSD", "RAM", "VRAM", "GB", "MB", "TB", "KB", "GiB", "MiB", "OS", "Web", "SNS", "RGB", "DOI", "Mac", "MacBook", "GitHub", "YouTube",
         "MPa", "GPa", "kV", "keV", "MeV", "eV", "Hz", "kHz", "MHz", "GHz", "JST", "UTC", "CoolProp", "NumPy", "SciPy", "NVIDIA", "RTX", "A100"}


def bare_words(text):
    """A text without what is not read as words: code, formulas, marks, post numbers, pictures' places."""
    text = re.sub(r"\$\$.+?\$\$|(?<![\\$\w])\$(?![\s$])(?:[^$\n\\]|\\.)+?(?<!\s)\$(?![\w$])|`[^`\n]+`|\{\{[^}]*\}\}|\[@[^\]]*\]", "", text, flags=re.S)
    return re.sub(r"(?<![\w#&])#\d+\b|[*]+", "", text)


def spoken(node):
    """What one part of the report says, as [(line, text)]: a heading, prose, or what a block says."""
    if node[0] in ("text", "head"):
        return [(node[1] + index, line) for index, line in enumerate(node[2].split("\n"))]
    if node[2] in SKIPPED:
        return []
    said = [(node[1], node[3][key]) for key in ("title", "next", "why", "caption", "until", "if-not", "none") if node[3].get(key)]
    for index, line in enumerate(node[4].split("\n"), 1):
        cells = cells_of(re.sub(r"^\s*[-*]\s+", "", line)) if node[2] not in PLAIN else [line]
        said += [(node[1] + index, cell) for cell in (cells[1:] if node[2] in ("images", "tasks", "people") else cells)]  # the first one is a file, a task's id, a name
    return said


def size_of(said, lang):
    """How much there is to read, in characters of Japanese (an English word counts for about two)."""
    text = "".join(bare_words(text) + "\n" for _, text in said)
    return len(re.sub(r"\s", "", text)) if lang == "ja" else PER_WORD * len(text.split())


def sentences(text, lang):
    return [part.strip() for part in re.split(r"(?<=[。！？])" if lang == "ja" else r"(?<=[.!?])\s+", bare_words(text)) if part.strip()]


def numbers_told(text):
    """The numbers in a text that somebody took from somewhere, as [(as written, value, how far a rounded one may be off, whether in
    per cent)]: those with a point, a power, a per cent sign, or three figures and more; not times, dates and small counts."""
    told = []
    for found in VALUE.finditer(text):
        sign, times, power, raised, plain, exponent = found.groups()
        start, value = found.start() + len(sign), worth(found)
        # a letter, figure, underscore or mark right before it makes it part of a name; Japanese does not: ずれは0.02 %
        if value is None or LEFT_EXPONENT.match(text, found.end()) or re.match(r"[A-Za-z0-9_.,:#/]", text[start - 1:start]) or text[start - 1:start] == "-" and re.match(r"\w", text[start - 2:start - 1] or " ") \
                or re.match(r"[\w:./-]*[:/]\d", text[found.end():]):
            continue  # part of a name, a time or a date
        figures, scaled = (times or plain or "1").replace(",", ""), bool(power or raised or exponent)
        share = re.match(r"\s*[%％]", text[found.end():])
        if "." not in figures and not share and not scaled and (len(figures) < 3 or re.match(r"(?:19|20)\d\d$", figures)):
            continue
        last = len(figures) - len(figures.rstrip("0")) if "." not in figures and len(figures) > 2 else -len(figures.partition(".")[2])
        size = abs(value) / float(figures) if float(figures) else 1.0
        told.append((text[start:found.end() + (share.end() if share else 0)].strip(), abs(value), 0.5000001 * 10.0 ** last * size if times or plain else 1e-6 * abs(value), bool(share)))
    return told


def numbers_in(text):
    """Every number of a text, in order of size, and those that may be per cent: with the sign, or in a table, whose head
    may say so."""
    plain, shares = set(), set()
    for line in text.split("\n"):
        table = line.lstrip().startswith("|") or line.count(",") > 2 and ", " not in line or "\t" in line
        for found in VALUE.finditer(line):
            value = worth(found)
            if value is not None:
                plain.add(abs(value))
                if table or re.match(r"\s*[%％]", line[found.end():]):
                    shares.add(abs(value))
    return sorted(plain), sorted(shares)


def stands_in(there, value, slack, share=False):
    """Whether a number is among ``there`` (numbers_in), as written or rounded; one in per cent also as a share of one, a
    precise one also with a unit a thousand times larger or smaller."""
    plain, shares = there
    fine = slack and value / slack > 199
    for held, times in ((shares, 1.0), (plain, 100.0)) if share else ((plain, 1.0), (shares, 0.01)) + (((plain, 1e3), (plain, 1e-3)) if fine else ()):
        at = bisect.bisect_left(held, (value - slack) / times * (1 - 1e-9))
        if at < len(held) and held[at] <= (value + slack) / times * (1 + 1e-9):
            return True
    return False


def text_of(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace") if path.stat().st_size < 8e6 and path.suffix.lower() not in PICTURES + FILMS else ""
    except OSError:
        return ""


def unfounded(d, given, texts):
    """The numbers in ``texts`` that are in none of the posts and files they are said to rest on (nothing, where none is
    named), and where in the project's reports most of them stand side by side ("file:line": one alone may be chance)."""
    ground = []
    for number in re.findall(r"\d+", given.get("post") or "") + re.findall(r"(?<![\w&])#(\d{1,9})\b", " ".join(texts)):
        post = d.record.by_id.get(int(number))
        ground += ["%s\n%s" % (post.get("subject"), post.get("body"))] if post else []
    for name in NAMED.findall(given.get("source") or ""):
        try:
            ground.append(text_of(d.file(name)))
        except Trouble:
            continue
    there = numbers_in("\n".join(ground))
    lost = [told for text in texts for told in numbers_told(bare_words(text)) if not stands_in(there, *told[1:])] if there[0] else []
    enough, some, best = max(2, len(lost) / 2.0), [], (0, None)
    for path, _, _, _ in files_of(d.record)[2][:300] + files_of(d.record)[1][:60] if len(lost) > 1 else ():
        if path not in d.read:  # each file once, none that is big, and not without end
            size = path.stat().st_size if path.exists() else 0
            d.read[path] = numbers_in(text_of(path)) if size <= 1e6 and d.looked <= 2e7 else ([], [])
            d.looked += size if size <= 1e6 else 0
        held = sum(stands_in(d.read[path], *told[1:]) for told in lost)
        some += [(held, path)] if held >= enough else []
    for _, path in sorted(some, key=lambda item: -item[0])[:6]:
        lines = text_of(path).split("\n")[:6000]
        for at in range(len(lines)):
            near = numbers_in("\n".join(lines[at:at + 3]))
            held = sum(stands_in(near, *told[1:]) for told in lost) if near[0] else 0
            if held >= enough and held > best[0]:
                line = next((one for one in range(at, min(at + 3, len(lines))) if sum(stands_in(numbers_in(lines[one]), *told[1:]) for told in lost) == held), at)
                best = (held, "%s:%d" % (path.relative_to(d.record.dir.resolve()), line + 1))
    return [told[0] for told in lost], best


def reading(d, title, lead, nodes):
    """What may keep somebody who was not there from reading on, what weighs most first: words only the team knows, too
    much, numbers that are not where they are said to be from, the same thing twice, long sentences, or something missing
    that this kind of report is read for. Said to the writer, never forbidden."""
    said, blocks, words = [], [node[2] for node in nodes if node[0] == "block"], collections.OrderedDict()
    for node in nodes:
        if node[0] == "block" and node[2] == "words":
            for row in pairs(node[4], "words", "a word of the team | in plain words"):
                words[row[0].strip("`")] = " | ".join(row[1:])
    whole = [(1, title), (1, lead)] + [item for node in nodes for item in spoken(node)]
    everything = "\n".join(text for _, text in whole)
    # what is missing, and what stands first
    said += [text for wanted, text in WANTED[d.kind] if not any(name in blocks for name in wanted)]
    drawn = [name for name in blocks if name not in ("words", "cover")]
    if "ask" in drawn and drawn.index("ask") > 2:
        said.append("ask stands late (block %d): what the owner is to decide belongs at the top" % (drawn.index("ask") + 1))
    if re.search(r"(?:について|の報告|レポート|まとめ)$", title.strip()) or re.match(r"(?:Report|Summary)\b", title.strip()):
        said.append("the title names a subject: say what came of it instead")
    if len(re.sub(r"\s", "", bare_words(title))) > (44 if d.lang == "ja" else 90):
        said.append("the title is long: one sentence of about %d characters fits one look at a phone" % (30 if d.lang == "ja" else 60))
    if not lead and d.kind != "progress":
        said.append("there is no '> …' line under the title: the most important result, in one or two sentences")
    # words of the team
    ids = [task for task in {*d.record.tasks, *(task["id"] for task in d.record.undone)} if len(task) >= 4 and re.search(r"[-_\d]", task)]
    ids += [person["name"] for person in d.record.people]
    names = re.compile(r"(?<![\w-])(?:%s)(?![\w-])" % "|".join(re.escape(name) for name in sorted(ids, key=len, reverse=True))) if ids else None
    ours, short, own = collections.OrderedDict(), collections.OrderedDict(), []
    for line, text in whole:
        plain = bare_words(text)
        for found in [*CODED.finditer(plain), *SHOUTED.finditer(plain), *COUNTED.finditer(plain), *(names.finditer(plain) if names else ())]:
            ours.setdefault(found.group(0), line)
        for found in SHORT.finditer(plain):
            word = found.group(0)
            if word not in KNOWN and word not in ours and word not in (d.record.name, d.record.dir.name) and not re.search(r"(?<![A-Za-z])%s(?![A-Za-z])" % re.escape(word), "%s %s" % (d.record.goal, " ".join(d.record.scope))) \
                    and not re.search(r"%s\s*[（(]|[（(]\s*%s\s*[）)、,]" % (re.escape(word), re.escape(word)), everything):
                short.setdefault(word, line)
        own += ["line %d still says %r; your own list says: %s" % (line, word, better) for word, better in words.items()
                if re.search(r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(word), plain)]
    said += own[:4]
    listed = lambda found: ", ".join("%s (line %d)" % item for item in list(found.items())[:8]) + (" …" if len(found) > 8 else "")
    if ours:
        said.append("words that only the team knows: %s. Say what they are, or put them into `…` where the exact name matters" % listed(ours))
    if short:
        said.append("short names that are never explained: %s. Say once what each is, as in SEI（…）, unless the reader uses it every day" % listed(short))
    # how much
    sizes = sorted(((size_of(spoken(node), d.lang), node) for node in nodes), key=lambda item: -item[0])
    size, full = size_of(whole, d.lang), FULL[d.kind]
    if size > 1.2 * full:
        said.append("long for its kind (%.1f min to read; about %.1f are usual): shorten the longest parts first (%s)" % (
            size / PER_MINUTE, full / PER_MINUTE, ", ".join("line %d: %s, %d %%" % (node[1], node[2] if node[0] == "block" else "text", 100 * part / size) for part, node in sizes[:3])))
    # numbers that are not where they are said to be from
    for node in nodes:
        if node[0] == "block" and node[2] in ("good", "bad", "finding", "causes", "check", "table", "bars", "plot", "options", "numbers"):
            texts = [node[3].get("title") or ""] + ([node[4]] if node[2] not in ("check",) else [" ".join(cells_of(line)[1:3]) for line in node[4].split("\n")])
            lost, (held, place) = unfounded(d, node[3], texts)
            if lost:
                said.append("line %d (%s): not in the posts or files it rests on: %s. %s" % (node[1], node[2], ", ".join(lost[:6]), "Look there: %s (%s of them side by side); if they are from it, name it in source=\"…\"" % (
                    place, "all" if held == len(lost) else held) if place else "Look them up again"))
    # one way of speaking, no sentence too long, nothing twice
    parts = [(index, line, sentence) for index, node in enumerate(nodes) if node[0] == "text" or node[0] == "block" and node[2] not in SKIPPED
             for line, text in spoken(node) for sentence in sentences(text, d.lang)]
    if d.lang == "ja":
        ends = [bool(re.search(r"(?:です|ます|ました|ません|でした|でしょう|ください|ましょう)か?。$", re.sub(r"[（(][^（()）]*[)）]|\s+", "", sentence))) for index, node in enumerate(nodes)
                if node[0] == "text" or node[0] == "block" and node[2] in PLAIN and node[2] != "figure"  # lists, tables and captions may be short
                for line in node[2 if node[0] == "text" else 4].split("\n") if not re.match(r"\s*(?:[-*#|]|\d{1,2}[.)])", line) for sentence in sentences(line, "ja") if sentence.endswith("。")]
        if min(sum(ends), len(ends) - sum(ends)) >= 2:
            said.append("%d sentences end in です・ます, %d do not: keep to one (です・ます)" % (sum(ends), len(ends) - sum(ends)))
    most = 70 if d.lang == "ja" else 32
    long = [(line, count_, sentence[:20]) for _, line, sentence in parts for count_ in [len(re.sub(r"\s", "", sentence)) if d.lang == "ja" else len(sentence.split())] if count_ > most]
    if long:
        said.append("%d sentence(s) of more than %d %s are hard to follow: %s" % (len(long), most, "characters" if d.lang == "ja" else "words", ", ".join("line %d (%d, \"%s…\")" % item for item in long[:5])))
    twos = lambda sentence: {sentence[at:at + 2] for at in range(len(sentence) - 1)} if d.lang == "ja" else set(re.findall(r"\w{3,}", sentence.lower()))
    told, twice = [(index, line, sentence, twos(re.sub(r"[\s、。]", "", sentence))) for index, line, sentence in parts if len(sentence) >= (18 if d.lang == "ja" else 45)
                   and not (nodes[index][0] == "block" and nodes[index][2] in ("tasks", "next", "timeline", "reply"))], []  # these name what the text told
    for at, (index, line, sentence, held) in enumerate(told):
        same = next((other for other in told[:at] if len(held & other[3]) >= (0.6 if other[0] != index else 0.85) * min(len(held), len(other[3]))), None)
        if same:
            twice.append("lines %d and %d (\"%s…\")" % (same[1], line, sentence[:18]))
    if twice:
        said.append("said twice: %s. Once is enough" % ", ".join(twice[:4]))
    unused = [key for key in d.sources if key not in d.cited]
    if unused:
        said.append("refs that the text never names: %s ([@%s])" % (", ".join(unused), unused[0]))
    return said


# ── the page ──────────────────────────────────────────────────────────────────────────────────────────────────────

def looks():
    """The page's own style, script and type, beside the viewer's page (viewer/report.css, report.js, fonts/)."""
    folder = Path(__file__).resolve().parent.parent / "viewer"
    type_ = "".join('@font-face{font-family:"%s";font-weight:400 600;font-display:swap;src:url(data:font/woff2;base64,%s) format("woff2");unicode-range:U+0020-007E,U+00A0-00FF,U+2013-2014,U+2018-201D,U+2026}' % (
        family, base64.b64encode((folder / "fonts" / file).read_bytes()).decode("ascii"))
        for family, file in (("Fraunces", "fraunces-latin.woff2"), ("IBM Plex Sans", "plex-sans-latin.woff2")))
    return type_ + (folder / "report.css").read_text(encoding="utf-8"), (folder / "report.js").read_text(encoding="utf-8")


def phrased(d, title):
    """A title whose lines break between its phrases, where the language sets no spaces: "…すると、" and "…した。" stay whole
    as long as they fit."""
    drawn = d.inline(title)
    if d.lang != "ja" or "<" in drawn:
        return drawn
    return "".join('<span class="phrase">%s</span>' % part for part in re.findall(r"[^、。，．？！]+[、。，．？！]*", drawn)) or drawn


def contents(d, chapters):
    """Where to find what, for a report that is not read from top to bottom."""
    if len(chapters) < (3 if d.kind == "research" else 6):
        return ""
    return '<nav class="toc"><details open><summary>%s</summary><ol>%s</ol></details></nav>' % (
        esc(d.w["contents"]), "".join('<li><button type="button" data-to="%s">%s</button></li>' % (anchor, d.inline(text)) for anchor, text in chapters))


def draw(b, record, folder, text, writer, when, kind=None):
    """The whole page as text, its title, what the writer may want to look at again, and what a card of it shows. A
    ``kind`` that was asked for has to have what its reader comes for."""
    lang = language(text)
    d = Drawing(b, record, folder, lang, kind or KINDS[0])
    empty = UNFILLED.search(text)
    if empty:
        raise Trouble("line %d: %s is still to be filled in (or take the block out)" % (text.count("\n", 0, empty.start()) + 1, empty.group(0)))
    title, lead, nodes = parse(text)
    told = collections.Counter(node[2] for node in nodes if node[0] == "block")
    lacking = [name for name in NEEDS.get(kind, ()) if not told[name]]
    if lacking:
        raise Trouble("; ".join("no %s: %s" % (name, NEEDED[name]) for name in lacking))
    kind = d.kind
    d.look_ahead(nodes)
    cover, parts, cards, above, chapters, front = "", [], {"good": [], "bad": []}, False, [], None

    def two_sides():
        sides = [side for side in ("good", "bad") if cards[side]]
        if sides:
            said = len(sides) == 1 and (d.chapter == d.w[sides[0]] or headed)  # the chapter's own heading says what these are
            parts.append('<section class="block sides%s">%s</section>' % (" one" if len(sides) == 1 else "", "".join(
                '<div class="side %s">%s%s</div>' % (side, "" if said else "<h2>%s</h2>" % esc(d.w[side]), "".join(cards[side])) for side in sides)))
            cards["good"], cards["bad"] = [], []
    headed = False  # whether the first of the cards stood right below a "## " line
    for node in nodes:
        sort, line = node[0], node[1]
        d.at = line
        try:
            if sort == "block" and node[2] in cards:
                headed, above = (above, False) if not (cards["good"] or cards["bad"]) else (headed, False)
                cards[node[2]].append(BLOCKS[node[2]][0](d, node[3], node[4]))
                continue
            two_sides()  # the cards written one after another stand side by side, until something else comes
            d.headed, above = above, sort == "head"
            if sort == "head":
                d.chapter = node[2]
                chapters.append(("c%d" % (len(chapters) + 1), node[2]))
                parts.append('<h2 class="chapter" id="%s">%s</h2>' % (chapters[-1][0], d.inline(node[2])))
            elif sort == "text":
                parts.append('<section class="block text">%s</section>' % d.prose(node[2]))
            elif node[2] == "words":
                d.headed, above = False, d.headed  # it is the writer's own, and not drawn
            elif node[2] == "cover":
                if cover:
                    raise Trouble("a second cover: a report has one")
                held, d.first = d.first, None
                cover = d.picture(node[3].get("image") or "", 2000)[0]
                front, d.first = d.first, held or d.first
            else:
                parts.append(BLOCKS[node[2]][0](d, node[3], node[4]))
        except Trouble as error:
            raise Trouble("line %d%s: %s" % (line, " (%s)" % node[2] if sort == "block" else "", error)) from None
        except (ArithmeticError, LookupError, OSError, RecursionError, TypeError, ValueError, subprocess.SubprocessError) as error:  # the writer is told where, whatever it is
            raise Trouble("line %d%s: %s: %s" % (line, " (%s)" % node[2] if sort == "block" else "", type(error).__name__, error)) from None
    two_sides()
    style, script = looks()
    try:
        heading, opening = phrased(d, title), d.inline(lead)
        d.at = 1
        d.notes = reading(d, title, lead, nodes) + d.notes
    except Trouble as error:
        raise Trouble("title or lead: %s" % error) from None
    about = getattr(record, "about", "")  # the plan's names for its themes are written for the team
    minutes = max(1, int(round(size_of([(1, title), (1, lead)] + [item for node in nodes for item in spoken(node)], lang) / PER_MINUTE)))
    plain = lambda said: re.sub(r"[*`$]", "", re.sub(r"\{\{\s*([a-z.]+)\s*\}\}", lambda found: d.known.get(found.group(1), ""), said))
    first, last = clock(record.begin, True)[:5], clock(record.end, True)[:5]
    days = first if first == last else "%s – %s" % (first, last)
    d.card.update(kind=kind, title=plain(title), lead=plain(lead or d.card.pop("said", "")), minutes=minutes, days=days, themes=record.scope, picture=front or d.first, good=told["good"], bad=told["bad"],
                  done=record.done, total=len(record.live) if not record.period else record.done + len(record.undone))
    page = "\n".join([
        "<!doctype html>", '<html lang="%s">' % lang, "<head>", '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">', '<meta name="color-scheme" content="dark light">',
        '<meta name="generator" content="orrery-board report">', "<title>%s</title>" % esc(plain(title)), "<style>%s</style>" % style,
        "</head>", '<body class="k-%s">' % kind, '<header class="top%s">' % (" with" if cover else ""),
        '<img class="cover" src="%s" alt="">' % cover if cover else "",
        '<div class="in"><p class="eyebrow">%s<span>%s</span>%s<span>%s</span></p><h1>%s</h1>%s<p class="made">%s%s<span>%s</span></p></div></header>' % (
            esc(d.w["k_" + kind]), esc(record.name), "".join("<span>%s</span>" % esc(what) for what in ([about] if about else record.scope)), esc(days), heading, '<p class="lead">%s</p>' % opening if lead else "",
            face(d, writer) if writer and writer != b.OWNER else "", esc(d.w["made"].format(when=when, who=writer or "–")), esc(d.w["minutes"].format(n=minutes))),
        contents(d, chapters), "<main>", "\n".join(part for part in parts if part), "</main>",
        '<footer><p>%s</p></footer>' % esc(d.w["source"]), '<div id="tip" role="tooltip" hidden></div>', '<dialog id="large"><img alt=""></dialog>',
        "<script>%s</script>" % script, "</body>", "</html>", ""])
    if len(page) > PAGE_LIMIT:
        d.notes.append("the page is %.0f MB: fewer or smaller pictures open sooner on a phone" % (len(page) / 1e6))
    return page, plain(title), d.notes, d.card


# ── the reports of a board ────────────────────────────────────────────────────────────────────────────────────────

def chosen(b, directory, name, asked):
    reports = b.board_reports(directory)
    if asked in (None, "", True):
        if not reports:
            sys.exit("board %s has no report yet: orrery-board report %s --new" % (name, name))
        return reports[0]["id"]
    if asked not in [item["id"] for item in reports]:
        sys.exit("board %s has no report %s (there are: %s)" % (name, asked, ", ".join(item["id"] for item in reports) or "none"))
    return asked


def may_write(b, board, actor):
    if not b.may_change_plan(board, actor):
        sys.exit("only the coordinator (%s) or the owner writes the board's report: add --from %s (a person: --from owner)" % (
            board.get("coordinator") or "–", board.get("coordinator") or "<coordinator>"))


def confirm_writer(b, directory, board, actor):
    """Under the board lock, after gathering or drawing. Reports also belong to closed boards."""
    fresh = b.read_json(directory / "board.json", {})
    if not fresh or b.board_moved(board, fresh):
        sys.exit("the board moved while this command ran: the report was left alone")
    may_write(b, fresh, actor)


def scope_of(b, folder, digests=None):
    """What a report is and covers, as --new was told: its kind, the time it starts from (None: the whole board), its themes
    and what it is about."""
    kept = b.read_json(folder / SCOPE, {}, digests=digests)
    kept = kept if isinstance(kept, dict) else {}
    themes = kept.get("themes") if isinstance(kept.get("themes"), list) else []
    return b.SimpleNamespace(kind=kept.get("kind") if kept.get("kind") in KINDS else None, since=kept.get("since") if b.is_number(kept.get("since")) else None,
                             themes=[str(theme) for theme in themes], about=str(kept.get("about") or ""), post_mail=kept.get("post_mail"))


def begin(b, args, directory, board):
    actor = b.actor_of(args)
    may_write(b, board, actor)
    kind = args.kind or KINDS[0]  # one that was asked for has to have what its reader comes for (NEEDS)
    try:
        since = since_when(b, args.since) if args.since else None
        record = gather(b, args.name, since=since, themes=args.theme or ())
        record.about = re.sub(r"\s+", " ", args.about or "").strip()[:160]
    except Trouble as error:
        sys.exit(str(error))
    today = datetime.date.today().isoformat()
    with b.locked(directory):
        confirm_writer(b, directory, board, actor)
        b.keep_git_rules(directory)
        taken = {item.name for item in (directory / FOLDER).iterdir()} if (directory / FOLDER).is_dir() else set()
        name = next(name for name in [today] + ["%s-%d" % (today, n) for n in range(2, 1000)] if name not in taken)
        folder = directory / FOLDER / name
        folder.mkdir(parents=True)
        b.write_bytes(folder / MATERIAL, digest(b, record, kind).encode("utf-8"), ".md")
        b.write_bytes(folder / SOURCE, skeleton(record, kind).encode("utf-8"), ".md")
        b.write_json(folder / SCOPE, {"kind": args.kind, "since": since, "themes": themes_named(b.normal_plan(b.load(args.name)[3]), args.theme or ()),
                                      "about": record.about, "by": actor, "at": b.now(), "post_mail": b.mail_generation(board)})
    print("report %s of board %s begun: %s%s" % (name, args.name, kind, "" if args.kind else " (the usual kind; others: %s, with --kind)" % ", ".join(KINDS[1:])))
    print("it covers %s to %s: %d of %d tasks done, %d posts, %d runs%s" % (clock(record.begin, True), clock(record.end, True), record.done, len(record.live), len(record.posts), len(record.runs),
                                                                             " (theme: %s)" % ", ".join(record.scope) if record.scope else ""))
    print("1. read the material:  %s" % (folder / MATERIAL))
    print("2. read the guide:     orrery-board report --guide %s" % kind)
    print("3. write the report:   %s" % (folder / SOURCE))
    print("4. draw it, and look again at what it says: orrery-board report %s --build %s --from %s" % (args.name, name, actor))
    print("5. tell the owner in one line (a sticker, and where you talk with each other)")


NOTES = 6  # things to look at again that are told at a time: what weighs most comes first


def build(b, args, directory, board, name):
    actor = b.actor_of(args)
    may_write(b, board, actor)
    folder = directory / FOLDER / name
    raw = (folder / SOURCE).read_bytes()
    drawn_from = {SOURCE: hashlib.sha256(raw).hexdigest()}
    text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    now = datetime.datetime.now().astimezone()
    scope = scope_of(b, folder, drawn_from)
    try:
        record = gather(b, args.name, since=scope.since, themes=scope.themes)
        record.about = scope.about
        if scope.post_mail != b.mail_generation(board):
            # Earlier drafts may contain both explicit post= citations and bare #numbers.
            record.earlier_mail = True
            record.by_id = {}
        page, title, notes, card = draw(b, record, folder, text, actor, now.strftime("%Y-%m-%d %H:%M"), scope.kind)
    except Trouble as error:
        sys.exit("not drawn: %s\n(%s)" % (error, folder / SOURCE))
    picture, card = card_picture(card.pop("picture")), {key: value for key, value in card.items() if key in ("kind", "title", "lead", "minutes", "days", "themes", "status", "until")}
    with b.locked(directory):
        confirm_writer(b, directory, board, actor)
        if b.report_sources(folder) != drawn_from:
            sys.exit("not drawn: %s changed while the page was being made: nothing was changed. Draw it again" % (folder / SOURCE))
        b.keep_git_rules(directory)
        before = b.read_cache(folder / "made.json", {})
        kept = (before.get("card") if isinstance(before.get("card"), dict) else {}).get("picture")
        old = folder / kept["file"] if isinstance(kept, dict) and b.CARD_PICTURE.match(str(kept.get("file"))) else None
        # A legacy card.png can be the very source named in the draft. Only remove pictures we created
        # under our own name. A matching hash alone says nothing about who put a file there.
        if not (old is not None and old.name.startswith(".orrery-card.") and before.get("owns_picture") is True
                and old.is_file() and not old.is_symlink()
                and hashlib.sha256(old.read_bytes()).hexdigest() == kept.get("sha256")):
            old = None
        name_of_picture = ".orrery-card." + picture[0] if picture else None
        target = folder / name_of_picture if picture else None
        if target and target != old and (target.exists() or target.is_symlink()):
            if target.is_symlink() or not target.is_file() or target.read_bytes() != picture[1]:
                notes.insert(0, "the card shows no picture: %s beside the draft is not one the Board made, so it was left as it is "
                             "(rename it to give the card its picture)" % target.name)
                picture = None
            target = None
        made = dict({"title": title, "at": now.isoformat(timespec="seconds"), "by": actor, "from": drawn_from,
                     "post_mail": b.mail_generation(board),
                     "sha256": hashlib.sha256(page.encode("utf-8")).hexdigest()},  # the viewer shows this page and no other
                    # That name is the Board's own: one that is the same is its picture, whose made.json (which git keeps, and
                    # not the picture) was taken back or lost.
                    owns_picture=picture is not None,
                    card=dict(card, picture={"file": name_of_picture, "sha256": hashlib.sha256(picture[1]).hexdigest()} if picture else None))
        try:  # a page without its record is one the viewer refuses to show: all of them are new, or as they were
            with b.all_or_nothing(directory, [folder / PAGE, folder / "made.json", *dict.fromkeys(path for path in (old, target) if path)]):
                if old:
                    old.unlink()
                if target:
                    b.write_bytes(target, picture[1], "." + picture[0])
                b.write_bytes(folder / PAGE, page.encode("utf-8"), ".html")
                b.write_json(folder / "made.json", made)
        except OSError as error:
            sys.exit("the page could not be kept (%s): the report stays as it was drawn last" % error)
    print("report %s drawn: %s (%.1f MB, about %d min to read)" % (name, folder / PAGE, len(page) / 1e6, card["minutes"]))
    for said in notes[:NOTES]:
        print("  look again: %s" % said)
    if notes:
        print("  %sput them right in %s, and draw it again" % ("(and %d more after these) " % (len(notes) - NOTES) if len(notes) > NOTES else "", folder / SOURCE))
    print("in the viewer: #%s/report/%s" % (args.name, name))


def card_picture(path):
    """The picture of a report's card in the viewer, small: (its kind, its bytes), or None."""
    if path is None:
        return None
    try:
        with tempfile.TemporaryDirectory() as work:
            source = path
            if path.suffix.lower() in FILMS:
                source = first_look(path, Path(work))
            small = Path(work) / "card.jpg"
            if source is not None and shutil.which("sips"):
                turn = turn_of(source.read_bytes()) if source.suffix.lower() in (".jpg", ".jpeg") else 0
                subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "78"] + (["-r", str(turn)] if turn else []) + ["-Z", "760", str(source), "--out", str(small)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
                if small.exists():
                    return "jpg", bare(small.read_bytes())
            if source is not None and source.stat().st_size <= 600000 and source.suffix.lower() in PICTURES:  # without sips: only a picture that is light already
                return source.suffix.lower().lstrip(".").replace("jpeg", "jpg"), bare(source.read_bytes())
    except (OSError, subprocess.SubprocessError, ValueError):
        pass  # a card can do without
    return None


def guide(kind=None):
    """How to write a report: what holds for all of them, and what one ``kind`` uses (all of it without one)."""
    text = (Path(__file__).resolve().parent.parent / "skills" / "orrery-board" / "report.md").read_text(encoding="utf-8").strip()
    parts = re.split(r"^<!-- for: ([a-z ]+) -->\n", text, flags=re.M)
    return "\n\n".join([parts[0].strip()] + [part.strip() for names, part in zip(parts[1::2], parts[2::2]) if kind is None or kind in names.split() or names == "all"])


def drop(b, args, directory, board, name):
    """Take a report off the list. Nothing is lost: its folder goes to reports/.dropped/."""
    actor = b.actor_of(args)
    may_write(b, board, actor)
    with b.locked(directory):
        confirm_writer(b, directory, board, actor)
        b.keep_git_rules(directory)
        aside = directory / FOLDER / ".dropped"
        aside.mkdir(exist_ok=True)
        to = next(place for place in [aside / name] + [aside / ("%s.%d" % (name, n)) for n in range(2, 1000)] if not place.exists())
        os.rename(directory / FOLDER / name, to)
    print("report %s of board %s is off the list; it lies in %s" % (name, args.name, to))


def main(b, argv):
    parser = argparse.ArgumentParser(prog="orrery-board report", description="A report of the board, written when the owner asks: the "
                                     "coordinator writes, the Board draws it with the numbers and charts of its own record.",
                                     epilog="kinds: overview (what was done, what went well and badly), research (question, method, results and how sure they are), "
                                     "progress (how things stand now), decision (something for the owner to decide), lookback (what went wrong, why, and what changes)")
    parser.add_argument("name", nargs="?", help="the board")
    does = parser.add_mutually_exclusive_group()
    does.add_argument("--new", action="store_true", help="begin a report: its material and a file to fill in")
    does.add_argument("--build", nargs="?", const=True, metavar="ID", help="draw the page (the newest report, or the one named)")
    does.add_argument("--drop", metavar="ID", help="take a report off the list (it is kept in reports/.dropped/)")
    does.add_argument("--guide", nargs="?", const="", metavar="KIND", help="how to write one: the blocks, with examples (of one kind, or of all)")
    does.add_argument("--list", action="store_true", help="the board's reports (also what is done without an option)")
    parser.add_argument("--kind", choices=KINDS, help="with --new: what it is for (default: overview)")
    parser.add_argument("--since", help="with --new: only what happened from then on (7d, 36h, or a date such as 2026-12-16)")
    parser.add_argument("--theme", action="append", metavar="THEME", help="with --new: only what belongs to this theme of the plan (its id or title; may be given more than once)")
    parser.add_argument("--about", help="with --new: what it is about, in a few words (shown while it is being written)")
    parser.add_argument("--from", dest="sender", help="who writes: the coordinator or 'owner' (default: $AGENT_NAME)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.guide is not None:
        kind = args.guide or args.kind
        if kind and kind not in KINDS:
            parser.error("--guide: a kind is one of %s" % ", ".join(KINDS))
        print(guide(kind))
        return 0
    if not args.name:
        parser.error("which board?")
    for option in ("kind", "since", "theme", "about"):
        if getattr(args, option) and not args.new:
            parser.error("--%s goes with --new" % option)
    b.check_name(args.name)
    directory, board, _, _ = b.load(args.name)
    if args.new:
        begin(b, args, directory, board)
    elif args.drop:
        drop(b, args, directory, board, chosen(b, directory, args.name, args.drop))
    elif args.build:
        build(b, args, directory, board, chosen(b, directory, args.name, args.build))
    else:
        reports = b.board_reports(directory)
        if args.json:
            print(json.dumps(reports, ensure_ascii=False, indent=2))
        for item in reports if not args.json else ():
            print("%-14s %-9s %s%s" % (item["id"], item["kind"], item["title"] or item["about"], "" if item["drawn"] and not item["changed"] else
                                       "  (changed since it was drawn: --build %s)" % item["id"] if item["drawn"] else "  (not drawn yet)"))
        if not reports and not args.json:
            print("no report yet: orrery-board report %s --new" % args.name)
    return 0
