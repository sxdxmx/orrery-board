#!/bin/bash
# Prepare a work folder for the RISC-V emulator and mini OS demo: a Python environment (NumPy, Matplotlib, Pillow,
# pytest) whose numeric libraries use one thread each, a check for the guest toolchain (LLVM with the RISC-V target
# and lld), the brief and the plan skeleton, and a first git commit.
# Usage: examples/07-riscv/setup.sh [folder]   (default: ~/riscv-os; the folder must not exist yet)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="${1:-$HOME/riscv-os}"
DIR="${DIR%/}"
if [ -e "$DIR" ]; then
    echo "$DIR already exists: pick a new folder" >&2
    exit 1
fi
command -v ffmpeg >/dev/null || echo "note: ffmpeg was not found; the movie needs it (with libx264; Homebrew: brew install ffmpeg)" >&2
LLVM=/opt/homebrew/opt/llvm/bin
if ! "$LLVM/clang" -print-targets 2>/dev/null | grep -q riscv32; then
    echo "note: no clang with the RISC-V target at $LLVM; the guest OS and apps need it (Homebrew: brew install llvm lld)." >&2
    echo "      Apple's clang builds the emulator, but has no RISC-V target." >&2
fi
command -v ld.lld >/dev/null || [ -x /opt/homebrew/bin/ld.lld ] || echo "note: ld.lld was not found (Homebrew: brew install lld)" >&2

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

# The brief names ~/riscv-os; another folder takes its place there.
SHOWN="$DIR"
case "$DIR" in "$HOME"/*) SHOWN="~${DIR#"$HOME"}" ;; esac
python3 - "$HERE/BRIEF.md" "$DIR/BRIEF.md" '~/riscv-os' "$SHOWN" <<'PY'
# A folder name with & or # in it stays as it is (a sed expression would read them).
import sys
source, target, old, new = sys.argv[1:]
with open(source, encoding="utf-8") as text:
    brief = text.read().replace(old, new)
with open(target, "w", encoding="utf-8") as out:
    out.write(brief)
PY
cp "$HERE/plan.json" "$DIR/plan.json"
printf '.venv/\n__pycache__/\n.pytest_cache/\n.mplconfig/\nout/\ntmp/\nbuild/\n*.o\n*.elf\n*.bin\n' > "$DIR/.gitignore"
if git -C "$DIR" init -q && git -C "$DIR" add BRIEF.md plan.json .gitignore \
        && git -C "$DIR" commit -q -m "Brief and plan skeleton for the RISC-V board demo"; then
    :
else
    echo "note: no first git commit (set git's user.name and user.email); the folder is ready all the same" >&2
fi

echo "ready: $SHOWN"
echo "next: fill in <provider>, <model> and <harness> in $SHOWN/BRIEF.md, start the coordinator in $SHOWN,"
echo "      and tell it: $SHOWN/BRIEF.md を読んで、そのとおりに進めてください。"
