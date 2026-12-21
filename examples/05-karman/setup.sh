#!/bin/bash
# Prepare a work folder for the Kármán vortex street demo: a Python environment whose numeric libraries use one thread each,
# the brief and the plan skeleton, and a first git commit.
# Usage: examples/05-karman/setup.sh [folder]   (default: ~/karman-vortex; the folder must not exist yet)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="${1:-$HOME/karman-vortex}"
DIR="${DIR%/}"
if [ -e "$DIR" ]; then
    echo "$DIR already exists: pick a new folder" >&2
    exit 1
fi
command -v ffmpeg >/dev/null || echo "note: ffmpeg was not found; the movie needs it (with libx264; Homebrew: brew install ffmpeg)" >&2

mkdir -p "$DIR"
DIR="$(cd "$DIR" && pwd)"
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/python" -m pip install --quiet --upgrade pip
"$DIR/.venv/bin/python" -m pip install --quiet numpy scipy matplotlib pillow pytest
SITE="$("$DIR/.venv/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
cat > "$SITE/sitecustomize.py" <<'PY'
"""Keep numeric libraries to one thread each: the demo's CPU budget is two processes."""
import os
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(name, "1")
PY

# The brief names ~/karman-vortex; another folder takes its place there.
SHOWN="$DIR"
case "$DIR" in "$HOME"/*) SHOWN="~${DIR#"$HOME"}" ;; esac
python3 - "$HERE/BRIEF.md" "$DIR/BRIEF.md" '~/karman-vortex' "$SHOWN" <<'PY'
# A folder name with & or # in it stays as it is (a sed expression would read them).
import sys
source, target, old, new = sys.argv[1:]
with open(source, encoding="utf-8") as text:
    brief = text.read().replace(old, new)
with open(target, "w", encoding="utf-8") as out:
    out.write(brief)
PY
cp "$HERE/plan.json" "$DIR/plan.json"
printf '.venv/\n__pycache__/\n.pytest_cache/\nout/\n' > "$DIR/.gitignore"
if git -C "$DIR" init -q && git -C "$DIR" add BRIEF.md plan.json .gitignore \
        && git -C "$DIR" commit -q -m "Brief and plan skeleton for the Kármán vortex street board demo"; then
    :
else
    echo "note: no first git commit (set git's user.name and user.email); the folder is ready all the same" >&2
fi

echo "ready: $SHOWN"
echo "next: fill in <provider>, <model> and <harness> in $SHOWN/BRIEF.md, start the coordinator in $SHOWN,"
echo "      and tell it: $SHOWN/BRIEF.md を読んで、そのとおりに進めてください。"
