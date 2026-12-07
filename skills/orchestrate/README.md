# orchestrate

Fan a set of backlog tasks out to parallel git worktrees with delegated agents (pi, opencode and similar), then monitor them, verify their output independently, surface the owner's decisions, merge in dependency order and clean up. Each single-agent launch goes through the [gnhf](../gnhf/SKILL.md) skill; this skill is the layer around it. See [SKILL.md](SKILL.md) for the full behavior.

## Quickstart

Invoke it by slash command, or ask which backlog tasks can run in parallel and to set them up. The description in `SKILL.md` is enough for most agents to pick it up on their own.

## What is in the box

| Path | Purpose |
| ---- | ------- |
| `SKILL.md` | The eight-step workflow, starting with resolving runtimes through mise |
| `references/prompt-template.md` | The constraints block to append to every delegated prompt |
| `references/pitfalls.md` | Traps seen in real runs, each with symptom and fix |
| `scripts/orchestrate.py` | `agents` (process and session monitor), `hashtree` (before/after tree hash), `which` (mise-first tool resolution) |
| `scripts/test_orchestrate.py` | PEP 723 pytest suite for the script |

## Tests

```bash
./scripts/test_orchestrate.py
```
