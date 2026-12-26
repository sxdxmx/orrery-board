#!/bin/bash
# Prepare a work folder for the tiny SQL database demo: a check for Rust (cargo), SQLite with STRICT tables and
# ffmpeg, a Python environment (NumPy, Matplotlib, Pillow, pytest) whose numeric libraries use one thread each,
# a cargo setting that builds and tests on one thread, the brief and the plan skeleton, and a first git commit.
# Usage: examples/09-tiny-sql/setup.sh [folder]   (default: ~/tiny-sql; the folder must not exist yet)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="${1:-$HOME/tiny-sql}"
DIR="${DIR%/}"
if [ -e "$DIR" ]; then
    echo "$DIR already exists: pick a new folder" >&2
    exit 1
fi
command -v cargo >/dev/null || echo "note: cargo was not found; the database is written in Rust (Homebrew: brew install rust, or rustup)" >&2
command -v sqlite3 >/dev/null || echo "note: the sqlite3 command was not found; the speed comparison needs it" >&2
command -v ffmpeg >/dev/null || echo "note: ffmpeg was not found; the movie needs it (with libx264; Homebrew: brew install ffmpeg)" >&2

mkdir -p "$DIR"
DIR="$(cd "$DIR" && pwd)"
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/python" -m pip install --quiet --upgrade pip
"$DIR/.venv/bin/python" -m pip install --quiet numpy matplotlib pillow pytest
SITE="$("$DIR/.venv/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
cat > "$SITE/sitecustomize.py" <<'PY'
"""Keep numeric libraries to one thread each, and Matplotlib's cache in the work folder, where a sandboxed agent may write."""
import os
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(name, "1")
os.environ.setdefault("MPLCONFIGDIR", os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))), ".mplconfig"))
PY
# The differential tests compare against SQLite's STRICT tables (SQLite 3.37 or later).
"$DIR/.venv/bin/python" - <<'PY' || echo "note: Python's sqlite3 has no STRICT tables (needs SQLite 3.37 or later); the differential tests need them" >&2
import sqlite3
sqlite3.connect(":memory:").execute("CREATE TABLE t (a INTEGER) STRICT")
PY

# Cargo builds with one job and runs tests on one thread.
mkdir -p "$DIR/.cargo"
printf '[build]\njobs = 1\n\n[env]\nRUST_TEST_THREADS = "1"\n' > "$DIR/.cargo/config.toml"

# The brief names ~/tiny-sql; another folder takes its place there.
SHOWN="$DIR"
case "$DIR" in "$HOME"/*) SHOWN="~${DIR#"$HOME"}" ;; esac
python3 - "$HERE/BRIEF.md" "$DIR/BRIEF.md" '~/tiny-sql' "$SHOWN" <<'PY'
# A folder name with & or # in it stays as it is (a sed expression would read them).
import sys
source, target, old, new = sys.argv[1:]
with open(source, encoding="utf-8") as text:
    brief = text.read().replace(old, new)
with open(target, "w", encoding="utf-8") as out:
    out.write(brief)
PY
cp "$HERE/plan.json" "$DIR/plan.json"
printf '.venv/\n__pycache__/\n.pytest_cache/\n.mplconfig/\n.cargo-home/\ntarget/\nout/\ntmp/\n' > "$DIR/.gitignore"
# A folder inside another git repository is committed there, naming only its own files: a second repository
# inside it would keep a connection that only starts agents within that repository from starting them here.
FIRST=(BRIEF.md plan.json .gitignore .cargo/config.toml)
MESSAGE="Brief and plan skeleton for the tiny SQL board demo"
TOP="$(git -C "$(dirname "$DIR")" rev-parse --show-toplevel 2>/dev/null || true)"
if [ -n "$TOP" ]; then
    if git -C "$DIR" add -- "${FIRST[@]}" && git -C "$DIR" commit -q -m "$MESSAGE" -- "${FIRST[@]}"; then
        echo "note: the folder is inside the git repository $TOP; the first commit went there" >&2
    else
        echo "note: no first git commit in $TOP (set git's user.name and user.email); the folder is ready all the same" >&2
    fi
elif git -C "$DIR" init -q && git -C "$DIR" add -- "${FIRST[@]}" && git -C "$DIR" commit -q -m "$MESSAGE"; then
    :
else
    echo "note: no first git commit (set git's user.name and user.email); the folder is ready all the same" >&2
fi

echo "ready: $SHOWN"
echo "next: fill in <provider>, <model> and <harness> in $SHOWN/BRIEF.md, start the coordinator in $SHOWN,"
echo "      and tell it: $SHOWN/BRIEF.md を読んで、そのとおりに進めてください。"
echo "      Attach the BoardWatcher right after the coordinator starts the board, with the coordinator alone;"
echo "      add the four members with 'watcher direct' once they are on the roster (docs/boardwatcher.md)."
