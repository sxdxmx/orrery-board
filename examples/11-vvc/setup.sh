#!/bin/bash
# Prepare a work folder for the H.266/VVC decoder demo: checks for Rust (cargo), ffmpeg with its VVC decoder,
# ffprobe, vvenc (vvencFFapp), vvdec (vvdecapp) and pdftotext; the H.266 specification (Rec. ITU-T H.266 (V4)
# (01/2026), free from the ITU) as PDF and as text; JVET's VVC conformance bitstreams (draft 6, 282 archives, about
# 300 MB), each checked against the md5 of its bitstream; a Python environment (NumPy, Matplotlib, Pillow, pytest)
# whose numeric libraries use one thread each; a cargo setting that builds and tests on one thread; the brief and
# the plan skeleton; and a first git commit.
# Usage: examples/11-vvc/setup.sh [folder] [spec.pdf]
#   folder    default ~/vvc; it must not exist yet
#   spec.pdf  a copy of the specification downloaded in a browser from https://www.itu.int/rec/T-REC-H.266,
#             for when the download here is refused
#   SKIP_CONFORMANCE=1 leaves out the conformance bitstreams (the brief's rung C then has nothing to count).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="${1:-$HOME/vvc}"
DIR="${DIR%/}"
SPEC_PDF="${2:-}"
SPEC_URL='https://www.itu.int/rec/dologin_pub.asp?lang=e&id=T-REC-H.266-202601-I!!PDF-E&type=items'
CONF_URL='https://www.itu.int/wftp3/av-arch/jvet-site/bitstream_exchange/VVC/draft_conformance/draft6/'
if [ -e "$DIR" ]; then
    echo "$DIR already exists: pick a new folder" >&2
    exit 1
fi
if [ -n "$SPEC_PDF" ] && [ ! -f "$SPEC_PDF" ]; then
    echo "$SPEC_PDF is not a file" >&2
    exit 1
fi
missing=0
for tool in cargo ffmpeg ffprobe vvencFFapp vvdecapp pdftotext python3 curl; do
    command -v "$tool" >/dev/null || { echo "missing: $tool" >&2; missing=1; }
done
if [ "$missing" = 1 ]; then
    echo "install them first (Homebrew: brew install rust ffmpeg vvenc vvdec poppler)" >&2
    exit 1
fi
# The answers come from ffmpeg's own VVC decoder; vvdec checks them. (The list is read whole first: grep -q stops
# early, and pipefail would count ffmpeg's broken pipe as a failure.)
DECODERS="$(ffmpeg -hide_banner -decoders 2>/dev/null || true)"
grep -q ' vvc ' <<<"$DECODERS" || { echo "this ffmpeg has no VVC decoder; the answers need it" >&2; exit 1; }

mkdir -p "$DIR"
DIR="$(cd "$DIR" && pwd)"

# The specification comes first: without it there is nothing to build from. It stays out of git (it is the ITU's).
mkdir -p "$DIR/spec"
if [ -n "$SPEC_PDF" ]; then
    cp "$SPEC_PDF" "$DIR/spec/h266.pdf"
else
    curl -fsSL --retry 2 --max-time 600 -H 'Accept: application/pdf,*/*;q=0.8' -o "$DIR/spec/h266.pdf" "$SPEC_URL" || true
fi
if [ "$(head -c 5 "$DIR/spec/h266.pdf" 2>/dev/null || true)" != "%PDF-" ]; then
    rm -rf "$DIR"
    echo "could not get the specification. Download Recommendation ITU-T H.266 (V4) (01/2026) as PDF from" >&2
    echo "https://www.itu.int/rec/T-REC-H.266 in a browser, then run: $0 <new folder> <that PDF>" >&2
    exit 1
fi
pdftotext -layout "$DIR/spec/h266.pdf" "$DIR/spec/h266.txt"

# The conformance bitstreams: one archive per bitstream, unpacked into its own folder, one at a time.
if [ "${SKIP_CONFORMANCE:-0}" != 1 ]; then
    python3 - "$CONF_URL" "$DIR/conformance" <<'PY' || echo "note: some conformance bitstreams are missing or do not match their md5" >&2
import hashlib, io, pathlib, re, sys, time, urllib.request, zipfile
base, root = sys.argv[1], pathlib.Path(sys.argv[2])
root.mkdir(parents=True, exist_ok=True)
def get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=300) as r:
                return r.read()
        except Exception as e:
            if i == tries - 1:
                raise
            time.sleep(5 * (i + 1))
listing = get(base).decode("latin-1")
names = sorted(set(re.findall(r'HREF="[^"]*/([^"/]+\.zip)"', listing, re.I)))
ok = bad = failed = 0
for name in names:
    folder = root / name[:-4]
    try:
        data = get(base + name)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            folder.mkdir(exist_ok=True)
            for info in z.infolist():
                if info.is_dir():
                    continue
                leaf = pathlib.PurePosixPath(info.filename).name   # flatten, and never write outside the folder
                if not leaf or leaf.startswith("."):
                    continue
                (folder / leaf).write_bytes(z.read(info))
    except Exception as e:
        failed += 1
        print("could not fetch or unpack:", name, e, file=sys.stderr)
        continue
    bits = [p for p in folder.iterdir() if p.suffix.lower() in (".bit", ".bin", ".vvc", ".266")]
    sums = [p for p in folder.iterdir() if p.name.lower().endswith(".md5") and not p.name.lower().endswith(".yuv.md5")]
    if len(bits) == 1 and sums:
        want = re.search(r"[0-9a-fA-F]{32}", sums[0].read_text(errors="replace"))
        if want and hashlib.md5(bits[0].read_bytes()).hexdigest() == want.group(0).lower():
            ok += 1
        else:
            bad += 1
            print("does not match its md5:", name, file=sys.stderr)
    else:
        print("note: no single bitstream with an md5 in", name, file=sys.stderr)
print(f"conformance: {len(names)} archives; {ok} bitstreams match their md5, {bad} do not, {failed} not fetched")
sys.exit(1 if (bad or failed) else 0)
PY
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

# The brief names ~/vvc; another folder takes its place there.
SHOWN="$DIR"
case "$DIR" in "$HOME"/*) SHOWN="~${DIR#"$HOME"}" ;; esac
python3 - "$HERE/BRIEF.md" "$DIR/BRIEF.md" '~/vvc' "$SHOWN" <<'PY'
# A folder name with & or # in it stays as it is (a sed expression would read them).
import sys
source, target, old, new = sys.argv[1:]
with open(source, encoding="utf-8") as text:
    brief = text.read().replace(old, new)
with open(target, "w", encoding="utf-8") as out:
    out.write(brief)
PY
cp "$HERE/plan.json" "$DIR/plan.json"
printf '.venv/\n__pycache__/\n.pytest_cache/\n.mplconfig/\n.cargo-home/\ntarget/\nout/\ntmp/\nspec/\nconformance/\nstreams/\n*.yuv\n*.266\n' > "$DIR/.gitignore"
# A folder inside another git repository is committed there, naming only its own files: a second repository
# inside it would keep a connection that only starts agents within that repository from starting them here.
FIRST=(BRIEF.md plan.json .gitignore .cargo/config.toml)
MESSAGE="Brief and plan skeleton for the VVC decoder board demo"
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

echo "ready: $SHOWN ($(pdfinfo "$DIR/spec/h266.pdf" 2>/dev/null | awk '/^Pages:/ {print $2 " pages of specification"}'))"
echo "next: fill in <provider>, <model> and <harness> in $SHOWN/BRIEF.md, start the coordinator in $SHOWN,"
echo "      and tell it: $SHOWN/BRIEF.md を読んで、そのとおりに進めてください。"
echo "      Attach the BoardWatcher right after the coordinator starts the board, with the coordinator alone;"
echo "      add the six members with 'watcher direct' once they are on the roster (docs/boardwatcher.md)."
