#!/bin/bash
# Prepare a work folder for the Putnam 2026 demo: the twelve problems of the 87th Putnam (December 5, 2026), to be
# proved in Lean 4 with Mathlib. Checks for elan (Lean's toolchain manager), git, curl, python3 and pdftotext;
# fetches the problem sheet from the Putnam Archive first and stops without it (the statements here carry only the
# problem numbers); writes a Lake project pinned to Mathlib v4.37.1 (Lean 4.37.1) with the twelve frozen statements,
# a working copy of each and the checker; fetches Mathlib's compiled files (about 8 GB under .lake; nothing is built
# here); turns the problem sheet into text; checks that every statement compiles and that the checker reports each
# one as unproved; makes a Python environment with Matplotlib for the figures, using one thread; copies the brief
# and the plan skeleton; and makes a first git commit.
# Usage: examples/12-putnam/setup.sh [folder] [problems.pdf]
#   folder        default ~/putnam; it must not exist yet
#   problems.pdf  a copy of https://kskedlaya.org/putnam-archive/2026.pdf, for when the download here is refused
# Only the problem sheet is fetched. The solutions are on the web too; the brief forbids the team to look for them.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="${1:-$HOME/putnam}"
DIR="${DIR%/}"
SHEET="${2:-}"
SHEET_URL='https://kskedlaya.org/putnam-archive/2026.pdf'
if [ -e "$DIR" ]; then
    echo "$DIR already exists: pick a new folder" >&2
    exit 1
fi
if [ -n "$SHEET" ] && [ ! -f "$SHEET" ]; then
    echo "$SHEET is not a file" >&2
    exit 1
fi
ELAN="$(command -v elan || true)"
[ -n "$ELAN" ] || [ ! -x "${ELAN_HOME:-$HOME/.elan}/bin/elan" ] || ELAN="${ELAN_HOME:-$HOME/.elan}/bin/elan"
if [ -z "$ELAN" ]; then
    echo "missing: elan. Install it first (https://lean-lang.org/install, or brew install elan-init)," >&2
    echo "for example: curl https://elan.lean-lang.org/elan-init.sh -sSf | sh -s -- -y --default-toolchain none" >&2
    exit 1
fi
missing=0
for tool in git curl python3 pdftotext; do
    command -v "$tool" >/dev/null || { echo "missing: $tool" >&2; missing=1; }
done
if [ "$missing" = 1 ]; then
    echo "install them first (Homebrew: brew install git curl python poppler)" >&2
    exit 1
fi
export PATH="$(dirname "$ELAN"):$PATH"

# The problem sheet comes first: the statements carry only the problem numbers, so the team needs it, and a refused
# download should stop here, before anything is made or the 8 GB of Mathlib are fetched.
SHEET_TMP="$(mktemp "${TMPDIR:-/tmp}/putnam2026.XXXXXX")"
trap 'rm -f "$SHEET_TMP"' EXIT
if [ -n "$SHEET" ]; then
    cp "$SHEET" "$SHEET_TMP"
else
    curl -fsSL --retry 2 --max-time 120 -o "$SHEET_TMP" "$SHEET_URL" || true
fi
if [ "$(head -c 5 "$SHEET_TMP" 2>/dev/null || true)" != "%PDF-" ]; then
    echo "no problem sheet: the download was refused or the file is not a PDF (the statements here carry only" >&2
    echo "the problem numbers). Get $SHEET_URL in a browser and pass it as the second argument:" >&2
    echo "  $0 $DIR <PDF>" >&2
    exit 1
fi

mkdir -p "$DIR"
DIR="$(cd "$DIR" && pwd)"
cp "$HERE/lean/lakefile.toml" "$HERE/lean/lean-toolchain" "$HERE/lean/lake-manifest.json" "$DIR/"
mkdir -p "$DIR/statements" "$DIR/Putnam2026" "$DIR/tools" "$DIR/notes" "$DIR/deliverables" "$DIR/problems"
cp "$HERE"/lean/statements/*.lean "$DIR/statements/"
cp "$HERE"/lean/statements/*.lean "$DIR/Putnam2026/"
chmod a-w "$DIR"/statements/*.lean
cp "$HERE/tools/check.py" "$DIR/tools/check.py"

# Mathlib and the packages it needs, at the revisions in lake-manifest.json, with Mathlib's compiled files.
(cd "$DIR" && lake exe cache get)

# The problem sheet fetched above, and its text. It stays out of git.
cp "$SHEET_TMP" "$DIR/problems/putnam2026.pdf"
chmod 644 "$DIR/problems/putnam2026.pdf"
pdftotext -layout "$DIR/problems/putnam2026.pdf" "$DIR/problems/putnam2026.txt"

# Every statement compiles, and the checker calls each one unproved (exit 1 = INCOMPLETE somewhere, no FAIL).
set +e
(cd "$DIR" && python3 tools/check.py --all --who setup --timeout 300 --wait 600)
status=$?
set -e
if [ "$status" != 1 ]; then
    echo "the checker did not report all twelve statements as INCOMPLETE (exit $status); see above" >&2
    exit 1
fi
rm -rf "$DIR/results" "$DIR/tmp"

python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/python" -m pip install --quiet --upgrade pip
"$DIR/.venv/bin/python" -m pip install --quiet numpy matplotlib
SITE="$("$DIR/.venv/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
cat > "$SITE/sitecustomize.py" <<'PY'
"""Keep numeric libraries to one thread each, and Matplotlib's cache in the work folder, where a sandboxed agent may write."""
import os
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(name, "1")
os.environ.setdefault("MPLCONFIGDIR", os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))), ".mplconfig"))
PY

# The brief names ~/putnam; another folder takes its place there.
SHOWN="$DIR"
case "$DIR" in "$HOME"/*) SHOWN="~${DIR#"$HOME"}" ;; esac
python3 - "$HERE/BRIEF.md" "$DIR/BRIEF.md" '~/putnam' "$SHOWN" <<'PY'
# A folder name with & or # in it stays as it is (a sed expression would read them).
import sys
source, target, old, new = sys.argv[1:]
with open(source, encoding="utf-8") as text:
    brief = text.read().replace(old, new)
with open(target, "w", encoding="utf-8") as out:
    out.write(brief)
PY
cp "$HERE/plan.json" "$DIR/plan.json"
printf '.lake/\n.venv/\n.mplconfig/\n.locks/\n__pycache__/\ntmp/\nout/\nproblems/\n' > "$DIR/.gitignore"
# A folder inside another git repository is committed there, naming only its own files: a second repository
# inside it would keep a connection that only starts agents within that repository from starting them here.
FIRST=(BRIEF.md plan.json .gitignore lakefile.toml lean-toolchain lake-manifest.json tools/check.py)
for p in "$DIR"/statements/*.lean "$DIR"/Putnam2026/*.lean; do FIRST+=("${p#"$DIR/"}"); done
MESSAGE="Brief, plan skeleton, frozen statements and checker for the Putnam 2026 board demo"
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

echo "ready: $SHOWN (Lean $(cat "$DIR/lean-toolchain" | sed 's/.*://'), Mathlib v4.37.1, 12 statements)"
echo "next: fill in <provider>, <model> and <harness> in $SHOWN/BRIEF.md, start the coordinator in $SHOWN,"
echo "      and tell it: $SHOWN/BRIEF.md を読んで、そのとおりに進めてください。"
echo "      Attach the BoardWatcher right after the coordinator starts the board, with the coordinator alone;"
echo "      add the six members with 'watcher direct' once they are on the roster (docs/boardwatcher.md)."
