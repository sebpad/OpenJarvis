#!/usr/bin/env bash
# PreToolUse hook: hands Bash commands to rtk (github.com/rtk-ai/rtk) for output compression.
# No-op when rtk is not installed, so sessions without it are unaffected.
if command -v rtk >/dev/null 2>&1 && [ "${TOKEN_SAVER:-on}" != "off" ]; then
  exec rtk hook claude
fi
cat >/dev/null
exit 0
