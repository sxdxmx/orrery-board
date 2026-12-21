#!/bin/bash
# Prepare a work folder for the tourbillon watch demo: a Python environment (NumPy, SciPy, Matplotlib, Pillow,
# pytest) whose numeric libraries use one thread each, a check for Blender and ffmpeg, the brief and the plan
# skeleton, and a first git commit. REVISION_1.md is handed over later, after the first [done] (see README.md).
# Usage: examples/08-tourbillon/setup.sh [folder]   (default: ~/tourbillon-watch; the folder must not exist yet)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="${1:-$HOME/tourbillon-watch}"
DIR="${DIR%/}"
if [ -e "$DIR" ]; then
    echo "$DIR already exists: pick a new folder" >&2
    exit 1
fi
command -v ffmpeg >/dev/null || echo "note: ffmpeg was not found; the movie needs it (with libx264 and aac; Homebrew: brew install ffmpeg)" >&2
if ! command -v blender >/dev/null && [ ! -x /Applications/Blender.app/Contents/MacOS/Blender ]; then
    echo "note: Blender was not found; the meshes and the renders need it (Homebrew: brew install --cask blender)" >&2
fi

mkdir -p "$DIR"
DIR="$(cd "$DIR" && pwd)"
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/python" -m pip install --quiet --upgrade pip
"$DIR/.venv/bin/python" -m pip install --quiet numpy scipy matplotlib pillow pytest
SITE="$("$DIR/.venv/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
cat > "$SITE/sitecustomize.py" <<'PY'
"""Keep numeric libraries to one thread each, and Matplotlib's cache in the work folder, where a sandboxed agent may write."""
import os
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(name, "1")
os.environ.setdefault("MPLCONFIGDIR", os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))), ".mplconfig"))
PY

# The brief names ~/tourbillon-watch; another folder takes its place there.
SHOWN="$DIR"
case "$DIR" in "$HOME"/*) SHOWN="~${DIR#"$HOME"}" ;; esac
python3 - "$HERE/BRIEF.md" "$DIR/BRIEF.md" '~/tourbillon-watch' "$SHOWN" <<'PY'
# A folder name with & or # in it stays as it is (a sed expression would read them).
import sys
source, target, old, new = sys.argv[1:]
with open(source, encoding="utf-8") as text:
    brief = text.read().replace(old, new)
with open(target, "w", encoding="utf-8") as out:
    out.write(brief)
PY
cp "$HERE/plan.json" "$DIR/plan.json"
printf '.venv/\n__pycache__/\n.pytest_cache/\n.mplconfig/\nout/\ntmp/\n*.blend1\n' > "$DIR/.gitignore"
if git -C "$DIR" init -q && git -C "$DIR" add BRIEF.md plan.json .gitignore \
        && git -C "$DIR" commit -q -m "Brief and plan skeleton for the tourbillon board demo"; then
    :
else
    echo "note: no first git commit (set git's user.name and user.email); the folder is ready all the same" >&2
fi

echo "ready: $SHOWN"
echo "next: fill in <provider>, <model> and <harness> in $SHOWN/BRIEF.md, start the coordinator in $SHOWN,"
echo "      and tell it: $SHOWN/BRIEF.md を読んで、そのとおりに進めてください。"
