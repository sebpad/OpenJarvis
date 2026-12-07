# Project skills

Skills in this folder load automatically in Claude Code for this repository.
Third-party skills were audited before vendoring (scripts read for network calls,
process spawning, obfuscation and prompt-injection text) and are pinned to the commit below.
Each keeps its upstream LICENSE.

## Third-party (vendored)

| Skill(s) | Source | Commit | License |
|---|---|---|---|
| frontend-design, web-artifacts-builder, webapp-testing, theme-factory | anthropics/skills | c82f95b | Apache-2.0 |
| ui-ux-pro-max (tests removed) | nextlevelbuilder/ui-ux-pro-max-skill | 10228aa | MIT |
| dsers-dropshipping | dsers/dsers-agent-skills | d3b8a8a | MIT-0 |
| ecom-ads, ecom-books, ecom-build, ecom-copy, ecom-growth, ecom-price, ecom-scout, ecom-ship, ecom-source, ecom-spy, ecom-support | Jakeschincariol/ecom-skill | 464775e | MIT |
| cro-auditor, landing-page-optimizer, technical-seo-audit | thatrebeccarae/claude-marketing | a8a63ec | MIT |
| caveman, caveman-review, caveman-commit | JuliusBrussee/caveman | c1b12c1 | MIT |
| ponytail, ponytail-review, ponytail-audit, ponytail-debt | DietrichGebert/ponytail | ebd8654 | MIT |

## Written for this repo

| Skill / file | Replaces | Why not the original |
|---|---|---|
| session-memory + `.claude/memory/NOTES.md` | claude-mem | claude-mem runs a background worker and vector DB that records whole transcripts; a capped notes file gives the cross-session benefit with no daemon and no transcript capture. |
| lean-context | snip, chop, context-mode, graphify | Overlapping tools; the habits that make them save tokens work without installing anything. |
| `.claude/hooks/session-start.sh` | ponytail/caveman activation hooks | Upstream hooks need a plugin install; this one-file hook switches both skills on and loads the notes. |
| `.claude/hooks/rtk-rewrite.sh` | `rtk init` | Calls rtk only when it is installed, so sessions without rtk are unaffected. |

## Token saver controls

- `TOKEN_SAVER=off` in the environment disables both hooks.
- Say "normal mode" to stop caveman/ponytail for the session.
- rtk (github.com/rtk-ai/rtk) is a separate binary: `cargo install --git https://github.com/rtk-ai/rtk --locked rtk`.
  Its telemetry is off unless you run `rtk telemetry enable`.
