"""Tests for the board's reports (bin/boardreport.py): the way from the owner's wish to a page in the viewer, and what
must never happen on it (a number the record does not hold, somebody's text run as a program, a file from elsewhere)."""
import base64
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest
from test_cli import CLI, PYTHON, ROOT, board, env, team  # noqa: F401 (env and team are used as they are there)

CHIEF = ("--from", "CoolChief")
DOT = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def module(name="boardreport.py"):
    keep, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        loader = importlib.machinery.SourceFileLoader("under_test_" + name.split(".")[0].replace("-", "_"), str(ROOT / "bin" / name))
        found = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(found)
        return found
    finally:
        sys.dont_write_bytecode = keep


REPORT = module()


class Page(HTMLParser):
    """What a browser would make of the page: its elements, their attributes and its words."""

    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.tags, self.words, self.scripts, self.inside = [], [], [], None
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self.inside = tag if tag in ("script", "style") else None

    def handle_endtag(self, tag):
        self.inside = None

    def handle_data(self, data):
        (self.scripts if self.inside == "script" else self.words if self.inside is None else []).append(data)

    @property
    def text(self):
        return re.sub(r"\s+", " ", " ".join(self.words))


@pytest.fixture
def written(env, tmp_path):  # noqa: F811
    """A board with a plan, posts, runs and a decision, and a function that writes a report of it and draws it."""
    work, fake = team(env, tmp_path)
    began = time.time() - 7200
    board(env, "plan", "demo", "task", "draw", "--title", "draw the figure", "--owner", "AceAlpha", *CHIEF)
    board(env, "plan", "demo", "task", "check", "--title", "check the figure", "--owner", "AceAlpha", *CHIEF)
    board(env, "plan", "demo", "task", "draw", "--status", "working", "--from", "AceAlpha")
    board(env, "plan", "demo", "task", "draw", "--status", "done", "--from", "AceAlpha")
    folder = work / ".orrery-board" / "demo"
    told = json.loads((folder / "board.json").read_text())
    told["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(began))[:-2] + ":" + time.strftime("%z", time.localtime(began))[-2:]
    (folder / "board.json").write_text(json.dumps(told))
    fake.messages = [{"id": 40 + n, "ts": "x", "ts_unix": began + 600 * n, "sender": "CoolChief", "recipient": "AceAlpha", "kind": "to",
                      "topic": "board-demo", "subject": "[demo] step %d" % n, "body": "the wave was 0.02 % off, *twice*", "read_ts": None} for n in range(1, 5)]
    stamp = lambda at: time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(at))
    (folder / "runs.jsonl").write_text("".join(json.dumps(run) + "\n" for run in (
        {"agent": "AceAlpha", "run": "wave", "what": "the wave", "began": stamp(began + 600), "ended": stamp(began + 1800), "exit": 0},
        {"agent": "AceAlpha", "run": "big", "what": "the big one", "began": stamp(began + 1800), "ended": stamp(began + 2400), "exit": 1})))
    board(env, "decide", "demo", "--quote", "始めて良い", *CHIEF)
    (work / "out").mkdir()
    (work / "out" / "figure.png").write_bytes(DOT)
    board(env, "report", "demo", "--new", *CHIEF)
    [place] = (folder / "reports").iterdir()

    def draw(text, check=True, sender=CHIEF):
        (place / "report.md").write_text(text, encoding="utf-8")
        done = board(env, "report", "demo", "--build", *sender, check=check)
        return Page((place / "index.html").read_text(encoding="utf-8")) if done.returncode == 0 else done.stderr
    draw.place, draw.work, draw.fake, draw.began = place, work, fake, began
    return draw


def test_a_report_uses_the_first_binding_and_marks_saved_posts_when_offline(env, tmp_path):
    from test_cli import post_rows
    work, fake = team(env, tmp_path)
    root = work / ".orrery-board" / "demo"
    fake.instance, fake.topic_api = "first", True
    fake.messages = post_rows(101, "CoolChief", {"AceAlpha": "to"}, "[demo] ready", "first report", 0)
    assert "mail_instance_id" not in json.loads((root / "board.json").read_text())
    for offline in (False, False, True):
        fake.topic_soft_fail = offline
        created = board(env, "report", "demo", "--new", *CHIEF)
        assert "1 posts" in created.stdout
        material = sorted((root / "reports").glob("*/material.md"))[-1].read_text()
        assert "#101" in material
        assert ("保存済みの投稿" in material) == offline
    cached = root / "posts.json"
    cached.write_text(json.dumps(dict(json.loads(cached.read_text()), instance="other")))
    assert "0 posts" in board(env, "report", "demo", "--new", *CHIEF).stdout


def test_a_report_from_the_wish_to_the_page(env, written):  # noqa: F811
    """--new gathers the material and a file to fill in; --build refuses it unfilled, then draws a page whose numbers are
    the record's, and the list and the viewer's data name it."""
    material = (written.place / "material.md").read_text(encoding="utf-8")
    assert "draw the figure" in material and "失敗した計算" in material and "the big one" not in material.split("## 計算")[0]
    assert "#43" in material and "始めて良い" in material and "out/figure.png" in material and "0.02 % off" not in material  # no post's body
    refused = board(env, "report", "demo", "--build", *CHIEF, check=False)
    assert refused.returncode != 0 and "to be filled in" in refused.stderr and not (written.place / "index.html").exists()
    assert board(env, "report", "demo").stdout.strip().endswith("(not drawn yet)")
    page = written("""# 波が合った
> {{tasks.done}} つ済み、{{runs.failed}} 本失敗

::: cover image=out/figure.png
:::

::: numbers show="tasks runs failed"
- ずれ | 0.02 %
:::

::: good title="合った" post=41
**よかった**。#42 も見る。
:::

::: bad title="大きい計算が落ちた" post="43" next="小さく試す"
- 理由
:::

::: timeline
:::

::: decisions
- D1 | 始めた
:::

::: open
- 次
:::
""")
    assert "1 つ済み、1 本失敗" in page.text and "1 / 2" in page.text and "記入" in page.text and "始めて良い" in page.text
    assert {tag["data-post"] for _, tag in page.tags if "data-post" in tag} == {"41", "42", "43"}
    bars = [tag for _, tag in page.tags if (tag.get("class") or "").startswith("bar")]
    assert [("failed" in bar["class"]) for bar in bars if "run" in bar["class"].split()] == [False, True]
    assert "check the figure" in page.text and "draw the figure" not in page.text.split("まだ終わっていない作業")[1]
    listed = json.loads(board(env, "report", "demo", "--json").stdout)
    assert [item["title"] for item in listed] == ["波が合った"] and listed[0]["drawn"] and listed[0]["by"] == "CoolChief" and not listed[0]["changed"]
    ignored = (written.place.parent.parent / ".gitignore").read_text().splitlines()
    assert "reports/*/index.html" in ignored and "!reports/*/report.md" in ignored


@pytest.mark.parametrize("operation", ["--new", "--build", "--drop"])
def test_report_writer_loses_permission_at_handover_before_the_lock(env, written, monkeypatch, operation):  # noqa: F811
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    b, place = module("orrery-board"), written.place
    written("# DraftOne\n> 結\n" + NOTHING)
    (place / "report.md").write_text("# DraftTwo\n> 結\n" + NOTHING, encoding="utf-8")
    files = lambda: {f: f.read_bytes() for f in place.parent.rglob("*") if f.is_file()}
    before, locked, changed = files(), b.locked, []

    def delayed(directory, optional=False):
        if directory == place.parent.parent and not optional and not changed:
            changed.append(True)
            board(env, "handover", "demo", "CoolChief", "NewNova", "--no-annotate", *CHIEF)
        return locked(directory, optional=optional)

    monkeypatch.setattr(b, "locked", delayed)
    command = ["demo", operation] + ([] if operation == "--new" else [place.name])
    with pytest.raises(SystemExit, match=r"only the coordinator \(NewNova\)"):
        REPORT.main(b, [*command, *CHIEF])
    assert changed and files() == before
    assert REPORT.main(b, [*command, "--from", "NewNova"]) == 0
    assert files() != before


def test_only_the_coordinator_or_the_owner_writes_a_report(env, written):  # noqa: F811
    assert "only the coordinator" in written("# x\n\ny\n", check=False, sender=("--from", "AceAlpha"))
    assert "only the coordinator" in board(env, "report", "demo", "--new", "--from", "AceAlpha", check=False).stderr
    assert "x" in written("# x\n\ny\n", sender=("--from", "owner")).text
    board(env, "report", "demo", "--new", *CHIEF)  # a second one on the same day
    names = [item["id"] for item in json.loads(board(env, "report", "demo", "--json").stdout)]
    assert len(names) == 2 and names[0] == names[1] + "-2"  # the newest first
    assert "has no report 2020-01-01" in board(env, "report", "demo", "--build", "2020-01-01", *CHIEF, check=False).stderr


def test_what_people_wrote_is_shown_and_never_run(env, written):  # noqa: F811
    """Titles, posts, names of runs and tasks and the report's own text come from agents: on the page they are words."""
    evil = '<img src=x onerror=alert(1)><script>alert(2)</script>"\' onmouseover="alert(3)'
    board(env, "plan", "demo", "task", "check", "--title", evil, *CHIEF)
    board(env, "decide", "demo", "--quote", evil, *CHIEF)
    written.fake.messages[0]["subject"] = "[demo] " + evil
    page = written("""# T %s
> %s
::: summary
- **%s** `%s`
:::
::: numbers show=span
- %s | %s | %s
:::
::: good title="G <b>x</b>" post=41 next="<script>alert(4)</script>"
%s #41
:::
::: bad title="B" post=41 image=out/figure.png caption="<i>c</i>"
%s
:::
::: timeline
:::
::: decisions
:::
::: table
| %s | b |
| --- | --- |
| 1 | <u>2</u> |
:::
::: bars unit="<b>" source="<b>s</b>"
- a <script> | 3
:::
::: people
:::
::: talk
:::
::: open
:::
""" % ((evil,) * 10))
    kinds = {tag for tag, _ in page.tags}
    assert not kinds & {"iframe", "object", "embed", "link", "base", "form", "a", "u"}
    assert [name for _, tag in page.tags for name in tag if name.startswith("on")] == []
    assert len(page.scripts) == 1 and "alert(" not in page.scripts[0]
    assert all(tag["src"].startswith("data:image/") for _, tag in page.tags if "src" in tag)
    assert "alert(2)" in page.text  # shown as it was written


@pytest.mark.parametrize("text, said", [
    ("no title\n", "has no title"),
    ("# t\n\n::: nosuch\n:::\n", "line 3: there is no block 'nosuch'"),
    ("# t\n\n::: summary\n- a\n", "line 3: block summary is never closed"),
    ("# t\n\n::: summary\n- a\n::: note\n:::\n", "line 5: block summary (line 3) is not closed"),
    ("# t\n:::\n", "line 2: ::: closes no block"),
    ("# t\n::: summary colour=red\n- a\n:::\n", "block summary takes title, not colour"),
    ("# t\n::: summary big\n- a\n:::\n", "cannot read 'big'"),
    ("# t\n::: summary\na\n:::\n", "is not a line of the list"),
    ("# t\n::: good\nx\n:::\n", 'good needs title="…"'),
    ("# t\n::: good title=a post=999\nx\n:::\n", "post #999 is not on this board"),
    ("# t\n::: numbers show=wonders\n:::\n", "not wonders"),
    ("# t\n\n{{nosuch}}\n", "there is no number {{nosuch}}"),
    ("# t\n::: images\n- out/none.png | x\n:::\n", "there is no file out/none.png"),
    ("# t\n::: images\n- ../elsewhere.png | x\n:::\n", "lies outside the project folder"),
    ("# t\n::: quote post=41\nthe wave was 0.03 % off\n:::\n", "are not in post #41"),
    ("# t\n::: timeline\n- 1999-01-01 10:00 | x\n:::\n", "lies outside the board's time"),
    ("# t\n::: timeline\n- soon | x\n:::\n", "cannot read the time 'soon'"),
    ("# t\n::: table\n| a | b |\n| --- | --- |\n| 1 |\n:::\n", "a row of the table has 1 cells, its head 2"),
    ("# t\n::: decisions show=D9\n:::\n", "no decision D9 on this board (there are: D1)"),
    ("# t\n::: people\n- NoOne | x\n:::\n", "NoOne: not on this board's roster"),
    ("# t\n::: bars\n- a | many\n:::\n", "a bar is '- what | number | more'"),
    ("# t\n::: bars\n- a | −5\n:::\n", "none below zero"),
    ("# t\n::: quote post=41\n- - -\n:::\n", "are not in post #41"),
    ("# t\n::: cover image=out/figure.png\n:::\n::: cover image=out/figure.png\n:::\n", "a second cover"),
    ("# t\n::: compare before=out/figure.png\n:::\n", "compare needs before=… and after=…"),
    ("# t\n\n<ここに結論>\n", "is still to be filled in"),
])
def test_a_report_that_cannot_be_right_is_not_drawn_and_says_where(env, written, text, said):  # noqa: F811
    (written.work.parent / "elsewhere.png").write_bytes(DOT)
    assert said in written(text, check=False) and not (written.place / "index.html").exists()


def test_a_link_out_of_the_project_brings_no_file_into_the_page(env, written):  # noqa: F811
    (written.work.parent / "secret.png").write_bytes(DOT)
    (written.work / "out" / "link.png").symlink_to(written.work.parent / "secret.png")
    assert "lies outside the project folder" in written("# t\n::: images\n- out/link.png | x\n:::\n", check=False)
    (written.place / "own.png").write_bytes(DOT)  # the report's own folder will do
    assert written("# t\n::: images\n- own.png | x\n:::\n").tags


@pytest.mark.skipif(not REPORT.shutil.which("sips"), reason="macOS's sips makes the pictures lighter")
def test_pictures_are_made_light_and_a_drawing_stays_sharp(tmp_path):
    """A small PNG goes in as it is; a wide one is made narrower; a heavy one becomes a JPEG."""
    small, wide = tmp_path / "small.png", tmp_path / "wide.png"
    small.write_bytes(DOT)
    assert REPORT.lighter(small, 900, tmp_path) == small
    subprocess.run(["sips", "--resampleHeightWidth", "400", "3000", str(small), "--out", str(wide)], check=True, capture_output=True)
    made = REPORT.lighter(wide, 900, tmp_path)
    told = subprocess.run(["sips", "-g", "pixelWidth", str(made)], capture_output=True, text=True).stdout
    assert made != wide and "pixelWidth: 900" in told and made.suffix == ".png"
    heavy = tmp_path / "heavy.png"
    heavy.write_bytes(wide.read_bytes() + b"\0" * REPORT.PLAIN_LIMIT)
    assert REPORT.lighter(heavy, 900, tmp_path).stat().st_size < REPORT.PLAIN_LIMIT / 2


def exif(orientation, words):
    """An Exif part as a phone writes it: how the picture is to be turned, and more (here: words)."""
    tiff = b"II*\0" + (8).to_bytes(4, "little") + (1).to_bytes(2, "little") + b"\x12\x01\x03\0\x01\0\0\0" + orientation.to_bytes(4, "little") + b"\0\0\0\0" + words
    return b"\xff\xe1" + (len(tiff) + 8).to_bytes(2, "big") + b"Exif\0\0" + tiff


def test_a_picture_brings_nothing_along_of_where_and_by_whom_it_was_made(tmp_path):
    """Exif (a phone's place and time), comments, a program's notes: none of it goes into a page; the picture does."""
    chunk = lambda kind, body: len(body).to_bytes(4, "big") + kind + body + b"\0\0\0\0"
    noted = DOT[:33] + chunk(b"tEXt", b"Author\0Somebody") + chunk(b"eXIf", b"MM GPS 31.5") + chunk(b"tIME", b"1234567") + DOT[33:]
    assert REPORT.bare(noted) == DOT and REPORT.bare(DOT) == DOT
    if not REPORT.shutil.which("sips"):
        pytest.skip("macOS's sips makes the JPEG")
    small, plain = tmp_path / "dot.png", tmp_path / "plain.jpg"
    small.write_bytes(DOT)
    subprocess.run(["sips", "-s", "format", "jpeg", "--resampleHeightWidth", "20", "40", str(small), "--out", str(plain)], check=True, capture_output=True)
    data = REPORT.bare(plain.read_bytes())
    photo = data[:2] + exif(6, b"GPS 31.5 130.5") + b"\xff\xfe\0\x0aSomebody" + data[2:]
    assert REPORT.turn_of(photo) == 90 and REPORT.turn_of(data) == 0
    assert b"GPS" not in REPORT.bare(photo) and b"Somebody" not in REPORT.bare(photo) and REPORT.bare(photo)[-200:] == data[-200:]
    (tmp_path / "photo.jpg").write_bytes(photo)
    made = REPORT.bare(REPORT.lighter(tmp_path / "photo.jpg", 900, tmp_path).read_bytes())
    (tmp_path / "made.jpg").write_bytes(made)
    told = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(tmp_path / "made.jpg")], capture_output=True, text=True).stdout
    assert "pixelWidth: 20" in told and "pixelHeight: 40" in told and b"GPS" not in made and b"Exif" not in made  # upright, and bare


def test_a_block_has_one_heading(env, written):  # noqa: F811
    """Its usual one, its own title, or the '## ' line right above it: never two that say the same."""
    heads = lambda page: re.findall(r"<h2[^>]*>(.*?)</h2>", (written.place / "index.html").read_text(encoding="utf-8")) if page else None
    assert heads(written("# t あ\n::: people\n:::\n")) == ["チーム"]
    assert heads(written("# t あ\n::: people title=仲間\n:::\n")) == ["仲間"]
    assert heads(written("# t あ\n## 作った人\n::: people\n:::\n\n::: timeline by=member\n:::\n\n## あと\n::: timeline by=member\n:::\n")) == [
        "作った人", "だれが、いつ、何をしていたか", "あと"]
    assert heads(written("# t あ\n## 章\n言葉\n::: people\n:::\n")) == ["章", "チーム"]
    good, bad = "::: good title=a post=41\nx\n:::\n", "::: bad title=b post=41\nx\n:::\n"
    assert heads(written("# t あ\n" + good + bad)) == ["うまくいったこと", "うまくいかなかったこと"] == heads(written("# t あ\n" + bad + good))
    assert heads(written("# t あ\n## 失敗\n" + bad)) == ["失敗"] and heads(written("# t あ\n## うまくいかなかったこと\n言葉\n\n" + bad)) == ["うまくいかなかったこと"]
    assert heads(written("# t あ\n## 両方\n" + good + bad)) == ["両方", "うまくいったこと", "うまくいかなかったこと"]


def test_a_report_opened_after_a_move_cannot_jump_to_a_namesake(env, written):
    written("# t\n::: quote post=41\nthe wave was **0.02 % off**\n:::\n")
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stdout.readline().split()[-1].rstrip("/") + "/report?name=demo&id=" + written.place.name
        def links():
            with urllib.request.urlopen(url, timeout=10) as response:
                return [tag for _, tag in Page(response.read().decode()).tags if tag.get("data-post") == "41"]
        assert links()
        written.fake.instance = "other"
        board(env, "rebind", "demo", *CHIEF)
        assert not links()
        # The new Mail even has the exact words. Rebuilding a draft must not substitute them.
        rebuilt = board(env, "report", "demo", "--build", *CHIEF, check=False)
        assert rebuilt.returncode and "earlier Mail" in rebuilt.stderr and not links()
        board(env, "report", "demo", "--new", *CHIEF)
        other = next(p for p in written.place.parent.iterdir() if p != written.place)
        (other / "report.md").write_bytes((written.place / "report.md").read_bytes())
        board(env, "report", "demo", "--build", other.name, *CHIEF)
        assert 'data-post="41"' in (other / "index.html").read_text()
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_a_quote_is_the_posts_own_words(env, written):  # noqa: F811
    page = written("# t\n::: quote post=41\nthe wave was **0.02 % off**\n:::\n")
    assert "the wave was 0.02 % off" in page.text and "CoolChief" in page.text


def test_the_page_stands_alone_and_the_viewer_shuts_it_in(env, written):  # noqa: F811
    """The page names nothing outside itself; the viewer serves it only by a proper name, in an origin of its own that
    reaches neither the network nor the viewer's data, framed by the viewer alone."""
    page = written("# 題\n\n文\n\n::: people\n:::\n")
    text = (written.place / "index.html").read_text(encoding="utf-8")
    assert not re.findall(r"(?:src|href|url)\s*[=(]\s*[\"']?(?!data:)[a-z]+:", text) and "@import" not in text and "fetch(" not in page.scripts[0]
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stdout.readline().split()[-1].rstrip("/")

        def fetch(path, **headers):
            try:
                with urllib.request.urlopen(urllib.request.Request(url + path, headers=headers), timeout=10) as response:
                    return response.status, dict(response.headers), response.read()
            except urllib.error.HTTPError as error:
                return error.code, dict(error.headers), error.read()
        name = written.place.name
        status, headers, body = fetch("/report?name=demo&id=%s&theme=light" % name)
        policy = headers["Content-Security-Policy"]
        assert status == 200 and b'<html data-theme="light" lang="ja">' in body
        assert policy.startswith("sandbox allow-scripts;") and "default-src 'none'" in policy and "connect-src" not in policy
        assert "allow-same-origin" not in policy and "frame-ancestors 'self'" in policy and headers["X-Frame-Options"] == "SAMEORIGIN"
        assert "data-theme" not in fetch("/report?name=demo&id=%s&theme=x" % name)[2][:40].decode()
        for wrong in ("name=demo&id=..", "name=demo&id=%s/../x" % name, "name=../demo&id=" + name, "name=demo", "name=nosuch&id=" + name, "name=demo&id=2020-01-01"):
            assert fetch("/report?" + wrong)[0] == 404, wrong
        assert fetch("/report?name=demo&id=" + name, **{"Sec-Fetch-Site": "cross-site"})[0] == 403
        kept = (written.place / "index.html").read_bytes()
        (written.place / "index.html").write_bytes(kept.replace("文".encode(), "偽".encode()))
        assert fetch("/report?name=demo&id=" + name)[0] == 409  # not the page the Board drew
        (written.work.parent / "secret.html").write_text("secret")
        (written.place / "index.html").unlink()
        (written.place / "index.html").symlink_to(written.work.parent / "secret.html")
        code, _, said = fetch("/report?name=demo&id=" + name)
        assert code == 409 and b"secret" not in said
        (written.place / "index.html").unlink()
        (written.place / "index.html").write_bytes(kept)
        assert fetch("/report?name=demo&id=" + name)[0] == 200
        assert [item["id"] for item in json.loads(fetch("/api/board?name=demo&part=record")[2])["reports"]] == [name]
        page_policy = fetch("/")[1]["Content-Security-Policy"]
        assert "frame-ancestors 'none'" in page_policy and "default-src 'self'" in page_policy  # the viewer's own page as before
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_the_guide_shows_every_block_with_settings_the_program_takes(env):  # noqa: F811
    guide = board(env, "report", "--guide").stdout
    shown = {}
    for line in re.findall(r"^::: .+$", guide, re.M):
        name, rest = REPORT.OPEN.match(line).groups()
        shown.setdefault(name, set()).update(key for key, *_ in REPORT.GIVEN.findall(rest))
    assert set(shown) == set(REPORT.BLOCKS)
    assert all(keys <= set(REPORT.BLOCKS[name][1]) for name, keys in shown.items())
    named = set(re.findall(r"`([a-z.]+)`", guide.split("に書ける数字：")[1].split("\n")[0]))
    assert named == set(REPORT.facts(record_of([]), "ja"))


def test_odd_records_make_no_odd_numbers(env, written):  # noqa: F811
    """A run whose clock went back, a run of someone no longer on the roster, a number with an apostrophe."""
    folder = written.place.parent.parent
    stamp = lambda at: time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(at))
    with (folder / "runs.jsonl").open("a") as file:
        file.write(json.dumps({"agent": "GoneGoose", "run": "back", "what": "clock went back", "began": stamp(written.began + 4000), "ended": stamp(written.began + 1600), "exit": 0}) + "\n")
    page = written("# t あ\n\n::: numbers show=\"runs runs.failed\"\n- O'Brien | 5'000 & <3\n:::\n\n::: timeline by=member\n:::\n\n::: bars source=x\n- a | 1e3\n- b | 500\n:::\n")
    assert "計 30 分" in page.text and "5'000 & <3" in page.text and "GoneGoose" in page.text
    assert [tag["style"] for tag_, tag in page.tags if tag_ == "i" and tag.get("style", "").startswith("width")] == ["width:100.00%", "width:50.00%"]


def test_a_time_without_its_day_is_refused_where_it_could_be_any(env, written):  # noqa: F811
    told = json.loads((written.place.parent.parent / "board.json").read_text())
    told["created_at"] = "2026-12-01T09:00:00+09:00"
    (written.place.parent.parent / "board.json").write_text(json.dumps(told))
    assert "of which day? The board runs over several" in written("# t\n::: timeline\n- 20:14 | x\n:::\n", check=False)
    assert "x" in written("# t\n::: timeline\n- 12-02 20:14 | x\n:::\n").text


@pytest.mark.parametrize("name, old, new", [("report.md", b"DraftOne", b"DraftTwo"), ("scope.json", b"CoolChief", b"GoldChief")])
def test_same_size_draft_changes_with_restored_mtime_stop_the_build(env, written, monkeypatch, name, old, new):  # noqa: F811
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    b, place = module("orrery-board"), written.place
    written("# DraftOne\n> 結\n" + NOTHING)
    source = place / name
    previous = [(place / name).read_bytes() for name in ("index.html", "made.json")]
    assert not b.board_reports(place.parent.parent)[0]["changed"]
    real = REPORT.card_picture

    def edit(path):
        info = source.stat()
        assert old in source.read_bytes()
        source.write_bytes(source.read_bytes().replace(old, new))
        os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns))
        return real(path)

    monkeypatch.setattr(REPORT, "card_picture", edit)
    with pytest.raises(SystemExit, match="changed while the page was being made"):
        REPORT.main(b, ["demo", "--build", *CHIEF])
    assert [(place / name).read_bytes() for name in ("index.html", "made.json")] == previous
    assert b.board_reports(place.parent.parent)[0]["changed"]


def test_a_page_is_kept_only_of_the_text_it_was_drawn_from_and_with_its_record(env, written, monkeypatch):  # noqa: F811
    """O16 of the overall review (12-24): a text changed while its page was made was listed as drawn and unchanged, the page
    being the newer file; and a page whose record could not be written was one the viewer refused to show."""
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    b, place, text = module("orrery-board"), written.place, "# DraftOne\n> 結\n" + NOTHING
    files = lambda: {name: (place / name).read_bytes() for name in ("index.html", "made.json")}
    listed = lambda: [(item["title"], item["changed"]) for item in b.board_reports(place.parent.parent)]
    draw = lambda: REPORT.main(b, ["demo", "--build", *CHIEF])
    written(text)
    assert listed() == [("DraftOne", False)]
    before, real = files(), REPORT.card_picture

    def meanwhile(path):  # drawn, and about to be written: the text changes now
        (place / "report.md").write_text(text.replace("DraftOne", "DraftTwo"), encoding="utf-8")
        return real(path)
    (place / "report.md").write_text(text + "\nもう 1 行。\n", encoding="utf-8")
    with monkeypatch.context() as change:
        change.setattr(REPORT, "card_picture", meanwhile)
        with pytest.raises(SystemExit) as stopped:
            draw()
    assert "changed while the page was being made: nothing was changed" in str(stopped.value) and files() == before
    os.utime(place / "report.md", (1797934700.0, 1797934700.0))  # older than the page: what it holds counts, not its time
    assert listed() == [("DraftOne", True)]

    def full(*args):
        raise OSError(28, "No space left on device")
    with monkeypatch.context() as change:
        change.setattr(b, "write_json", full)  # the last of what is written: the record
        with pytest.raises(SystemExit) as stopped:
            draw()
    assert "stays as it was drawn last" in str(stopped.value) and files() == before
    assert not [path for path in place.parent.parent.iterdir() if path.name.startswith(".tmp-")]
    draw()
    assert listed() == [("DraftTwo", False)] and files() != before
    os.utime(place / "report.md")  # a new time alone is no change
    assert listed() == [("DraftTwo", False)]
    (place / "scope.json").write_text(json.dumps(dict(json.loads((place / "scope.json").read_text()), about="another")))
    assert listed() == [("DraftTwo", True)]
    made = json.loads((place / "made.json").read_text())
    del made["from"]  # drawn by a version before: by the times, as then
    (place / "made.json").write_text(json.dumps(made))
    os.utime(place / "report.md", (1797934700.0, 1797934700.0))
    assert listed() == [("DraftTwo", False)]
    os.utime(place / "report.md", (time.time() + 60, time.time() + 60))
    assert listed() == [("DraftTwo", True)]


def test_a_reports_tasks_are_the_plans_without_those_taken_off_it(env, written, monkeypatch):  # noqa: F811
    """O17 of the overall review (12-24): a task removed while at work stayed in the report's counts, and a board whose plan is
    older than its history lacked the tasks it began with. What the history does not know (when one was begun or done) is
    left unknown."""
    for key in ("HOME", "ORRERY_BOARD_HOME", "ORRERY_BOARD_DASHBOARD"):
        monkeypatch.setenv(key, env[key])
    folder = written.place.parent.parent
    counted = lambda record: (record.done, sorted(task["id"] for task in record.live), sorted(task["id"] for task in record.undone))

    def record():
        b = module("orrery-board")
        found = REPORT.gather(b, "demo", fresh=False)
        plan = json.loads((folder / "plan.json").read_text())["tasks"]
        assert counted(found)[:2] == (sum(task.get("status") == "done" for task in plan), sorted(task["id"] for task in plan if task.get("status") != "dropped"))
        return found
    board(env, "plan", "demo", "task", "fit", "--title", "the fit", "--owner", "AceAlpha", *CHIEF)
    board(env, "plan", "demo", "task", "fit", "--status", "working", "--from", "AceAlpha")
    board(env, "plan", "demo", "task", "fit", "--remove", "--why", "duplicate", *CHIEF)
    found = record()
    assert counted(found) == (1, ["check", "draw"], ["check"]) and "fit" not in found.unfinished
    [span] = [span for span in found.spans if span["task"] == "fit"]  # the work done on it till then is still shown
    assert span["stop"] <= time.time() and found.tasks["fit"]["status"] == "removed"
    assert "1 / 2" in written("# 題\n> {{tasks.done}} / {{tasks.total}}\n" + NOTHING + "::: timeline by=theme\n:::\n").text
    board(env, "plan", "demo", "task", "fit", "--title", "another fit", "--owner", "BoldBeta", *CHIEF)  # a new one by its id
    assert counted(record()) == (1, ["check", "draw", "fit"], ["check", "fit"])
    # A plan from before versions and history, and the change that begins them.
    (folder / "plan-history.jsonl").unlink()
    REPORT.shutil.rmtree(folder / "plan-versions")
    (folder / "plan.json").write_text(json.dumps({"goal": "g", "tasks": [{"id": "old", "title": "Old", "owner": "AceAlpha", "status": "done"},
                                                                         {"id": "on", "title": "On", "owner": "BoldBeta", "status": "working"}]}))
    assert counted(record()) == (1, ["old", "on"], ["on"])  # no change to it yet
    board(env, "plan", "demo", "task", "new", "--title", "New", "--owner", "AceAlpha", *CHIEF)
    found = record()
    assert counted(found) == (1, ["new", "old", "on"], ["new", "on"])
    assert (found.tasks["old"]["done"], found.tasks["on"]["began"]) == (None, None) and [span["task"] for span in found.spans] == ["on"]
    board(env, "plan", "demo", "task", "on", "--status", "done", "--from", "BoldBeta")
    found = record()
    assert counted(found) == (2, ["new", "old", "on"], ["new"]) and found.tasks["on"]["done"] and sum(bool(done) for _, done in found.paced) == 2
    # The plan has the last word: a change by hand is in no line of the history.
    plan = json.loads((folder / "plan.json").read_text())
    plan["tasks"] = [dict(task, status="done") if task["id"] == "new" else task for task in plan["tasks"] if task["id"] != "on"] + [{"id": "hand", "title": "Hand"}]
    (folder / "plan.json").write_text(json.dumps(plan))
    found = record()
    assert counted(found) == (2, ["hand", "new", "old"], ["hand"]) and found.tasks["new"]["done"] is None


def test_a_task_is_worked_on_from_each_start_to_each_stop():
    """Handed over, taken up again after it was done, or still going on: each stretch has its own bar and its own owner."""
    b = module("orrery-board")
    at = lambda minute: "2026-12-22T10:%02d:00+09:00" % minute
    edit = lambda minute, **after: {"at": at(minute), "edits": [dict({"kind": "task", "id": "a", "action": "change", "after": after}, owner=after.get("owner", "Ace"))]}
    history = [edit(0, title="one", owner="Ace", status="todo"), edit(5, status="working"), edit(10, status="done"), edit(20, status="working"),
               {"at": at(25), "edits": [{"kind": "task", "id": "a", "action": "change", "after": {"owner": "Bee"}, "owner": "Bee"}]}]
    tasks, spans = REPORT.spans_of(b, history, b.epoch(at(30)))
    start = b.epoch(at(0))
    assert [(span["owner"], (span["start"] - start) / 60, (span["stop"] - start) / 60) for span in spans] == [("Ace", 5, 10), ("Ace", 20, 25), ("Bee", 25, 30)]
    assert tasks["a"]["reopened"] == 1 and tasks["a"]["status"] == "working"


def test_a_report_may_cover_a_period_only(env, written):  # noqa: F811
    """--since: what happened from then on, for the material and for the page drawn later, and nothing from before."""
    past = written.fake.messages[1]["ts_unix"] + 60  # after #42
    at = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(past))
    board(env, "report", "demo", "--new", "--since", at, *CHIEF)
    place = max(written.place.parent.iterdir(), key=lambda path: len(path.name))
    material = (place / "material.md").read_text(encoding="utf-8")
    assert "#43" in material and "#42" not in material and "the big one" in material
    (place / "report.md").write_text("# 期間\n> {{posts}} 件\n\n::: numbers show=\"runs\"\n:::\n", encoding="utf-8")
    board(env, "report", "demo", "--build", place.name, *CHIEF)
    page = Page((place / "index.html").read_text(encoding="utf-8")).text
    assert "2 件" in page and re.search(r"計算 [12] 本", page)
    # A task done before the period is not done in it, though its title was changed since; one done in it is.
    board(env, "plan", "demo", "task", "draw", "--title", "draw it anew", *CHIEF)
    later = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + 1))
    time.sleep(1.2)
    board(env, "plan", "demo", "task", "check", "--status", "done", "--from", "AceAlpha")
    board(env, "report", "demo", "--new", "--since", later, *CHIEF)
    place = written.place.parent / (written.place.name + "-3")
    (place / "report.md").write_text("# 期間\n> {{tasks.done}}/{{tasks.total}}\n\n::: numbers show=tasks.done\n:::\n\n::: open\n:::\n", encoding="utf-8")
    board(env, "report", "demo", "--build", place.name, *CHIEF)
    page = Page((place / "index.html").read_text(encoding="utf-8")).text
    assert " 1/1 " in page and "この期間に済んだ作業" in page and "すべて済んだ" in page
    for wrong, said in (("soon", "--since takes"), ("2999-01-01", "nothing has happened")):
        assert said in board(env, "report", "demo", "--new", "--since", wrong, *CHIEF, check=False).stderr
    assert "--since goes with --new" in board(env, "report", "demo", "--build", "--since", "7d", *CHIEF, check=False).stderr


def record_of(tasks, posts=(), runs=(), themes=(), hours=48, papers=None):
    """A made-up record of ``hours``, for what a board of thousands of posts would take long to build."""
    begin = 1797934660.0
    held = {task["id"]: dict({"title": task["id"], "owner": "Ace", "status": "done", "reopened": 0, "blocked": 0, "began": begin, "added": begin, "done": None,
                             "theme": None, "in": True, "now": {}}, **task) for task in tasks}
    record = SimpleNamespace(
        name="demo", dir=ROOT / "tests", goal="g", begin=begin, end=begin + hours * 3600, posts=list(posts), tasks=held, live=list(held.values()),
        spans=[{"task": task["id"], "owner": task.get("owner", "Ace"), "start": begin + task["at"], "stop": begin + task["at"] + 600} for task in tasks if "at" in task],
        runs=list(runs), decisions=[], revisions=[], people=[{"name": "Ace", "role": "", "model": None, "posts": 0, "done": 0, "tokens": None, "left": False}],
        talk=REPORT.collections.Counter(), tokens=None, history=[], coordinator="Boss", done=sum(task["status"] == "done" for task in held.values()), themes=dict(themes),
        all_decisions=[], by_id={int(post["id"]): post for post in posts}, unfinished={key for key, task in held.items() if task["status"] not in ("done", "dropped")}, undone=[task for task in held.values() if task["status"] not in ("done", "dropped")], period=False,
        scope=[], before=None, whole=(begin, begin + hours * 3600), paced=[(task["added"], task["done"]) for task in held.values()],
        planned=[(task["theme"], task["status"]) for task in held.values()])
    if papers is not None:
        record.files = ([], [], papers)
    return record


def test_a_long_boards_material_still_fits_in_one_reading():
    """2,000 posts and 500 tasks: what was done, decided or put right is kept, the rest is counted."""
    posts = [{"id": n, "ts_unix": 1797934660.0 + n * 60, "sender": "Ace", "subject": "[demo] " + ("[done] part %d" % n if n % 100 == 0 else "word %d" % n), "body": "x"}
             for n in range(2000)]
    tasks = [{"id": "t%d" % n, "at": n * 300, "status": "todo" if n == 7 else "done"} for n in range(500)]
    text = REPORT.digest(module("orrery-board"), record_of(tasks, posts))
    assert len(text) < 40000 and "全部で 2000 件のうち" in text and "全部で 500 件" in text
    assert all("[done] part %d\n" % n in text for n in range(0, 2000, 100)) and "| `t7` t7 |" in text
    assert text.count("\n- #") == REPORT.LONG["posts"]


def test_the_chart_has_a_lane_for_each_theme_and_joins_what_is_too_much():
    D = SimpleNamespace(lang="ja", w=REPORT.WORDS["ja"], long=True, faces={"Ace": None})
    D.record = record_of([{"id": "a", "theme": "x", "at": 0}, {"id": "b", "theme": "y", "at": 900}, {"id": "c", "at": 1800}], themes=(("x", "First"), ("y", "Second"), ("z", "Never")),
                         runs=[{"agent": "Ace", "for": "b", "start": 1797934660.0, "stop": 1797934960.0}, {"agent": "Ace", "for": None, "start": 1797934660.0, "stop": 1797934960.0}])
    lanes = REPORT.lanes_of(D, "theme")
    assert [(re.sub("<[^>]+>", "", head).replace("A", ""), len(spans), len(runs)) for head, spans, runs in lanes] == [("First", 1, 0), ("Second", 1, 1), ("そのほか", 1, 1)]
    D.record = record_of([{"id": "t%d" % n, "theme": "x", "at": n * 400} for n in range(100)] + [{"id": "late", "theme": "x", "at": 90000}], themes=(("x", "First"),))
    [(_, spans, _)] = REPORT.lanes_of(D, "theme")
    bars = REPORT.joined(D, [dict(span, title=span["task"], label=span["task"]) for span in spans])
    assert [bar["label"] for bar in bars] == ["100 件の作業", "late"]
    D.record = record_of([{"id": "t%d" % n, "theme": "k%d" % n, "at": n * 700} for n in range(30)], themes=[("k%d" % n, "Theme %d" % n) for n in range(30)])
    lanes = REPORT.lanes_of(D, "theme")
    assert len(lanes) == REPORT.THEMES + 1 and len(lanes[-1][1]) == 30 - REPORT.THEMES  # the rest share one lane, none is lost


@pytest.mark.parametrize("number, ja, en", [(63, "63", "63"), (2957, "2,957", "2,957"), (12040000, "1,204 万", "12 M"), (310000000, "3.1 億", "310 M")])
def test_numbers_as_a_person_says_them(number, ja, en):
    assert (REPORT.count(number, "ja"), REPORT.count(number, "en")) == (ja, en)


def test_times_marked_on_the_chart_are_round_and_few():
    for whole in (600, 7200, 86400, 9 * 86400, 60 * 86400):
        marks, step = REPORT.ticks(1797934660, 1797934660 + whole)
        assert len(marks) <= 9 and all(1797934660 < mark <= 1797934660 + whole for mark in marks)
        zone = REPORT.datetime.datetime.fromtimestamp(1797934660).astimezone().utcoffset().total_seconds()
        assert all((mark + zone) % step == 0 for mark in marks)


def test_bars_that_overlap_are_drawn_apart():
    placed, rows = REPORT.packed([{"start": 0, "stop": 10}, {"start": 5, "stop": 8}, {"start": 10, "stop": 12}])
    assert rows == 2 and [row for row, _ in placed] == [0, 1, 0]
    placed, rows = REPORT.packed([{"start": n, "stop": 99} for n in range(20)])
    assert rows == REPORT.LANES and len(placed) == 20  # drawn over one another beyond that, none left out


# ── kinds, formulas, plots, checks, and what the writer is told ──────────────────────────────────────────────────

def drawing(text, kind=None, tmp_path=ROOT / "tests", **more):
    """The page, title, notes and card of a report on a made-up record, without a board (the lines of the text begin at 1)."""
    record = record_of([{"id": "one", "title": "the first run_9", "status": "done", "done": 1797934660.0 + 3600}, {"id": "two", "status": "working", "theme": "x"},
                        {"id": "three", "status": "todo", "theme": "x", "now": {"after": ["two"]}}, {"id": "four", "status": "blocked", "now": {"needs": "owner"}}],
                       [{"id": 41, "ts_unix": 1797934960.0, "sender": "Ace", "subject": "[demo] found", "body": "the wave was 0.0234 of it, 1,519 steps"}], themes=(("x", "First"), ("y", "Second")), **more)
    record.dir = record.directory = tmp_path
    b = module("orrery-board")
    b.portrait = lambda name: None
    page, title, notes, card = REPORT.draw(b, record, tmp_path, text, "Boss", "2026-12-23 09:00", kind)
    return SimpleNamespace(page=Page(page), html=page.split("</style>")[1].split("<script>")[0], title=title, notes=notes, card=card)


def refused(text, kind=None, **more):
    with pytest.raises(REPORT.Trouble) as error:
        drawing(text, kind, **more)
    return str(error.value)


NOTHING = "::: ask none=\"いま決めてほしいことは、ありません。\"\n:::\n"


@pytest.mark.parametrize("kind, lacking", [("overview", "no ask"), ("research", "no ask"), ("progress", "no status"), ("decision", "no ask"), ("lookback", "no ask")])
def test_a_kind_asked_for_has_what_its_reader_comes_for(kind, lacking):
    """The owner is told what to decide in every kind; a research report also holds its numbers against something and says
    its limits. A report begun without a kind is refused nothing, as before."""
    assert lacking in refused("# 題\n\n文です。\n", kind)
    assert drawing("# 題\n\n文です。\n").title == "題"
    assert "no check: " in refused("# 題\n" + NOTHING, "research") and "no limits: " in refused("# 題\n" + NOTHING, "research")
    assert "no options: " in refused("# 題\n" + NOTHING, "decision") and "no changes: " in refused("# 題\n" + NOTHING, "lookback")
    told = drawing("# 題\n> 結\n" + NOTHING + "::: check none=\"まだ比べていません。\"\n:::\n::: limits none=\"まだ分かりません。\"\n:::\n", "research")
    assert "まだ比べていません。" in told.page.text and "いま決めてほしいことは、ありません。" in told.page.text and told.card["kind"] == "research"
    assert "いま決めてほしいことはありません。 次は 3 日後です。" in drawing("# 題\n::: ask title=\"いま決めてほしいことはありません\"\n次は 3 日後です。\n:::\n", "overview").page.text


def test_each_kind_begins_with_its_own_outline_and_none_is_drawn_unfilled(env, written):  # noqa: F811
    """--kind and --theme and --about reach the outline, the material and the list; the outline names only blocks the
    program has, in an order that puts the owner's decision at the top."""
    for number, kind in enumerate(REPORT.KINDS, 2):
        said = board(env, "report", "demo", "--new", "--kind", kind, "--about", " the  wave ", *CHIEF).stdout
        assert "report --guide %s" % kind in said and "1 of 2 tasks done, 4 posts, 2 runs" in said
        place = written.place.parent / ("%s-%d" % (written.place.name, number))
        text = (place / "report.md").read_text(encoding="utf-8")
        blocks = re.findall(r"^::: ([a-z]+)", text, re.M)
        assert set(REPORT.NEEDS[kind]) <= set(blocks) <= set(REPORT.BLOCKS)
        assert [name for name in blocks if name not in ("words", "cover")].index("ask") <= 1
        done = board(env, "report", "demo", "--build", place.name, *CHIEF, check=False)
        assert done.returncode != 0 and "still to be filled in" in done.stderr
        assert json.loads((place / "scope.json").read_text())["kind"] == kind
        assert REPORT.WORDS["ja"]["k_" + kind] in (place / "material.md").read_text(encoding="utf-8").split("\n")[0]
    listed = json.loads(board(env, "report", "demo", "--json").stdout)
    assert [(item["kind"], item["about"], item["title"]) for item in listed] == [(kind, "the wave", "") for kind in reversed(REPORT.KINDS)] + [("overview", "", "")]
    last = written.place.parent / ("%s-%d" % (written.place.name, len(REPORT.KINDS) + 1))
    assert "only the coordinator" in board(env, "report", "demo", "--drop", last.name, "--from", "AceAlpha", check=False).stderr
    board(env, "report", "demo", "--drop", last.name, *CHIEF)
    assert not last.exists() and (last.parent / ".dropped" / last.name / "report.md").exists() and last.name not in board(env, "report", "demo").stdout
    assert "reports/.dropped/" in (last.parent.parent / ".gitignore").read_text().splitlines()
    assert "--kind goes with --new" in board(env, "report", "demo", "--build", "--kind", "research", *CHIEF, check=False).stderr


@pytest.mark.parametrize("tex, inside", [
    (r"\frac{a}{b}", "<mfrac>"), (r"\sqrt{x}", "<msqrt>"), ("x_i^2", "<msubsup>"), (r"\sum_{i=1}^{n} i", "munderover"), (r"\alpha \le \infty", "α"), (r"\mathrm{Re}", "Re")])
def test_a_formula_becomes_mathml(tex, inside):
    drawn = REPORT.boardmath.mathml(tex)
    assert drawn.startswith("<math") and inside in drawn
    Page(drawn)


@pytest.mark.parametrize("tex", ["{" * 4000 + "x" + "}" * 4000, r"\frac{a}", r"\nosuch{x}", "{a", "a}", r"\left( x", "x_1_2"])
def test_a_formula_that_cannot_be_read_says_so(tex):
    with pytest.raises(REPORT.boardmath.Unknown):
        REPORT.boardmath.mathml(tex)
    assert "line 3" in refused("# t\n\n$%s$ です。\n" % tex)


def test_figures_tables_and_formulas_are_numbered_and_named_from_the_text(tmp_path):
    (tmp_path / "a.png").write_bytes(DOT)
    text = "# 題\n\n{{fig:two}} と {{eq:e}} と [@goto] を見る。\n\n::: figure src=a.png\n一つ目\n:::\n::: figure name=two src=\"a.png a.png\"\n二つ目\n:::\n" \
           "::: equation name=e\nE = mc^2\n- E | エネルギー\n:::\n::: table title=表 post=41\n| a |\n| --- |\n| 1 |\n:::\n::: refs\n- goto | K. Goto (1994)\n:::\n"
    told = drawing(text, None, tmp_path)
    assert "図 1 と 式 1 と [1] を見る。" in told.page.text and "(a)" in told.page.text and "図 2" not in told.page.text  # only what is named, outside a research report
    whole = drawing(text + NOTHING + "::: check none=x\n:::\n::: limits none=x\n:::\n", "research", tmp_path)
    assert "図 2 と 式 1 と [1] を見る。" in whole.page.text and "図 1" in whole.page.text and "表 1" in whole.page.text
    ways = {tag["data-to"] for _, tag in whole.page.tags if "data-to" in tag}
    assert {"fig-two", "eq-e", "ref-goto"} <= ways <= {tag.get("id") for _, tag in whole.page.tags}  # each leads somewhere
    assert "names nothing here (there are: fig:two" in refused(text.replace("{{fig:two}}", "{{fig:three}}"), None, tmp_path=tmp_path)
    assert "refs holds no such key" in refused(text.replace("[@goto]", "[@nobody]"), None, tmp_path=tmp_path)
    assert "is taken" in refused(text + "::: figure name=two src=a.png\nx\n:::\n", None, tmp_path=tmp_path)


def test_a_plot_names_empty_input_and_invalid_scale_on_its_own_line(tmp_path):
    source = tmp_path / "data.csv"
    plot = "# t\n\n::: plot data=data.csv %s\ncaption\n:::\n"
    for empty in ("", "  # no readings\n", "x,y\n# pending\n"):
        source.write_text(empty)
        assert "line 3 (plot): data.csv has no columns or rows" in refused(plot % "", tmp_path=tmp_path)
    source.write_text("x,y\n1,2\n3,4\n")
    for option in ("xscale=bogus", "yscale=2bad", "yscale=1e999", "xscale=10^{3", "yscale=10^3}"):
        error = refused(plot % option, tmp_path=tmp_path)
        assert "line 3 (plot): " + option.split("=")[0] + "=" in error and "must be a number" in error
    told = drawing(plot % "xscale=1e-1 yscale=10^2", None, tmp_path)
    [lines] = [json.loads(tag["data-lines"]) for _, tag in told.page.tags if "data-lines" in tag]
    assert lines[0][0][:2] == ["0.1", "200"]
    assert drawing(plot % "xscale=10^{2}", None, tmp_path).page.tags


def test_a_plot_draws_what_the_file_holds(tmp_path):
    """A CSV's columns, chosen rows, a second line as dots, error bars, a line to compare with, and another unit."""
    (tmp_path / "t.csv").write_text("﻿material,volts,seen,made,sigma\nAu,100,1.0,0.9,0.1\nAu,1000,2.0,1.8,0.1\nAl,100,9,9,9\nAu,200,,1.2,0.1\n")
    base = "# t\n\n::: plot data=t.csv where=\"material=Au\" x=volts y=\"made seen\" labels=\"計算 | 実測\" points=seen err=\"sigma -\" xlabel=\"V\" ylabel=\"n\"%s\nどれも低い\n:::\n"
    told = drawing(base % " log=x ref=\"2.5 | 目安\" yscale=10", None, tmp_path)
    [lines] = [json.loads(tag["data-lines"]) for _, tag in told.page.tags if "data-lines" in tag]
    assert [[point[:2] for point in line] for line in lines] == [[["100", "9"], ["1000", "18"], ["200", "12"]], [["100", "10"], ["1000", "20"]]]  # Al is left out, a gap is a gap
    assert "目安" in told.page.text and "計算" in told.page.text and "t.csv" in told.page.text
    halves = drawing("# 題\n> 結\n\n::: table post=41\n| 区間 | 一致 |\n| --- | --- |\n| a | 629 / 629 |\n| b | 17/17 |\n:::\n").html
    assert halves.count('<td class="n">') == 2  # 629 / 629 stays on one line, to the right
    small = drawing("# t\n\n::: plot xlabel=a ylabel=b\n| x | y |\n| --- | --- |\n| 1 | 2 |\n| 2 | 4 |\nひとこと\n:::\n", None, tmp_path)
    assert "記入" in small.page.text and "ひとこと" in small.page.text
    for change, said in ((("y=\"made seen\"", "y=\"made nosuch\""), "no column nosuch (there are: material, volts"), (("data=t.csv", "data=../t.csv"), "there is no file ../t.csv"),
                         (("material=Au", "metal=Au"), "there is no column 'metal'"), (("material=Au", "material=Fe"), "nothing to draw"), (("labels=\"計算 | 実測\"", "labels=\"計算\""), "labels names 1 lines, y 2")):
        assert said in refused((base % "").replace(*change), None, tmp_path=tmp_path)
    (tmp_path / "zero.csv").write_text("x,y\n1,0\n2,-1\n")
    assert "above zero" in refused("# t\n\n::: plot data=zero.csv log=y\nx\n:::\n", None, tmp_path=tmp_path)
    for extra in ("ref=theory", "ref=\"0 | none\" log=y"):  # no number, or one that the axis cannot hold
        assert "line 3 (plot): ref=" in refused("# t\n\n::: plot %s\n| x | y |\n| --- | --- |\n| 1 | 2 |\n| 2 | 4 |\nx\n:::\n" % extra)


def test_a_long_line_is_thinned_without_losing_what_stands_out():
    points = [(n, 1000.0 if n == 5432 else float(n % 7), None) for n in range(20000)]
    kept = REPORT.thinned(points)
    assert len(kept) <= 702 and (5432, 1000.0, None) in kept and kept[0] == points[0] and kept[-1] == points[-1]


def test_the_board_reckons_how_far_numbers_are_apart():
    """Found against what they should be: in per cent or as they are; the difference itself; and never a verdict on a row
    whose cells can be read two ways."""
    told = drawing("# 題\n\n::: check post=41\n- 波 | 1.02 | 1.00 | 3 % | 理論\n- 膜 | 0.9 | 1.0 | 0.05 | 理論\n- 量 | 0.01 % | 1 % | はじめの量\n- 小さい | 3.5×10⁻¹¹ % | 1e-3 % | 式\n:::\n").page.text
    assert "+2 %" in told and "−0.1" in told and "ここに挙げた 4 件のうち、3 件が合格" in told and told.count("届かず") == 1
    assert "has 3 cells" in refused("# 題\n\n::: check\n- 波 | 1.02 | 1.00\n:::\n")
    for row in ("波 | 速い | 1.00 | 3 % | x", "波 | 1 | 0 | 3 % | x", "波 | 1 | 1 | 少し | x"):
        assert "cannot be reckoned" in refused("# 題\n\n::: check\n- %s\n:::\n" % row)
    assert "2 件のうち、2 件が合格" in drawing("# 題\n\n::: check post=41\n- a | 100 | 100 | 2 % | x\n- b | 1100 | 1010 | 100 | x\n:::\n").page.text


@pytest.mark.parametrize("text, value", [
    ("10", 10), ("100", 100), ("1100", 1100), ("1010 K", 1010), ("2,100", 2100), ("1000000", 1e6), ("0.10", 0.1), ("−4,096", -4096), ("約 12.5 %", 12.5), ("3〜33 %", 3), ("10-20", 10),
    ("1.2 × 10⁻³", 1.2e-3), ("1.2×10^-3", 1.2e-3), ("$3\\times10^{-3}$", 3e-3), ("10³", 1000), ("10^5 個", 1e5), ("2 × 10 個", 2), ("1e-3", 1e-3), ("2.5E4", 2.5e4), ("5e4481ab", None), ("５０", 50),
    ("5e999", None), ("x", None), ("", None), ("−", None)])
def test_a_number_is_read_as_a_person_reads_it(text, value):
    """100 was once read as 10 to the 0, and a check of it came out the wrong way round."""
    assert REPORT.value_in(text) == (value if value is None else pytest.approx(value, rel=1e-12))


def test_the_numbers_of_a_text_are_all_found():
    """A share is found as one: 0.08 % is not the 0.08 of something else, but the 0.0008 it is, or a table's 0.08."""
    assert REPORT.numbers_in("ran 1100 steps, 100 of 1010, 1.2 × 10⁻³ off, 0.0234 (−7)")[0] == pytest.approx([1.2e-3, 0.0234, 7, 100, 1010, 1100])
    there = REPORT.numbers_in("ran 1100 steps, 100 %, 0.08 s, 0.0005 of it, 1.234 m\n| 波 | 0.09 | 7.2 |")
    found = lambda text: REPORT.stands_in(there, *REPORT.numbers_told(text)[0][1:])
    assert [told[:2] for told in REPORT.numbers_told("loss 1.2e-3, 3 × 10⁻⁴, 10^5, v2.10, 12:30, 2026-12-23, a-101, 7 本, 0.5 %")] == [
        ("1.2e-3", pytest.approx(1.2e-3)), ("3 × 10⁻⁴", pytest.approx(3e-4)), ("10^5", pytest.approx(1e5)), ("0.5 %", 0.5)]
    noted = REPORT.numbers_in("loss 1.2e-3 at step 1100, acc 45.2%, 3.0e-4")
    assert all(REPORT.stands_in(noted, *REPORT.numbers_told(text)[0][1:]) for text in ("1.2e-3", "0.0012", "1.2 × 10⁻³", "0.452", "45.2 %", "3e-4")) and not REPORT.stands_in(noted, *REPORT.numbers_told("1.3e-3")[0][1:])
    assert all(map(found, ("1100 歩", "100 %", "0.05 %", "0.09 %", "7.2 %", "0.08 秒", "1234 mm", "1.23 m"))) and not any(map(found, ("10.1 秒", "0.08 %", "80.1 秒", "1100 %")))


def test_the_writer_is_told_what_weighs_most_first(tmp_path):
    """Words only the team knows, numbers that are nowhere in what they rest on (and where they stand side by side),
    a style that changes, the same thing twice: said, never forbidden."""
    (tmp_path / "result.md").write_text("# r\n\nother 7.77\n| Au | 1.592 | 1.418 | 0.8641 |\n")
    text = """# run_9 が合った
> 結論です。

::: words
- E4 | 1 つ目の工夫
:::

E4 は速いです。SEI は残っています。指示 1 で直しました。Ace が見ました。

::: good title="波は 2.34 % だった" post=41
値は 1.592 で、理論は 1.418 でした。
:::

::: bad title="長い" post=41
これはとても長い文で、いくつものことを一度に言おうとしていて、読む人が途中で何の話だったのかを忘れてしまうほど長く、さらにもう一つのことを付け足そうとしているので読みにくい。
計算の時間は、思っていたよりずっと長くかかった。
:::

::: open
- 計算の時間は、思っていたよりずっと長くかかった。
:::
"""
    record = {"papers": [(tmp_path / "result.md", 0.0, True, {"theme": None, "title": "x"})]}
    notes = drawing(text, None, tmp_path, **record).notes
    whole = "\n".join(notes)
    assert "line 8 still says 'E4'; your own list says: 1 つ目の工夫" in whole
    assert "run_9 (line 1)" in whole and "指示 1 (line 8)" in whole and "Ace (line 8)" in whole and "short names that are never explained: SEI (line 8)" in whole
    assert "line 10 (good): not in the posts or files it rests on: 1.592, 1.418. Look there: result.md:4" in whole and "2.34" not in whole  # 0.0234 in the post
    assert "sentence(s) of more than 70 characters" in whole and "said twice: lines 16 and 20" in whole and "keep to one" in whole
    assert [index for index, note in enumerate(notes) if "only the team" in note][0] < [index for index, note in enumerate(notes) if "sentence(s)" in note][0]
    lost = drawing("# 題\n\n::: finding title=波 level=確か why=x post=41\n値は 1.592 で、理論は 0.864 です。2.3 % 違います。\n:::\n", None, tmp_path, **record).notes
    assert any("line 3 (finding): not in the posts or files it rests on: 1.592, 0.864. Look there: result.md:4 (all of them side by side)" in note for note in lost), lost
    assert not any("rests on:" in note for note in drawing("# 題\n\n::: finding title=波 level=確か why=x source=\"result.md\"\n値は 1.592 で、理論は 0.864 です。\n:::\n", None, tmp_path, **record).notes)


def test_marks_at_a_sentences_end_do_not_change_how_it_speaks():
    text = "# 題\n> 結\n\n減りました（#41）。測っています [@k]。使いました（図の右）。残ります。\n\n::: refs\n- k | x\n:::\n"
    assert not any("keep to one" in note for note in drawing(text).notes)
    assert any("keep to one" in note for note in drawing(text.replace("残ります。", "残る。減った（#41）。")).notes)
    twice = "計算の時間は、思っていたよりずっと長くかかりました。"
    assert any("said twice: lines 4 and 6" in note for note in drawing("# 題\n> 結\n\n%s\n別の文です。\n%s\n" % (twice, twice)).notes)


def test_a_file_that_something_rests_on_is_as_small_as_a_posts_number(tmp_path):
    (tmp_path / "deep").mkdir()
    (tmp_path / "deep" / "result.md").write_text("1.592")
    told = drawing("# 題\n> 結\n\n::: finding title=波 level=確か why=x post=41 source=\"deep/result.md と、測定の記録\"\n値は 1.592 です。\n:::\n", None, tmp_path)
    assert [tag["data-tip"] for _, tag in told.page.tags if "file" in (tag.get("class") or "").split()] == ["deep/result.md"]
    assert "#41 result.md 測定の記録" in re.sub(r"\s+", " ", told.page.text) and not any("rests on:" in note for note in told.notes)
    assert any("the title is long" in note for note in drawing("# " + "とても長い題" * 9 + "\n> 結\n").notes)


def test_a_report_long_for_its_kind_names_its_longest_part():
    body = "".join("これは %d 番目の、ふつうの長さの文です。\n" % n for n in range(60))
    notes = drawing("# 題\n> 結\n" + NOTHING + "::: status level=順調\nよいです。\n:::\n" + body, "progress").notes
    assert any("long for its kind" in note and "line 8: text" in note for note in notes), notes
    assert not any("long for its kind" in note for note in drawing("# 題\n> 結\n" + body).notes)


def test_a_decision_has_letters_and_answers_to_copy():
    """The Board gives the letters by order, and makes the answers from the options, though they are written further up."""
    text = "# どれにしますか\n> B です\n::: ask until=\"12-24 の朝\" if-not=\"B で進めます\"\n話です。\n:::\n::: reply\n:::\n::: options best=%s\n- いまのまま | 速い。安い | 粗い | 6 時間\n- 案 B：上げる | 細かい | 遅い | 19 時間\n:::\n"
    for best in ("B", "\"案 B\"", "上げる"):
        told = drawing(text % best, "decision")
        copies = [tag["data-copy"] for _, tag in told.page.tags if "data-copy" in tag]
        assert copies[0].startswith("おすすめのとおり、B 案") and copies[1].startswith("A 案") and len(copies) == 3, best
        assert told.card["until"] == "12-24 の朝" and "返事がないときは" in told.page.text
    assert "best=D is none of the options (A いまのまま, B 上げる)" in refused(text % "D", "decision")
    assert "names no best one" in "".join(drawing(text.replace(" best=%s", ""), "decision").notes)


def test_how_things_stand_is_the_plans_own_count():
    """The word is the writer's, the numbers beside it are not; the plan's titles, written for the team, are only counted
    or folded away; what a task waits for is said in the writer's words."""
    text = "# 題\n::: status level=順調\nよいです。\n:::\n" + NOTHING + "::: tasks show=\"themes done doing waiting todo\"\n- two | 波を計算している\n- three | 図を描く\n- x | はじめの山\n- four | 決める\n:::\n"
    told = drawing(text, "progress")
    assert "動いているもの 1" in told.page.text and "待っているもの 1" in told.page.text and "止まっているもの 1" in told.page.text and "これから 1" in told.page.text
    assert "前の作業 1 件が済んでから" in told.page.text and "0 / 2" in told.page.text and "はじめの山" in told.page.text and "First" not in told.page.text and "Second" not in told.page.text  # a theme without tasks
    assert "オーナーの返事を待つ" in told.page.text
    asks = record_of([{"id": "a", "status": "todo", "now": {"after": ["b"], "needs": "owner"}}, {"id": "b", "status": "working"}])
    assert [task["id"] for task in REPORT.state_of(asks, "todo")] == ["a"] and REPORT.state_of(asks, "waiting") == []  # its question is not asked yet
    shown = re.sub(r"<details.*?</details>", "", told.html, flags=re.S)
    assert "the first run_9" in told.html and "the first run_9" not in shown
    assert told.card["status"] == "ok" and told.card["lead"] == "よいです。"
    record = record_of([{"id": "a", "status": "todo", "now": {"after": ["elsewhere"]}}])
    record.undone[0]["now"]["needs"] = "Ace"
    assert [task["id"] for task in REPORT.state_of(record, "waiting")] == ["a"]
    record.unfinished.add("elsewhere")  # a task of another theme, still open
    assert [task["id"] for task in REPORT.state_of(record, "todo")] == ["a"] and REPORT.state_of(record, "waiting") == []
    assert "no such task in what this report covers" in refused(text.replace("- two", "- twenty"), "progress")
    assert "status needs level=" in refused(text.replace("順調", "まあまあ"), "progress")


def test_why_it_happened_is_a_guess_until_something_shows_it():
    text = "# 題\n" + NOTHING + "::: causes title=遅れた%s\n- 遅れた\n- 測っていなかった\n:::\n::: changes\n- 測る | 窓口役が、次から | 表がある\n:::\n"
    assert "推測" in drawing(text % "", "lookback").page.text and "推測" not in drawing(text % " post=41", "lookback").page.text
    assert "level=sure says on what it rests" in refused("# 題\n\n::: finding title=波 level=確か\nx\n:::\n")
    assert "finding needs level=" in refused("# 題\n\n::: finding title=波 level=たぶん\nx\n:::\n")


@pytest.mark.parametrize("line, cells", [("a | b", ["a", "b"]), ("a｜b", ["a", "b"]), ("`a | b` | c", ["`a | b`", "c"]), ("$|x|$ | c", ["$|x|$", "c"]), ("a || b", ["a", "", "b"])])
def test_a_bar_inside_code_or_a_formula_parts_no_cells(line, cells):
    assert REPORT.cells_of(line) == cells


def test_a_number_with_many_zeros_is_written_with_its_power():
    text = drawing("# 題\n\n0.0000000123 と 0.001 と v0.00001.2 と 10.00001 です。\n").page.text
    assert "1.23 × 10⁻⁸ と 0.001 と v0.00001.2 と 10.00001 です。" in text


def test_words_from_the_new_blocks_are_shown_and_never_run(tmp_path):
    evil = "<img src=x onerror=alert(1)><script>alert(2)</script>' onmouseover=alert(3)"
    (tmp_path / "e.csv").write_text("x,%s\n1,2\n2,3\n" % evil.replace(",", ""))
    told = drawing("""# T
::: ask title="%s" until="%s" if-not="%s"
%s
:::
::: abstract
- %s | %s
:::
::: finding title="%s" level=確か why="%s"
%s
:::
::: plot data=e.csv xlabel="%s" ylabel="%s"
%s
:::
::: check source="%s"
- %s | 1 | 2 | 3 | %s
:::
::: conditions title="%s"
- %s | %s
:::
::: limits
- %s | %s
:::
::: options best=A
- %s | %s | %s | %s
:::
::: reply
- %s
:::
::: causes title="%s"
- %s | %s
:::
::: changes
- %s | %s | %s
:::
::: tasks
- two | %s
:::
::: next
- %s | %s
:::
::: reproduce
- %s | %s
:::
::: refs
- k | %s
:::
""" % ((evil,) * 37), None, tmp_path)
    kinds = {tag for tag, _ in told.page.tags}
    assert not kinds & {"iframe", "object", "embed", "link", "base", "form", "a", "u"} and len(told.page.scripts) == 1
    assert [name for _, tag in told.page.tags for name in tag if name.startswith("on")] == []
    assert all(tag["src"].startswith("data:image/") for _, tag in told.page.tags if "src" in tag) and "alert(2)" in told.page.text
    assert REPORT.boardmath.mathml("<b>").count("<b>") == 0


def test_a_report_may_cover_one_theme_of_the_plan(env, written):  # noqa: F811
    """--theme: its tasks and what names them; any post of the board may still be cited; a theme that is not there is said."""
    board(env, "plan", "demo", "thread", "waves", "--title", "The waves", *CHIEF)
    board(env, "plan", "demo", "task", "check", "--thread", "waves", *CHIEF)
    written.fake.messages[2].update(body="for check: it broke", ts_unix=time.time())
    board(env, "report", "demo", "--new", "--kind", "progress", "--theme", "The waves", *CHIEF)
    place = written.place.parent / (written.place.name + "-2")
    material = (place / "material.md").read_text(encoding="utf-8")
    assert "check the figure" in material and "draw the figure" not in material and "#43" in material and "#42" not in material and "「The waves」だけ" in material
    (place / "report.md").write_text("# 題\n::: status level=順調\n{{tasks.done}} / {{tasks.total}} です。#42 も。\n:::\n" + NOTHING, encoding="utf-8")
    board(env, "report", "demo", "--build", place.name, *CHIEF)
    page = Page((place / "index.html").read_text(encoding="utf-8"))
    assert "0 / 1 です。" in page.text and "42" in {tag.get("data-post") for _, tag in page.tags} and "The waves" in page.text
    assert "there is no theme 'nosuch' in the plan. Themes: waves (The waves)" in board(env, "report", "demo", "--new", "--theme", "nosuch", *CHIEF, check=False).stderr


def test_a_decisions_draft_asks_for_no_deadline(env, tmp_path):  # noqa: F811
    """The draft had a place for one to be filled in, and is not drawn while such a place is left: it pressed for a deadline."""
    work, _ = team(env, tmp_path)
    board(env, "report", "demo", "--new", "--kind", "decision", *CHIEF)
    [draft] = (work / ".orrery-board" / "demo" / "reports").glob("*/report.md")
    text = draft.read_text(encoding="utf-8")
    assert "\n::: ask\n<何の話か。" in text and 'until="<' not in text and 'if-not="<' not in text


def test_decision_guide_keeps_the_deadline_optional_in_ask(env):  # noqa: F811
    guide = board(env, "report", "--guide", "decision").stdout.split("## 相談の部品", 1)[1]
    assert all(word in guide for word in ("何の話か", "`ask`", "`if-not`", "`until`", "もとになった投稿"))
    assert "期限を作って書くことはしません" in guide
    assert "期限を作って書くことはしません" not in board(env, "report", "--guide", "progress").stdout
    text = ("# 次も続けますか\n> 続けます。\n::: ask\n試験の話です。\n:::\n"
            "::: options best=A\n- 続ける | 速い | 粗い\n- 戻す | 細かい | 遅い\n:::\n")
    shown = drawing(text, "decision")
    assert "試験の話です。" in shown.page.text and "until" not in shown.card and "返事がないときは" not in shown.page.text


def test_the_guide_of_one_kind_shows_only_what_that_kind_uses(env):  # noqa: F811
    whole = board(env, "report", "--guide").stdout
    for kind in REPORT.KINDS:
        guide = board(env, "report", "--guide", kind).stdout
        shown = set(re.findall(r"^::: ([a-z]+)", guide, re.M))
        assert set(REPORT.NEEDS[kind]) <= shown and len(guide) < 0.75 * len(whole) and "<!--" not in guide
        assert "words" in shown and ("options" in shown) == (kind == "decision") and ("equation" in shown) == (kind == "research")
    assert board(env, "report", "--guide", "poem", check=False).returncode != 0


@pytest.mark.parametrize("text, value", [
    ("2.5e-3V", 2.5e-3), ("2.5E−3 V", 2.5e-3), ("2.5e3V", 2500), ("1.5e-2 mm", 1.5e-2), ("2.5e-3.5 V", None), ("2.5e-3.", 2.5e-3), ("1e-4以下", 1e-4), ("2.5E－3", 2.5e-3), ("2.5e–3", 2.5e-3),
    ("$2.5\\cdot10^{-3}$", 2.5e-3), ("$2.5\\,\\times\\,10^{-3}$", 2.5e-3), ("2.5 E-3", None), ("2.5D-3", None), ("2.5×10-3 V", None), ("2.5*10**-3", None), ("2.5 × 10^(-3)", None), ("2.5 x 10 mm", 2.5)])
def test_an_exponent_is_read_with_a_unit_right_after_it_or_the_number_is_not_read_at_all(text, value):
    """2.5e-3V was read as 2.5, so a check passed a value a thousand times too large; an exponent left half read must
    not leave the number before it to be compared (overall review O06)."""
    assert REPORT.value_in(text) == (value if value is None else pytest.approx(value, rel=1e-12))


def test_a_check_refuses_out_of_range_or_unfinished_powers_with_units():
    for text in ("2.5e-301V", "2.5e+301V", "2.5e301V", "2.5 × 10^{-3.5} V", "2.5 × 10^-3.5 V",
                 "2.5 × 10^{-3 V", "2.5 × 10⁻ V", "10^-3.5 V", "10^{-2.5} V"):
        assert "cannot be reckoned" in refused("# 題\n\n::: check\n- 電圧 | %s | 2.5 V | 2 %% | x\n:::\n" % text)
    for text in ("2.5e-300V", "2.5e+300V", "2.5 × 10^{-3} V", "2.5 × 10⁻³ V"):
        assert REPORT.value_in(text) is not None
    assert REPORT.numbers_told("版 5e4481ab と 5e7b247") == []


def test_a_compound_or_parenthesized_share_cannot_be_ignored_in_a_check():
    check = "# 題\n\n::: check\n- 変化率 | %s | 基準\n:::\n"
    for cells in ("1 | 1 (%) | 2 %", "1 (‰) | 1", "1 V | 1 V | 1 %/s", "1 V | 1 V | 1 %?"):
        assert "one unit" in refused(check % cells), cells
    assert "1 件が合格" in drawing(check % "1.05 %/s | 1 %/s | 0.1 %/s").page.text


def test_check_cannot_discard_a_unit_suffix_or_mix_a_share_and_a_bare_number():
    check = "# 題\n\n::: check post=41\n- 量 | %s | 基準\n:::\n"
    for cells in ("2.5 秒 | 2.5 分 | 2 %", "100 円 | 100 万円 | 2 %", "5 個 | 5 万個 | 2 %",
                  "2.5 W/(m·K)² | 2.5 W/(m·K) | 2 %", "2.5 (m/s)^2 | 2.5 (m/s)^3 | 2 %",
                  "2.5 (m/s) | 2.5 (kg/m) | 2 %", "2.5 N-m | 2.5 N | 2 %", "2.5 kW-h | 2.5 kW | 2 %",
                  "2.5 m s -1 | 2.5 m s | 2 %", "0.5 | 2 %", "0.5 | 0.5 % | 1 %", "1 ‰ | 1 | 2 %",
                  "2.5 (m/s | 2.5 (m/s) | 2 %", "2.5 m? | 2.5 m | 2 %"):
        assert "one unit" in refused(check % cells), cells
    for cells in ("2.5 秒 | 2.5 秒 | 1 %", "2.5 (m/s)² | 2.5 (m/s)^2 | 1 %", "2.5 W/(m·K)² | 2.5 W/(m K)^2 | 1 %",
                  "0.5 % | 2 %", "0.5 | 0.5 | 1 %", "1 N-m | 1 N·m | 2 %", "1 m s -1 | 1 m s⁻¹ | 2 %",
                  "0.5 % | 2 % 以内", "0.5 % | **2 % 以下**", "1.0 m | 1.01 m | **2 % 以下**",
                  "2.5 m ± 0.1 m | 2.5 m | 1 %", "0.5 % ± 0.1 % | 2 %"):
        assert "1 件が合格" in drawing(check % cells).page.text, cells
    for cells in ("2.5 m ± 0.1 cm | 2.5 m | 1 %", "0.5 % ± 0.1 | 2 %", "2.5 秒 以下 | 2.5 分 以下 | 1 %"):
        assert "one unit" in refused(check % cells), cells


def test_a_check_reads_signed_and_compound_units_to_the_end():
    cell = "# 題\n\n::: check post=41\n- 密度 | 2.5 %s | 2.5 %s | 2 %% | x\n:::\n"
    for pair in (("m⁻²", "m⁻³"), ("m s⁻¹", "m"), ("m s⁻¹", "ms⁻¹"), ("m s^-1", "m s^-2"),
                 ("kg / m²", "kg / m³"), (r"$\mathrm{mV}$", "V"), ("m^{-2.5}", "m"),
                 ("cm-3", "cm-2"), ("s-1", "s"), ("N⋅m", "N"), ("J/(kg·K)", "J/kg")):
        assert "one unit" in refused(cell % pair), pair
    for pair in (("m⁻²", "m^-2"), ("m s⁻¹", "m·s^{-1}"), ("m / s²", "m/s^2"), ("m²", "m^2"),
                 ("J/(kg·K)", "J/(kg K)"), ("W m-2 K-1", "W m⁻² K⁻¹"), ("N・m", "N·m"), (r"\%", "%"),
                 ("mV-3 mV", "mV"), ("°C-30 °C", "°C")):  # the last two are ranges
        assert "1 件が合格" in drawing(cell % pair).page.text, pair


def test_a_check_never_passes_on_the_number_before_an_exponent_nor_across_two_units():
    """2.5e-3V against 2.5 V with 2 % allowed passed; 2.5 mV against 2.5 V would pass on the numbers alone (O06)."""
    told = drawing("# 題\n\n::: check post=41\n- 電圧 | 2.5e-3V | 2.5 V | 2 % | 理論\n:::\n").page.text
    assert told.count("届かず") == 1 and "0 件が合格" in told
    for row in ("2.5 mV | 2.5 V | 2 %", "2.5 ± 0.1 mV | 2.5 V | 2 %", "2.5(1) mV | 2.5 V | 2 %", "$2.5$ mV | 2.5 V | 2 %", "2.9 V | 2.4 V | 2 mV", "2.5 W/m2 | 2.5 W/m3 | 2 %", "0.5 V | 2 mV", "1.5 mV | 2 %"):
        assert "write them in one unit" in refused("# 題\n\n::: check\n- 電圧 | %s | 理論\n:::\n" % row), row
    for row in ("15 % | 10-20 % | 60 %", "10 m^2 | 10 m² | 2 %", "**2.5 V** | 2.5 V | 2 %", "`2.5 V` | 2.5 V | 2 %", "最大（2.5 V） | 2.5 V | 2 %", "2.5 V程度 | 2.5 V | 2 %", "2.5 V. | 2.5V-3V | 2 %", "25 ℃ | 25 °C | 2 %",
                "2.5 \u00b5m | 2.5 \u03bcm | 2 %", "3.1 \u00c5 | 3.1 \u212b | 2 %", "2.5 k\u03a9 | 2.5 k\u2126 | 2 %", "2.45 V | 2.4 V | 0.1 V", "2.45 V | 2.4 V | 0.1", "3 個 | 3 | 1"):
        assert "1 件が合格" in drawing("# 題\n\n::: check post=41\n- 電圧 | %s | 理論\n:::\n" % row).page.text, row
    assert "cannot be reckoned" in refused("# 題\n\n::: check\n- 電圧 | 2.5e-3.5 V | 2.5 V | 2 % | 理論\n:::\n")


def test_a_number_right_after_japanese_is_checked_against_the_posts_too():
    """ずれは0.02 %でした was skipped, as if the number were part of a name, so a wrong one went by unsaid (review 18)."""
    assert [told[:2] for told in REPORT.numbers_told("ずれは0.02 %でした")] == [("0.02 %", pytest.approx(0.02))]
    assert REPORT.numbers_told("v2 と run_7 と #41") == []  # what follows a letter, an underscore or # stays a name


def test_a_hash_is_no_number_and_an_exponent_may_end_a_sentence():
    """5e7b247 was told as 5 × 10⁷, which no post held; "2.34e-2." was read as 2.34."""
    assert REPORT.numbers_told("版 5e7b247、769e4d4、78e3ba31 で") == []
    assert [told[:2] for told in REPORT.numbers_told("It was 2.34e-2. ずれは 1e-4以下、3e-5Eh。")] == [("2.34e-2", pytest.approx(2.34e-2)), ("1e-4", pytest.approx(1e-4)), ("3e-5", pytest.approx(3e-5))]


def test_a_writers_card_png_never_becomes_a_disposable_picture(env, written):  # noqa: F811
    env["PATH"] = str(written.work / "no-sips")  # keep the small PNG byte for byte
    source = written.place / "card.png"
    source.write_bytes(DOT)
    ignore = written.place.parent.parent / ".gitignore"
    ignore.write_text(ignore.read_text().replace("reports/*/.orrery-card.*", "reports/*/card.*") + "personal\n")
    text = "# Wave\n> Yes\n" + NOTHING
    with_picture = text + "::: images\n- %s | Wave\n:::\n" % source.relative_to(written.work)
    written(with_picture)
    made = json.loads((written.place / "made.json").read_text())
    generated = written.place / made["card"]["picture"]["file"]
    written(text)
    assert source.is_file() and source.read_bytes() == DOT and not generated.exists()
    assert "reports/*/card.*" not in ignore.read_text() and "personal" in ignore.read_text()
    # An older report can still show the original. Redrawing never deletes that original.
    made["card"]["picture"]["file"] = source.name
    (written.place / "made.json").write_text(json.dumps(made))
    assert module("orrery-board").report_picture(written.place) == (DOT, "png")
    written(text)
    assert source.read_bytes() == DOT
    generated.write_bytes(DOT)  # the Board's own name: made.json, which git keeps, was taken back, and the picture stayed
    written(with_picture)
    written(text)
    assert not generated.exists()


def test_drawing_a_report_leaves_files_of_its_writer_named_card_alone(env, written):  # noqa: F811
    """Drawing removed every card.* beside the draft, a table of the writer's own among them; now only the picture the
    Board made last time goes, and a file of the writer's own is never written over (overall review O01)."""
    filled = written.place / "report.md"
    page = written("# 波が **半分** 済んだ\n> 結\n" + NOTHING + "::: images\n- out/figure.png | 波\n:::\n", check=False)
    own = written.place / "card.csv"
    own.write_text("a,b\n1,2\n", encoding="utf-8")
    made = json.loads((written.place / "made.json").read_text())["card"]["picture"]
    assert made and (written.place / made["file"]).exists(), page
    done = board(env, "report", "demo", "--build", written.place.name, *CHIEF, check=False)
    assert done.returncode == 0, done.stderr
    assert own.read_text(encoding="utf-8") == "a,b\n1,2\n" and (written.place / made["file"]).exists()
    (written.place / "made.json").unlink()  # git keeps it, and not the picture: a checkout may take back the one and leave the other
    done = board(env, "report", "demo", "--build", written.place.name, *CHIEF, check=False)
    assert "is not one the Board made" not in done.stdout + done.stderr and json.loads((written.place / "made.json").read_text())["card"]["picture"] == made
    (written.place / made["file"]).write_bytes(b"a picture of the writer's own")  # no longer the one the Board made
    done = board(env, "report", "demo", "--build", written.place.name, *CHIEF, check=False)
    assert done.returncode == 0 and "is not one the Board made" in done.stdout + done.stderr
    assert (written.place / made["file"]).read_bytes() == b"a picture of the writer's own"
    assert json.loads((written.place / "made.json").read_text())["card"]["picture"] is None and filled.exists()


@pytest.mark.skipif(not REPORT.shutil.which("sips"), reason="macOS's sips makes the card's picture")
def test_the_viewer_is_given_what_a_card_shows_and_only_the_picture_the_board_made(env, written):  # noqa: F811
    """A board's page gets its finished reports and those being written, the page of boards neither; a card's picture comes
    by a proper name and only as the Board made it; and the page knows every kind the program has."""
    small = written.work / "out" / "wide.png"
    subprocess.run(["sips", "--resampleHeightWidth", "40", "80", str(written.work / "out" / "figure.png"), "--out", str(small)], check=True, capture_output=True)
    board(env, "report", "demo", "--new", "--kind", "progress", "--about", "波", *CHIEF)
    place = written.place.parent / (written.place.name + "-2")
    (place / "report.md").write_text("# 波が **半分** 済んだ\n::: status level=遅れぎみ\n雨です。\n:::\n" + NOTHING + "::: images\n- out/wide.png | 波\n:::\n", encoding="utf-8")
    board(env, "report", "demo", "--build", place.name, *CHIEF)
    ignored = (written.place.parent.parent / ".gitignore").read_text().splitlines()
    picture = place / ".orrery-card.jpg"
    assert "reports/*/.orrery-card.*" in ignored and "reports/*/card.*" not in ignored and picture.exists()
    server = subprocess.Popen([PYTHON, str(CLI), "serve", "--port", "0"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stdout.readline().split()[-1].rstrip("/")

        def fetch(path):
            try:
                with urllib.request.urlopen(url + path, timeout=10) as response:
                    return response.status, dict(response.headers), response.read()
            except urllib.error.HTTPError as error:
                return error.code, dict(error.headers), error.read()
        assert "reports" not in json.loads(fetch("/api/boards")[2])["boards"][0]  # the page of boards shows none (the owner's wish, 12-23)
        [card] = json.loads(fetch("/api/board?name=demo&part=record")[2])["reports"]
        assert (card["id"], card["kind"], card["title"], card["lead"], card["status"], card["about"]) == (place.name, "progress", "波が 半分 済んだ", "雨です。", "late", "波")
        assert card["minutes"] == 1 and len(card["picture"]) == 16 and str(written.work) not in json.dumps(card)
        record = json.loads(fetch("/api/board?name=demo&part=record")[2])
        assert [item["id"] for item in record["reports"]] == [place.name] and [(item["id"], item["begun_by"]) for item in record["drafts"]] == [(written.place.name, "CoolChief")]
        ask = "/report-card?name=demo&id="
        status, headers, data = fetch(ask + place.name)
        assert status == 200 and headers["Content-Type"] == "image/jpeg" and data == picture.read_bytes()
        for wrong in (ask + written.place.name, ask + "..", ask + place.name + "/../" + written.place.name, "/report-card?name=../demo&id=" + place.name, "/report-card?name=nosuch&id=" + place.name):
            assert fetch(wrong)[0] == 404, wrong
        kept = picture.read_bytes()
        (written.work.parent / "elsewhere.jpg").write_bytes(kept)
        picture.unlink()
        picture.symlink_to(written.work.parent / "elsewhere.jpg")
        assert fetch(ask + place.name)[0] == 404  # what it leads to is the same, and still no file of the Board's
        picture.unlink()
        picture.write_bytes(kept)
        assert fetch(ask + place.name)[0] == 200
        picture.write_bytes(b"another picture")
        assert fetch(ask + place.name)[0] == 404
        made = json.loads((place / "made.json").read_text())
        made["card"]["picture"] = {"file": "../../../board.json", "sha256": "x"}
        made["card"]["themes"], made["card"]["minutes"], made["title"] = "no list", "many", {"a": 1}  # written by hand
        (place / "made.json").write_text(json.dumps(made))
        assert fetch(ask + place.name)[0] == 404
        [card] = json.loads(fetch("/api/board?name=demo&part=record")[2])["reports"]
        assert card["themes"] == [] and card["minutes"] is None and card["title"].startswith("波が")
        page = fetch("/")[2].decode("utf-8")
        assert set(re.findall(r"\bkind_(\w+):", page)) == set(REPORT.KINDS) == set(re.findall(r"^  ja: \{|^\s+(\w+): \"掲示板", page.split("const ASKS")[1].split("en: {")[0], re.M)) - {""} | {"overview"}
        assert all(".k-%s {" % kind in page for kind in REPORT.KINDS)
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_the_material_names_the_files_a_report_may_rest_on(tmp_path):
    """The reports that the plan names, newest first; tables with their columns and rows; pictures the plan names before
    those of the usual folders, no folder more than a few times; nothing from outside the project."""
    for name, text in (("reviews/new.md", "# new"), ("reviews/old.md", "# old"), ("out/t.csv", "# made by x\nvolts,seen\n1,2\n2,3\n"), ("elsewhere/n.png", "x"), ("tests/test_it/trial.png", "x")):
        (tmp_path / "p" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "p" / name).write_text(text)
    for n in range(9):
        (tmp_path / "p" / "out" / ("f%d.png" % n)).write_bytes(DOT)
    (tmp_path / "secret.md").write_text("x")
    os.utime(tmp_path / "p" / "reviews" / "old.md", (1797934700.0, 1797934700.0))
    record = record_of([{"id": "a", "at": 0, "now": {"evidence": ["reviews/old.md", "reviews/new.md", "../secret.md"], "note": "see elsewhere/n.png"}}])
    record.dir = tmp_path / "p"
    (tmp_path / "p" / "deliverables").mkdir()
    (tmp_path / "p" / "deliverables" / "REPORT.md").write_text("# what came of it")
    (tmp_path / "p" / "results").mkdir()
    (tmp_path / "p" / "results" / "t.csv").write_text((tmp_path / "p" / "out" / "t.csv").read_text())  # a copy
    text = REPORT.digest(module("orrery-board"), record, "research")
    assert text.index("`reviews/new.md`") < text.index("`reviews/old.md`") and "secret" not in text and "`deliverables/REPORT.md`" in text and text.count("t.csv") == 1
    record.about, record.files = "表面波の速さ", None
    (tmp_path / "p" / "reviews" / "old.md").write_text("# 表面波の話")
    os.utime(tmp_path / "p" / "reviews" / "old.md", (1797934700.0, 1797934700.0))
    (tmp_path / "p" / "results" / "run2").mkdir()
    (tmp_path / "p" / "results" / "run2" / "t.csv").write_text("# made by x\nvolts,seen\n1,2\n2,9\n")  # as long as the other, and not the same
    asked = REPORT.digest(module("orrery-board"), record, "research")
    assert asked.count("t.csv") == 2 and "run2/t.csv" in asked
    assert asked.index("`reviews/old.md`") < asked.index("`reviews/new.md`")  # it fits the words the report was asked with
    assert "/t.csv`" in text and "2 行）：volts, seen" in text
    pictures = text.split("## 使えそうな絵")[1]
    assert pictures.index("elsewhere/n.png") < pictures.index("out/f") and pictures.count("- out/f") == 4 and "trial.png" not in text


def test_the_ways_to_ask_name_the_report_feature_and_let_the_period_change():
    """One board, 12-25: asked for three days' report, a coordinator that had begun before the feature came wrote a file
    of its own; and the week in the words to copy read as fixed."""
    page = (ROOT / "viewer" / "index.html").read_text(encoding="utf-8")
    asks = page.split("const ASKS = {", 1)[1].split("};", 1)[0]
    assert asks.count("orrery-board report") == 2 * len(REPORT.KINDS) == 10  # every kind, in both languages
    assert "期間（「この 3 日」「12/23 から」など）は、送る前に書きかえてかまいません。" in page and "You may change the period" in page
    guide = (ROOT / "skills" / "orrery-board" / "coordinator.md").read_text(encoding="utf-8")
    assert "「3 日分のレポートを」" in guide and "自分でファイルに書かず" in guide and "`--since 3d`" in guide and "`--since 7d`" not in guide
    writing = (ROOT / "skills" / "orrery-board" / "report.md").read_text(encoding="utf-8")
    assert "3 日なら `3d`" in writing and "`2026-12-23`" in writing
