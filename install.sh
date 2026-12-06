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
[ -d "$HOME/.gemini/config/skills" ] && LINKS+=("$HOME/.gemini/config/skills/orrery-board|$REPO/skills/orrery-board")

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
exit "$status"
