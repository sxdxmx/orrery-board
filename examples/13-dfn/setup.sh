#!/bin/bash
# Prepare a work folder for the DFN demo: a lithium-ion cell simulator (Doyle–Fuller–Newman) built from a written
# specification, scored against a hidden reference. Copies the specification, the cell's parameters (LG M50,
# Chen et al. 2020), three example protocols and the tools (an output-form checker and a one-slot, one-thread
# compute wrapper); makes a Python environment with numpy, scipy and matplotlib only, using one thread; copies the
# brief for a team (swarm) or for a single agent (solo); and makes a first git commit.
# Usage: examples/13-dfn/setup.sh [folder] [swarm|solo]
#   folder  default ~/dfn; it must not exist yet
#   swarm   (default) the coordinator's brief and plan skeleton, for a board with six workers
#   solo    the brief for one agent working alone, without a board or sub-agents
# The reference answers are not part of this folder: the owner keeps them (README.md, "Score it").
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="${1:-$HOME/dfn}"
DIR="${DIR%/}"
MODE="${2:-swarm}"
case "$MODE" in swarm|solo) ;; *) echo "the second argument must be swarm or solo" >&2; exit 1 ;; esac
if [ -e "$DIR" ]; then
    echo "$DIR already exists: pick a new folder" >&2
    exit 1
fi
for tool in python3 git; do
    command -v "$tool" >/dev/null || { echo "missing: $tool" >&2; exit 1; }
done

mkdir -p "$DIR"
DIR="$(cd "$DIR" && pwd)"
cp -R "$HERE/kit/spec" "$HERE/kit/params" "$HERE/kit/protocols" "$HERE/kit/tools" "$DIR/"
mkdir -p "$DIR/deliverables" "$DIR/tests" "$DIR/results"

python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/python" -m pip install --quiet --upgrade pip
# The versions the author used (Python 3.9); a newer Python takes the newest that installs.
"$DIR/.venv/bin/python" -m pip install --quiet numpy==1.26.4 scipy==1.13.1 matplotlib==3.9.4 \
    || "$DIR/.venv/bin/python" -m pip install --quiet numpy scipy matplotlib
SITE="$("$DIR/.venv/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
cat > "$SITE/sitecustomize.py" <<'PY'
"""Keep numeric libraries to one thread each, and Matplotlib's cache in the work folder, where a sandboxed agent may write."""
import os
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(name, "1")
os.environ.setdefault("MPLCONFIGDIR", os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))), ".mplconfig"))
PY
"$DIR/.venv/bin/python" - "$DIR" <<'PY'
# The parameter file loads, and the cell starts at the expected open-circuit voltage.
import importlib.util, sys
spec = importlib.util.spec_from_file_location("p", sys.argv[1] + "/params/chen2020.py")
p = importlib.util.module_from_spec(spec); spec.loader.exec_module(p)
ocv = float(p.U_p(p.c_p_0 / p.c_p_max) - p.U_n(p.c_n_0 / p.c_n_max))
assert abs(ocv - 4.1809) < 1e-3, ocv
print(f"parameters OK: open-circuit voltage at the start {ocv:.4f} V")
PY

# The brief names ~/dfn; another folder takes its place there.
SHOWN="$DIR"
case "$DIR" in "$HOME"/*) SHOWN="~${DIR#"$HOME"}" ;; esac
BRIEF_SRC="$HERE/BRIEF.md"
[ "$MODE" = solo ] && BRIEF_SRC="$HERE/BRIEF_SOLO.md"
python3 - "$BRIEF_SRC" "$DIR/BRIEF.md" '~/dfn' "$SHOWN" <<'PY'
# A folder name with & or # in it stays as it is (a sed expression would read them).
import sys
source, target, old, new = sys.argv[1:]
with open(source, encoding="utf-8") as text:
    brief = text.read().replace(old, new)
with open(target, "w", encoding="utf-8") as out:
    out.write(brief)
PY
FIRST=(BRIEF.md .gitignore spec params protocols tools)
if [ "$MODE" = swarm ]; then
    cp "$HERE/plan.json" "$DIR/plan.json"
    FIRST+=(plan.json)
fi
printf '.venv/\n.mplconfig/\n.locks/\n__pycache__/\ntmp/\nout/\n' > "$DIR/.gitignore"
# A folder inside another git repository is committed there, naming only its own files: a second repository
# inside it would keep a connection that only starts agents within that repository from starting them here.
MESSAGE="Brief, specification, parameters, example protocols and tools for the DFN demo ($MODE)"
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

echo "ready: $SHOWN ($MODE)"
if [ "$MODE" = swarm ]; then
    echo "next: fill in <provider>, <model> and <harness> in $SHOWN/BRIEF.md, start the coordinator in $SHOWN,"
    echo "      and tell it: $SHOWN/BRIEF.md を読んで、そのとおりに進めてください。"
    echo "      Attach the BoardWatcher right after the coordinator starts the board (docs/boardwatcher.md)."
else
    echo "next: start one agent in $SHOWN (no sub-agents), and tell it: $SHOWN/BRIEF.md を読んで、そのとおりに進めてください。"
fi
