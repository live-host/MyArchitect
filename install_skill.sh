#!/usr/bin/env bash
# install_skill.sh — link this repository into the OpenCode skills directory.
#
# Result:
#   ${XDG_CONFIG_HOME:-$HOME/.config}/opencode/skills/my-architect -> <repo root>
#
# The skill is discovered because the linked directory contains SKILL.md.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/opencode"
SKILLS_DIR="$CONFIG_DIR/skills"
TARGET="$SKILLS_DIR/my-architect"

if [[ ! -f "$REPO_DIR/SKILL.md" ]]; then
  echo "error: SKILL.md not found in $REPO_DIR" >&2
  exit 1
fi

mkdir -p "$SKILLS_DIR"

# Never clobber a real directory; only replace an existing symlink.
if [[ -e "$TARGET" && ! -L "$TARGET" ]]; then
  echo "error: $TARGET exists and is not a symlink; refusing to overwrite" >&2
  exit 1
fi

ln -sfn "$REPO_DIR" "$TARGET"

echo "Linked skill:"
echo "  $TARGET -> $REPO_DIR"
echo "  entrypoint: $TARGET/SKILL.md"
echo
echo "Verify with: opencode --version && ls -l \"$TARGET\""
