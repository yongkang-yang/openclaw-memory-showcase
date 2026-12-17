#!/usr/bin/env bash
# Keep USER.md, MEMORY.md and AGENTS.md identical across all agent workspaces.
# The newest copy (shared master or any workspace) wins and is propagated
# as a regular file: OpenClaw refuses symlinked bootstrap files.
set -euo pipefail

BASE=${OPENCLAW_HOME:-$HOME/.openclaw}
SHARED=$BASE/shared
WORKSPACES=("$BASE/workspace" "$BASE/workspace-sameen" "$BASE/workspace-harold" "$BASE/workspace-reese" "$BASE/workspace-fusco")
FILES=(USER.md MEMORY.md AGENTS.md)
LOG=$SHARED/sync.log

for name in "${FILES[@]}"; do
  copies=("$SHARED/$name")
  for ws in "${WORKSPACES[@]}"; do copies+=("$ws/$name"); done

  newest=""
  for f in "${copies[@]}"; do
    [[ -f $f && ! -L $f ]] || continue
    if [[ -z $newest || $f -nt $newest ]]; then newest=$f; fi
  done
  [[ -n $newest ]] || continue

  for f in "${copies[@]}"; do
    [[ $f == "$newest" ]] && continue
    if [[ -L $f ]] || ! cmp -s "$newest" "$f"; then
      tmp=$(mktemp "$(dirname "$f")/.$name.sync.XXXXXX")
      cp -p "$newest" "$tmp"
      chmod 600 "$tmp"
      mv -f "$tmp" "$f"
      echo "$(date -Is) $name: $newest -> $f" >> "$LOG"
    fi
  done
done

# Mirror each bot's SOUL.md, IDENTITY.md and daily logs (memory/*.md) into the git repo
# (read-only copies; edit the workspace files). DREAMS.md and dreaming/ are not mirrored (auto-generated, may hold coordinates).
declare -A BOT=([workspace]=root [workspace-sameen]=sameen [workspace-harold]=harold [workspace-reese]=reese [workspace-fusco]=fusco)
for ws in "${WORKSPACES[@]}"; do
  dest=$SHARED/agents/${BOT[$(basename "$ws")]}
  mkdir -p "$dest"
  if [[ -d $ws/memory ]]; then
    rsync -a --delete --include='*.md' --exclude='*' "$ws/memory/" "$dest/memory/"
  fi
  for name in SOUL.md IDENTITY.md; do
    if [[ -f $ws/$name ]] && ! cmp -s "$ws/$name" "$dest/$name"; then
      cp -p "$ws/$name" "$dest/$name"
    fi
  done
done

# 导出定时任务定义（作品集版未收录这个小脚本）
[[ -x "$SHARED/bin/export-automations" ]] && "$SHARED/bin/export-automations"

# Automation scripts. Backups and caches stay out of Git.
rsync -a --delete --exclude='*.bak*' --exclude='*.before*' --exclude='__pycache__/' --exclude='*.pyc' --exclude='*.lock' --exclude='*.tmp' --exclude='*.log' \
  "$BASE/scripts/" "$SHARED/scripts/"

# Safety net: commit and push whatever a bot edited but forgot to commit.
[[ ${1:-} == --no-commit ]] || "$SHARED/bin/memory-commit" auto "未署名改动" --quiet
