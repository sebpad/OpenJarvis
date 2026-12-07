#!/usr/bin/env bash
# SessionStart hook: turns on the token-saving skills and loads compact project notes.
# Stdout becomes session context. Disable with TOKEN_SAVER=off.
[ "${TOKEN_SAVER:-on}" = "off" ] && exit 0
root="${CLAUDE_PROJECT_DIR:-$(pwd)}"
notes="$root/.claude/memory/NOTES.md"
max_lines=80

echo "Token-saver defaults for this project:"
echo "- Coding work: follow the ponytail skill (level full) — smallest complete change."
echo "- Replies: follow the caveman skill — terse, every fact kept. User can say \"normal mode\" to stop."
echo "- Tool output: follow the lean-context skill (bounded reads, no repeated sweeps)."
if command -v rtk >/dev/null 2>&1; then
  echo "- rtk is installed: shell output is compressed automatically by the PreToolUse hook."
fi

if [ -s "$notes" ]; then
  echo
  echo "Project notes (.claude/memory/NOTES.md, keep under $max_lines lines; update via the session-memory skill):"
  head -n "$max_lines" "$notes"
  total=$(wc -l < "$notes")
  [ "$total" -gt "$max_lines" ] && echo "[notes truncated: $total lines — prune them with the session-memory skill]"
fi
exit 0
