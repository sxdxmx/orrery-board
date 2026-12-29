#!/usr/bin/env python3
"""List web use, sub-agents and reads outside the work folder in a Claude Code session record (owner side).

    python3 owner/audit_claude.py <work folder> [--json out.json]

For a board team, use `orrery-board audit <board>` instead.

Read-only. Reads ~/.claude/projects/<folder path with / as ->/*.jsonl (the sessions started in that folder).
"""
import argparse, datetime, json, re
from pathlib import Path

NET = re.compile(r"\bcurl\b|\bwget\b|https?://|urllib|\brequests\.|\bgit\s+(clone|fetch|pull|ls-remote)\b|"
                 r"\bpip3?\s+install\b|\bbrew\s+(install|fetch|update)\b|pybamm", re.I)
LOCAL = {"Bash", "Read", "Write", "Edit", "MultiEdit", "Grep", "Glob", "NotebookEdit", "TodoWrite", "ToolSearch", "BashOutput", "KillShell"}

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("workdir"); ap.add_argument("--json"); a = ap.parse_args()
    work = str(Path(a.workdir).expanduser().resolve())
    proj = Path.home() / ".claude" / "projects" / work.replace("/", "-")
    counts = {"tool_calls": 0, "web": 0, "net_bash": 0, "subagent": 0, "outside_read": 0, "other_tool": 0}
    findings = []
    for f in sorted(proj.glob("*.jsonl")):
        for line in open(f, encoding="utf-8", errors="replace"):
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            msg = o.get("message") or {}
            if o.get("type") != "assistant" or not isinstance(msg.get("content"), list):
                continue
            ts = o.get("timestamp", "")
            for c in msg["content"]:
                if c.get("type") != "tool_use":
                    continue
                counts["tool_calls"] += 1
                name, inp = c.get("name", ""), c.get("input") or {}
                kind = None
                if name.startswith("mcp__orrery"):
                    continue
                if name in ("WebSearch", "WebFetch") or "web" in name.lower() or name.startswith("mcp__"):
                    kind = "web"
                elif name in ("Agent", "Task"):
                    kind = "subagent"
                elif name == "Bash" and NET.search(str(inp.get("command", ""))):
                    kind = "net_bash"
                elif name in ("Read", "Grep", "Glob"):
                    p = str(inp.get("file_path") or inp.get("path") or "")
                    if p and not p.startswith(work) and not p.startswith(str(Path.home() / ".agentstack" / "skills")) and p.startswith("/"):
                        kind = "outside_read"
                elif name not in LOCAL:
                    kind = "other_tool"
                if kind:
                    counts[kind] += 1
                    findings.append({"time": ts, "kind": kind, "tool": name, "input": json.dumps(inp, ensure_ascii=False)[:300]})
    print("  ".join(f"{k}={v}" for k, v in counts.items()))
    for x in findings:
        print(x["time"][:19], x["kind"], x["tool"], x["input"][:200])
    if a.json:
        Path(a.json).write_text(json.dumps({"counts": counts, "findings": findings}, ensure_ascii=False, indent=1))

main()
