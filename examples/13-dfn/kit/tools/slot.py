#!/usr/bin/env python3
"""Run a command in this folder's single compute slot, on one thread.

    python3 tools/slot.py [--wait SECONDS] -- <command> [args ...]

Only one command at a time holds the slot (an flock under .locks/); others wait for it (default up to
600 s). Numeric libraries are limited to one thread. Every run is appended to results/runs.jsonl.
"""
import datetime, fcntl, json, os, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def main():
    args = sys.argv[1:]
    wait = 600.0
    if args[:1] == ["--wait"]:
        wait = float(args[1]); args = args[2:]
    if args[:1] == ["--"]:
        args = args[1:]
    if not args:
        sys.exit("usage: python3 tools/slot.py [--wait S] -- <command> ...")
    (ROOT / ".locks").mkdir(exist_ok=True); (ROOT / "results").mkdir(exist_ok=True)
    fd = os.open(ROOT / ".locks" / "compute", os.O_RDWR | os.O_CREAT, 0o644)
    t0 = time.time()
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); break
        except BlockingIOError:
            if time.time() - t0 > wait:
                sys.exit(f"BUSY: the compute slot was not free within {wait:.0f} s; try again")
            time.sleep(0.5)
    env = dict(os.environ)
    for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
        env[k] = "1"
    started = time.time()
    code = subprocess.call(args, env=env)
    with open(ROOT / "results" / "runs.jsonl", "a") as f:
        f.write(json.dumps({"time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                            "who": os.environ.get("AGENT_NAME", "unknown"), "command": " ".join(args)[:300],
                            "seconds": round(time.time() - started, 1), "exit": code}) + "\n")
    sys.exit(code)

if __name__ == "__main__":
    main()
