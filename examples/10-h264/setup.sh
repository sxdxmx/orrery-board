#!/bin/bash
# Prepare a work folder for the H.264 decoder demo: checks for Rust (cargo), ffmpeg with libx264 and its H.264
# decoder, ffprobe and pdftotext; the H.264 specification (Rec. ITU-T H.264 (06/2026), free from the ITU) as PDF
# and as text; the public conformance streams that FFmpeg's FATE collects (195 streams, about 140 MB, by rsync),
# checked against the md5 lists that come with them; a Python environment (NumPy, Matplotlib, Pillow, pytest) whose
# numeric libraries use one thread each; a cargo setting that builds and tests on one thread; the brief and the plan
# skeleton; and a first git commit.
# Usage: examples/10-h264/setup.sh [folder] [spec.pdf]
#   folder    default ~/h264; it must not exist yet
#   spec.pdf  a copy of the specification downloaded in a browser from https://www.itu.int/rec/T-REC-H.264,
#             for when the download here is refused
#   SKIP_CONFORMANCE=1 leaves out the conformance streams (the brief's rung C then has nothing to count).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="${1:-$HOME/h264}"
DIR="${DIR%/}"
SPEC_PDF="${2:-}"
SPEC_URL='https://www.itu.int/rec/dologin_pub.asp?lang=e&id=T-REC-H.264-202606-I!!PDF-E&type=items'
CONF_URL='rsync://fate-suite.ffmpeg.org/fate-suite/h264-conformance/'
if [ -e "$DIR" ]; then
    echo "$DIR already exists: pick a new folder" >&2
    exit 1
fi
if [ -n "$SPEC_PDF" ] && [ ! -f "$SPEC_PDF" ]; then
    echo "$SPEC_PDF is not a file" >&2
    exit 1
fi
missing=0
for tool in cargo ffmpeg ffprobe pdftotext python3 curl; do
    command -v "$tool" >/dev/null || { echo "missing: $tool" >&2; missing=1; }
done
if [ "$missing" = 1 ]; then
    echo "install them first (Homebrew: brew install rust ffmpeg poppler)" >&2
    exit 1
fi
# The test streams are made with x264, and the answers come from ffmpeg's own H.264 decoder.
# (The lists are read whole first: grep -q stops early, and pipefail would count ffmpeg's broken pipe as a failure.)
ENCODERS="$(ffmpeg -hide_banner -encoders 2>/dev/null || true)"
DECODERS="$(ffmpeg -hide_banner -decoders 2>/dev/null || true)"
grep -q ' libx264 ' <<<"$ENCODERS" || { echo "this ffmpeg has no libx264 encoder; the test streams need it" >&2; exit 1; }
grep -q ' h264 ' <<<"$DECODERS" || { echo "this ffmpeg has no H.264 decoder; the answers need it" >&2; exit 1; }
if [ "${SKIP_CONFORMANCE:-0}" != 1 ] && ! command -v rsync >/dev/null; then
    echo "note: rsync was not found; the conformance streams are left out" >&2
fi

mkdir -p "$DIR"
DIR="$(cd "$DIR" && pwd)"

# The specification comes first: without it there is nothing to build from. It stays out of git (it is the ITU's).
mkdir -p "$DIR/spec"
if [ -n "$SPEC_PDF" ]; then
    cp "$SPEC_PDF" "$DIR/spec/h264.pdf"
else
    curl -fsSL --retry 2 --max-time 600 -H 'Accept: application/pdf,*/*;q=0.8' -o "$DIR/spec/h264.pdf" "$SPEC_URL" || true
fi
if [ "$(head -c 5 "$DIR/spec/h264.pdf" 2>/dev/null || true)" != "%PDF-" ]; then
    rm -rf "$DIR"
    echo "could not get the specification. Download Recommendation ITU-T H.264 (06/2026) as PDF from" >&2
    echo "https://www.itu.int/rec/T-REC-H.264 in a browser, then run: $0 <new folder> <that PDF>" >&2
    exit 1
fi
pdftotext -layout "$DIR/spec/h264.pdf" "$DIR/spec/h264.txt"

# The conformance streams (ITU-T H.264.1, as FFmpeg's FATE collects them); each folder has an md5 list of its files.
if [ "${SKIP_CONFORMANCE:-0}" != 1 ] && command -v rsync >/dev/null; then
    if rsync -rlt --timeout=120 "$CONF_URL" "$DIR/conformance/"; then
        python3 - "$DIR/conformance" <<'PY' || echo "note: some conformance streams do not match their md5 list" >&2
import hashlib, pathlib, sys
root = pathlib.Path(sys.argv[1])
checked = bad = 0
for listing in sorted(root.rglob("md5sum")):
    for line in listing.read_text().splitlines():
        if not line.strip():
            continue
        digest, name = line.split(None, 1)
        path = listing.parent / name.strip()
        checked += 1
        if not path.is_file() or hashlib.md5(path.read_bytes()).hexdigest() != digest:
            bad += 1
            print("does not match md5sum:", path.relative_to(root), file=sys.stderr)
streams = [p for p in root.rglob("*") if p.is_file() and p.name != "md5sum"]
print(f"conformance: {len(streams)} streams; {checked} checked against md5sum, {bad} bad")
sys.exit(1 if bad else 0)
PY
    else
        echo "note: could not fetch the conformance streams; later: rsync -rlt $CONF_URL $DIR/conformance/" >&2
    fi
fi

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

# Cargo builds with one job and runs tests on one thread.
mkdir -p "$DIR/.cargo"
printf '[build]\njobs = 1\n\n[env]\nRUST_TEST_THREADS = "1"\n' > "$DIR/.cargo/config.toml"

# The brief names ~/h264; another folder takes its place there.
SHOWN="$DIR"
case "$DIR" in "$HOME"/*) SHOWN="~${DIR#"$HOME"}" ;; esac
python3 - "$HERE/BRIEF.md" "$DIR/BRIEF.md" '~/h264' "$SHOWN" <<'PY'
# A folder name with & or # in it stays as it is (a sed expression would read them).
import sys
source, target, old, new = sys.argv[1:]
with open(source, encoding="utf-8") as text:
    brief = text.read().replace(old, new)
with open(target, "w", encoding="utf-8") as out:
    out.write(brief)
PY
cp "$HERE/plan.json" "$DIR/plan.json"
printf '.venv/\n__pycache__/\n.pytest_cache/\n.mplconfig/\n.cargo-home/\ntarget/\nout/\ntmp/\nspec/\nconformance/\nstreams/\n*.yuv\n' > "$DIR/.gitignore"
# A folder inside another git repository is committed there, naming only its own files: a second repository
# inside it would keep a connection that only starts agents within that repository from starting them here.
FIRST=(BRIEF.md plan.json .gitignore .cargo/config.toml)
MESSAGE="Brief and plan skeleton for the H.264 decoder board demo"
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

echo "ready: $SHOWN ($(pdfinfo "$DIR/spec/h264.pdf" 2>/dev/null | awk '/^Pages:/ {print $2 " pages of specification"}'))"
echo "next: fill in <provider>, <model> and <harness> in $SHOWN/BRIEF.md, start the coordinator in $SHOWN,"
echo "      and tell it: $SHOWN/BRIEF.md を読んで、そのとおりに進めてください。"
echo "      Attach the BoardWatcher right after the coordinator starts the board, with the coordinator alone;"
echo "      add the five members with 'watcher direct' once they are on the roster (docs/boardwatcher.md)."
