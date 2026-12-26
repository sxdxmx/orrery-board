#!/bin/bash
# Link orrery-board into place. Nothing under ~/.agentstack is touched: the command goes to ~/.local/bin and the
# skill to the personal skill folders of Claude Code, Codex and Antigravity. An existing file or folder that is not
# our own link is never replaced.
# Usage: ./install.sh [--dry-run] [--uninstall]
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DRY=false UNINSTALL=false
for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY=true ;;
        --uninstall) UNINSTALL=true ;;
        *) echo "usage: $0 [--dry-run] [--uninstall]" >&2; exit 2 ;;
    esac
done

LINKS=(
    "$HOME/.local/bin/orrery-board|$REPO/bin/orrery-board"
    "$HOME/.claude/skills/orrery-board|$REPO/skills/orrery-board"
    "$HOME/.codex/skills/orrery-board|$REPO/skills/orrery-board"
)
if [ -d "$HOME/.gemini/config/skills" ]; then
    LINKS+=("$HOME/.gemini/config/skills/orrery-board|$REPO/skills/orrery-board")
elif ! $UNINSTALL; then
    echo "Skipped the Antigravity skill because $HOME/.gemini/config/skills is absent. Run install.sh again once it exists."
fi

run() { if $DRY; then echo "DRY-RUN: $*"; else "$@"; fi; }
done_word() { if $DRY; then echo "would be $1"; else echo "$1"; fi; }

status=0
for pair in "${LINKS[@]}"; do
    link="${pair%%|*}" target="${pair#*|}"
    if $UNINSTALL; then
        if [ -L "$link" ] && [ "$(readlink "$link")" = "$target" ]; then
            run rm "$link"; echo "$(done_word removed) $link"
        elif [ -e "$link" ] || [ -L "$link" ]; then
            echo "left alone (not our link): $link" >&2
        fi
        continue
    fi
    if [ -L "$link" ] && [ "$(readlink "$link")" = "$target" ]; then
        echo "ok $link"
    elif [ -e "$link" ] || [ -L "$link" ]; then
        echo "refused: $link exists and is not our link; leave it or remove it yourself" >&2
        status=1
    else
        run mkdir -p "$(dirname "$link")"
        run ln -s "$target" "$link"
        echo "$(done_word linked) $link -> $target"
    fi
done
COPY="$HOME/Library/Application Support/orrery-board/autostart" AGENTS="$HOME/Library/LaunchAgents"
if $UNINSTALL; then
    # What runs by itself does not go through the links: it goes on until it is stopped, so say what is still there.
    left=()
    for path in "$AGENTS"/local.orrery-board.*.plist "$COPY"; do [ -e "$path" ] && left+=("$path"); done
    if [ "${#left[@]}" -gt 0 ]; then
        {
            echo "note: these are still there, and what they start still runs (they do not use the links):"
            printf '  %s\n' "${left[@]}"
            echo "a BoardWatcher first: end it as docs/boardwatcher.md says (its jobs, then retire); then the viewer and the"
            echo "copy: python3 \"$REPO/bin/orrery-board\" serve --no-autostart"
        } >&2
    fi
fi
# The viewer's autostart copy (serve --autostart) does not follow this checkout: say when it is another version.
if ! $UNINSTALL && [ -f "$COPY/bin/orrery-board" ]; then
    python3 - "$REPO" "$COPY" "$AGENTS/local.orrery-board.viewer.plist" <<'PY' || true
import hashlib, json, pathlib, sys
def fingerprint(root):  # as copy_fingerprint in bin/orrery-board
    digest, root = hashlib.sha256(), pathlib.Path(root)
    for name in sorted(path.relative_to(root).as_posix() for part in ("bin", "viewer", "skills")
                       for path in (root / part).rglob("*") if path.is_file()):
        if "__pycache__" in name or name.rsplit("/", 1)[-1].startswith("."):
            continue
        digest.update(name.encode("utf-8") + b"\0")
        try:
            digest.update((root / name).read_bytes())
        except OSError:
            digest.update(b"-")
    return digest.hexdigest()[:12]
here, copy = fingerprint(sys.argv[1]), fingerprint(sys.argv[2])  # its files, also for a copy made before meta.json
if copy != here:
    print("note: the autostart copy (%s) is not this checkout (%s): run orrery-board serve --autostart again, with the "
          "options it was set with%s" % (copy, here, "" if pathlib.Path(sys.argv[3]).exists() else
                                         "; the viewer does not start by itself here (a BoardWatcher runs from the copy), so "
                                         "run orrery-board serve --no-autostart after it: the copy stays"), file=sys.stderr)
PY
fi
if [ "$status" -eq 0 ] && ! $UNINSTALL && ! $DRY; then
    case ":$PATH:" in
        *":$HOME/.local/bin:"*) ;;
        *)
            echo 'To use orrery-board in this shell, run the following command.'
            echo 'export PATH="$HOME/.local/bin:$PATH"'
            echo 'Add the same line to your shell startup file for future sessions.'
            ;;
    esac
fi
exit "$status"
