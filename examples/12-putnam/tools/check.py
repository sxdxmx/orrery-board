#!/usr/bin/env python3
"""Check the Putnam 2026 proofs in this folder.

    python3 tools/check.py A1 [B2 ...]   check these problems
    python3 tools/check.py --all         check all twelve
    python3 tools/check.py --status      show the last result of each problem
    python3 tools/check.py --file F      run Lean on any file (experiments); prints Lean's messages

A check of problem P reads your file Putnam2026/P.lean and the frozen statement statements/P.lean, then
  1. refuses what the brief forbids (sorry is only reported), and needs the frozen header (imports, opens);
  2. compiles your file with Lean on one thread;
  3. compiles a small file that restates the frozen theorem and takes yours as its proof, and prints
     the axioms it rests on.
PASS needs no Lean error, the restated theorem accepted, no axioms beyond propext, Classical.choice and
Quot.sound, and, for a problem with an answer, an answer without sorry. Whether the answer is right is
judged by the owner at the end. INCOMPLETE means sorry is left; FAIL means an error, a forbidden
construct or a changed statement; TIMEOUT and BUSY (no free Lean slot) mean: try again.

At most two Lean processes run at a time for the whole folder (--wait seconds of waiting for a slot).
Every check is appended to results/history.jsonl, and the last one per problem is results/last/P.json.
"""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROBLEMS = [f"{s}{k}" for s in "ABCD" for k in (1, 2, 3)]
ANSWER = {"A1", "A2", "B1", "B2", "C1", "D1"}
SLOTS = 2
ALLOWED_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
ALLOWED_OPTION = re.compile(
    r"(maxHeartbeats|maxRecDepth|synthInstance\.maxHeartbeats|synthInstance\.maxSize|"
    r"exponentiation\.threshold|linter\.[\w.]+|pp\.[\w.]+|trace\.[\w.]+)$")
# Commands that may change how the frozen statement reads, or that skip the kernel.
COMMAND = re.compile(
    r"^[ \t]*(?:@\[[^\]]*\][ \t]*)?(?:(?:private|protected|noncomputable|local|scoped|partial|nonrec)[ \t]+)*"
    r"(axiom|instance|opaque|notation|infix|infixl|infixr|prefix|postfix|macro|macro_rules|syntax|"
    r"elab|elab_rules|declare_syntax_cat|run_cmd|run_elab|run_meta|#eval|#exit|unsafe)\b", re.M)
# Lean commands that ask a web service (LeanSearchClient's #leansearch, #loogle and #search; polyrith calls Sage).
WEB = re.compile(r"#(leansearch|moogle|loogle|search)\b|\bpolyrith\b")
ANYWHERE = [
    (re.compile(r"\bnative_decide\b|\+\s*native\b"), "native_decide runs compiled code instead of the kernel"),
    (re.compile(r"\bimplemented_by\b|\bextern\b"), "implemented_by / extern"),
    (re.compile(r"\battribute\s*\[[^\]]*\binstance\b"), "an instance attribute (use haveI / letI inside the proof)"),
    (re.compile(r"\bopen\s+private\b"), "open private"),
    (WEB, "a command that asks a web service (#leansearch, #loogle, #search, polyrith): the web is not allowed"),
]


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def strip_comments(text):
    """Blank out comments and string literals, keeping line breaks (nested block comments allowed)."""
    out, i, n, depth = [], 0, len(text), 0
    while i < n:
        if depth:
            if text.startswith("/-", i):
                depth += 1; i += 2; continue
            if text.startswith("-/", i):
                depth -= 1; i += 2; continue
            out.append("\n" if text[i] == "\n" else " "); i += 1; continue
        if text.startswith("/-", i):
            depth = 1; i += 2; continue
        if text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text[i] == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(" " * (min(j, n - 1) - i + 1)); i = j + 1; continue
        out.append(text[i]); i += 1
    return "".join(out)


def frozen_parts(problem):
    """The header (text before the module doc), and the theorem's binders and conclusion."""
    text = (ROOT / "statements" / f"{problem}.lean").read_text(encoding="utf-8")
    header = text[:text.index("/-!")]
    name = f"putnam_2026_{problem.lower()}"
    start = text.index(f"theorem {name} ") + len(f"theorem {name} ")
    end = text.rindex(":= by")
    sig = text[start:end]
    depth = 0
    for k, ch in enumerate(sig):
        if ch in "([{⦃":
            depth += 1
        elif ch in ")]}⦄":
            depth -= 1
        elif ch == ":" and depth == 0 and not sig.startswith(":=", k):
            return header, sig[:k].strip(), sig[k + 1:].strip()
    raise SystemExit(f"cannot read the frozen statement of {problem}")


def toolchain():
    """The lean binary of this folder's toolchain, and LEAN_PATH for Mathlib."""
    elan = shutil.which("elan") or str(Path(os.environ.get("ELAN_HOME", Path.home() / ".elan")) / "bin" / "elan")
    lean = subprocess.run([elan, "which", "lean"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    paths = [str(p / ".lake" / "build" / "lib" / "lean") for p in sorted((ROOT / ".lake" / "packages").iterdir())]
    paths.append(str(ROOT / ".lake" / "build" / "lib" / "lean"))
    return lean, paths


class Busy(Exception):
    pass


class Slot:
    """One of the folder's two Lean slots (an flock, released when this process ends)."""

    def __init__(self, wait):
        locks = ROOT / ".locks"
        locks.mkdir(exist_ok=True)
        deadline = time.time() + wait
        while True:
            for k in range(SLOTS):
                fd = os.open(locks / f"lean-{k}", os.O_RDWR | os.O_CREAT, 0o644)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.fd = fd
                    return
                except BlockingIOError:
                    os.close(fd)
            if time.time() > deadline:
                raise Busy()
            time.sleep(0.5)

    def release(self):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


def run_lean(lean, lean_path, args, timeout):
    env = dict(os.environ, LEAN_PATH=":".join(lean_path))
    proc = subprocess.Popen([lean, "-j1", "--json", *args], cwd=ROOT, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        return None, []
    messages = []
    for line in out.splitlines():
        try:
            m = json.loads(line)
        except json.JSONDecodeError:
            m = {"severity": "error", "data": line, "pos": None, "fileName": ""}
        messages.append(m)
    return proc.returncode, messages


def show(m, limit=None):
    pos = m.get("pos") or {}
    where = f"{Path(m.get('fileName') or '?').name}:{pos.get('line', '?')}:{pos.get('column', '?')}"
    text = str(m.get("data", "")).strip()
    if limit and len(text) > limit:
        text = text[:limit] + " …"
    return f"{where}: {m.get('severity')}: {text}"


def axioms_of(messages, name):
    for m in messages:
        data = str(m.get("data", ""))
        if f"'{name}'" in data:
            if "does not depend on any axioms" in data:
                return []
            hit = re.search(r"depends on axioms:\s*\[([^\]]*)\]", data, re.S)
            if hit:
                return [a.strip() for a in hit.group(1).split(",") if a.strip()]
    return None


def static_problems(text, header):
    found = []
    if not text.startswith(header):
        found.append("the file must start with the frozen header (the same imports and opens as statements/)")
    code = strip_comments(text)
    for m in re.finditer(r"^[ \t]*import\s+(\S+)", code, re.M):
        if not (m.group(1) == "Mathlib" or m.group(1).startswith("Mathlib.")):
            found.append(f"import {m.group(1)} (only Mathlib may be imported)")
    for m in COMMAND.finditer(code):
        found.append(f"line {code.count(chr(10), 0, m.start()) + 1}: `{m.group(1)}` is not allowed")
    for pattern, why in ANYWHERE:
        for m in pattern.finditer(code):
            found.append(f"line {code.count(chr(10), 0, m.start()) + 1}: {why}")
    for m in re.finditer(r"\bset_option\s+([\w.]+)", code):
        if not ALLOWED_OPTION.match(m.group(1)):
            found.append(f"line {code.count(chr(10), 0, m.start()) + 1}: set_option {m.group(1)} is not allowed")
    return found


def record(result):
    (ROOT / "results" / "last").mkdir(parents=True, exist_ok=True)
    (ROOT / "results" / "last" / f"{result['problem']}.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    line = json.dumps({k: result[k] for k in ("time", "problem", "status", "seconds", "who", "sha256", "reason")},
                      ensure_ascii=False)
    with open(ROOT / "results" / "history.jsonl", "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(line + "\n")
        fcntl.flock(f, fcntl.LOCK_UN)


def check(problem, args, lean, lean_path):
    started = time.time()
    mine = ROOT / "Putnam2026" / f"{problem}.lean"
    text = mine.read_text(encoding="utf-8")
    header, binders, conclusion = frozen_parts(problem)
    name = f"putnam_2026_{problem.lower()}"
    result = {"time": now(), "problem": problem, "who": args.who, "sha256": hashlib.sha256(text.encode()).hexdigest()[:16],
              "status": "", "seconds": 0, "reason": "", "answer": None, "axioms": None, "messages": []}

    def finish(status, reason, messages=()):
        result.update(status=status, reason=reason, seconds=round(time.time() - started, 1),
                      messages=[show(m) for m in messages][:60])
        record(result)
        return result

    found = static_problems(text, header)
    if found:
        return finish("FAIL", "; ".join(found[:5]))
    try:
        slot = Slot(args.wait)
    except Busy:
        return finish("BUSY", f"no free Lean slot within {args.wait} s (two checks are running); try again")
    work = Path(tempfile.mkdtemp(prefix=f"check-{problem}-", dir=ROOT / "tmp"))
    try:
        (work / "Putnam2026").mkdir()
        code, messages = run_lean(lean, lean_path, ["-R", str(ROOT), "-o", str(work / "Putnam2026" / f"{problem}.olean"),
                                                    str(mine)], args.timeout)
        if code is None:
            return finish("TIMEOUT", f"Lean took longer than {args.timeout} s on your file")
        errors = [m for m in messages if m.get("severity") == "error"]
        if errors or code != 0:
            return finish("FAIL", f"{len(errors)} Lean error(s) in your file", errors or messages)
        imports = "".join(l + "\n" for l in header.splitlines() if l.startswith("import "))
        rest = "".join(l + "\n" for l in header.splitlines() if not l.startswith("import "))
        stmt = f"∀ {binders}, {conclusion}" if binders else conclusion
        # The header's opens stay inside the section, so that #print axioms prints full names.
        probe = (f"{imports}import Putnam2026.{problem}\n\nsection\n{rest}\n"
                 f"theorem {name}_check : {stmt} := {name}\n\nend\n\n#print axioms {name}_check\n")
        if problem in ANSWER:
            probe += f"#print axioms {name}_solution\n"
        (work / "Check.lean").write_text(probe, encoding="utf-8")
        code, messages2 = run_lean(lean, [str(work)] + lean_path, [str(work / "Check.lean")], 60)
        if code is None:
            return finish("TIMEOUT", "Lean took longer than 60 s on the restated theorem")
        errors = [m for m in messages2 if m.get("severity") == "error"]
        if errors:
            return finish("FAIL", "the frozen theorem does not accept your proof: the statement in your file "
                                  "differs from statements/ (or a name is missing)", errors)
        ax = axioms_of(messages2, f"{name}_check")
        result["axioms"] = ax
        if ax is None:
            return finish("FAIL", "could not read the axioms", messages2)
        if problem in ANSWER:
            sol = axioms_of(messages2, f"{name}_solution")
            result["answer"] = "sorry" if sol is None or "sorryAx" in sol else "filled"
        sorry_left = "sorryAx" in ax
        other = sorted(set(ax) - ALLOWED_AXIOMS - {"sorryAx"})
        if other:
            return finish("FAIL", f"uses axioms beyond propext, Classical.choice and Quot.sound: {', '.join(other)}")
        warnings = [m for m in messages if m.get("severity") == "warning"]
        if sorry_left:
            where = [show(m, 120) for m in warnings if "sorry" in str(m.get("data", ""))][:5]
            return finish("INCOMPLETE", "sorry is left" + (": " + "; ".join(where) if where else ""))
        return finish("PASS", "answer filled" if problem in ANSWER else "")
    finally:
        slot.release()
        shutil.rmtree(work, ignore_errors=True)


def note_scratch(args, path, seconds, status):
    with open(ROOT / "results" / "scratch.jsonl", "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps({"time": now(), "who": args.who, "file": str(path), "seconds": seconds,
                            "status": status}) + "\n")
        fcntl.flock(f, fcntl.LOCK_UN)


def scratch(path, args, lean, lean_path):
    started = time.time()
    hit = WEB.search(strip_comments(path.read_text(encoding="utf-8")))
    if hit:
        note_scratch(args, path, 0, "REFUSED-WEB")
        print(f"REFUSED: `{hit.group(0)}` asks a web service, and the web is not allowed")
        return 2
    try:
        slot = Slot(args.wait)
    except Busy:
        print(f"BUSY: no free Lean slot within {args.wait} s; try again")
        return 4
    try:
        code, messages = run_lean(lean, lean_path, [str(path)], args.timeout)
    finally:
        slot.release()
    seconds = round(time.time() - started, 1)
    note_scratch(args, path, seconds, "TIMEOUT" if code is None else ("ERROR" if code else "OK"))
    if code is None:
        print(f"TIMEOUT after {args.timeout} s")
        return 3
    for m in messages:
        print(show(m))
    print(f"-- {'errors' if code else 'no errors'} ({seconds} s)")
    return 1 if code else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("problems", nargs="*", help="A1 … D3")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--file", help="run Lean on this file (experiments)")
    ap.add_argument("--timeout", type=int, default=90, help="seconds for Lean on your file (default 90)")
    ap.add_argument("--wait", type=int, default=30, help="seconds to wait for a free Lean slot (default 30)")
    ap.add_argument("--who", default=os.environ.get("AGENT_NAME", "unknown"))
    ap.add_argument("-v", "--verbose", action="store_true", help="print all of Lean's messages")
    args = ap.parse_args()
    (ROOT / "tmp").mkdir(exist_ok=True)
    (ROOT / "results").mkdir(exist_ok=True)
    if args.status:
        for p in PROBLEMS:
            f = ROOT / "results" / "last" / f"{p}.json"
            r = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
            print(f"{p}  {r['status']:<10} {r['time']}  {r['who']}  {r['reason'][:90]}" if r else f"{p}  (not checked)")
        return 0
    lean, lean_path = toolchain()
    if args.file:
        return scratch(Path(args.file).resolve(), args, lean, lean_path)
    todo = PROBLEMS if args.all else [p.upper() for p in args.problems]
    if not todo or any(p not in PROBLEMS for p in todo):
        ap.error("name problems A1 … D3, or use --all, --status or --file")
    worst = 0
    rank = {"PASS": 0, "INCOMPLETE": 1, "FAIL": 2, "TIMEOUT": 3, "BUSY": 4}
    for p in todo:
        r = check(p, args, lean, lean_path)
        extra = f"  answer={r['answer']}" if r["answer"] else ""
        print(f"{p}  {r['status']:<10} {r['seconds']:6.1f} s{extra}  {r['reason']}")
        lines = r["messages"] if args.verbose else r["messages"][:12]
        for m in lines if r["status"] != "PASS" else []:
            print("    " + m.replace("\n", "\n    "))
        worst = max(worst, rank[r["status"]])
    return worst


if __name__ == "__main__":
    sys.exit(main())
