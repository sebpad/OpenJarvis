---
name: lean-context
description: >
  Keep tool output and file reads small so the context window holds signal, not noise.
  Use on every task that runs shell commands, reads files or searches code, and when the
  user asks to "save tokens", "use less context" or "be efficient". Complements rtk
  (automatic shell-output compression) and works without it.
---

# Lean context

Every byte a tool returns is re-read on every later turn. Ask for the answer, not the dump.

## Reading code

- Search before reading: `grep -n`/Grep with a specific pattern, then read only the line
  range you need (`offset`/`limit`, or `sed -n 120,180p`).
- Do not re-read a file you already read this session unless it changed.
- For "where is X wired" questions, one targeted search beats opening five files. Use
  `git ls-files | grep <part>` to find files by name.
- Large data (logs, JSON, CSV, HTML, PDFs): never paste whole. Query it: `jq`, `grep -c`,
  `head`, `wc -l`, or a short Python one-off that prints only the result.

## Running commands

- Prefer quiet flags: `pytest -q -x`, `pip -q`, `npm --silent`, `git status -sb`,
  `git log --oneline -n 20`, `cargo build -q`.
- Bound output that may be long: `| tail -n 40` for build/test logs (errors are at the end),
  `| head -n 50` for listings.
- Long-running or very verbose output: write to a file in the scratchpad, then grep it.
- Failing tests: rerun only the failing test, not the suite.

## Delegation

- Spawning a subagent costs a cold start; only do it when it saves more context than it
  costs (broad multi-directory sweeps whose dumps you do not need).

## Never trade correctness for tokens

Read enough to be sure. A wrong edit from a half-read file costs more than the read.
