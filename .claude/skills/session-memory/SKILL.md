---
name: session-memory
description: >
  Keep a short, durable notes file (.claude/memory/NOTES.md) so future sessions start
  with the project's decisions, gotchas and working commands instead of re-discovering
  them. Use when the user says "remember this", "note that", "save for next time",
  at the end of a task that produced a non-obvious finding, or when the notes are
  marked truncated at session start.
---

# Session memory

A lightweight replacement for transcript-recording memory tools. One Markdown file,
loaded by the SessionStart hook (first 80 lines only). Every line costs tokens in every
future session, so each line must save more than it costs.

## What to write

Only facts that are expensive to rediscover and still true next week:

- Decisions and why (`- Use uv, not pip: lockfile is uv.lock`).
- Gotchas (`- tests/integration needs OLLAMA_HOST; skip with -m "not integration"`).
- Commands that work (`- Fast tests: uv run pytest tests/unit -q -x`).
- Where things live, when not obvious from names.
- Open work: one line per unfinished thread, with the branch.

Never write: secrets, tokens, personal data, anything already in README/docs, transcript
summaries, or what was done in this session (git log has that).

## Format

```markdown
# Project notes
## Decisions
- <fact> (<YYYY-MM-DD>)
## Gotchas
## Commands
## Open work
```

One fact per bullet, max ~20 words. Date each bullet.

## Upkeep

1. Before adding, read the file. Update or delete a stale bullet rather than appending a
   near-duplicate.
2. Keep the whole file under 80 lines. Over that: merge, drop the oldest low-value
   bullets, delete finished "Open work".
3. In cloud sessions the container is temporary: the notes survive only if committed.
   Commit NOTES.md with the related work (never alone as noise).
4. Tell the user in one line what you saved or removed.
