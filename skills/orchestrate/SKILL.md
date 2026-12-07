---
name: orchestrate
description: >
  Fan a set of backlog tasks out to parallel git worktrees with delegated
  agents (pi, opencode and similar), then monitor them, verify their output
  independently, surface the owner's decisions, merge in dependency order and
  clean up. Use when the user asks which tasks can run in parallel, to set up
  worktrees for several tasks, to "orchestrate" agents, or to hand tasks to
  pi or a local Qwen model while reviewing the results. Each single-agent
  launch goes through the gnhf skill; this skill is the layer around it.
argument-hint: "<task ids or backlog filter>"
---

# orchestrate

## Resolve `SKILL_DIR`

`scripts/orchestrate.py` is a direct sibling of this file. Set `SKILL_DIR` to the directory that contains THIS SKILL.md, as the Read result told you, and run the script as `"${SKILL_DIR}/scripts/orchestrate.py"`.

## Overview

This skill runs several tasks at once: pick the ones that are safe to run in parallel, give each its own worktree and agent, watch them, check their work yourself, ask the owner the decisions that are theirs, and land the results. It does not launch a single agent itself. For each agent, use the `gnhf` skill: it resolves the current agent and model, smoke-tests it, builds the prompt and launches it with a time bound. Do not hardcode model IDs here or copy gnhf's launch steps.

Treat every agent report as a claim, not a result. Most of the value of this skill is step 5.

## 0. Resolve runtimes through mise first (every machine, every shell)

Most machines and repos here manage python, rg, fd, uv and similar tools with mise, and agents keep missing it. Non-interactive shells, including `ssh host 'command'`, the agent Bash tool and `timeout`/`nohup` children, never source `~/.bashrc` or `~/.zshrc`, so `~/.local/bin` and the mise shims are not on `PATH`. The symptoms are `command not found` or an old system python.

Before running any runtime, check for mise and fall back to `PATH` only after:

```bash
MISE="$HOME/.local/bin/mise"
if [ -x "$MISE" ]; then "$MISE" which python; else command -v python; fi
# run inside the repo's pinned versions:
[ -x "$MISE" ] && "$MISE" exec -- rg --version
# over non-interactive ssh, spell out the path; it is not on PATH there:
ssh host '~/.local/bin/mise exec -- rg --version'
```

`"${SKILL_DIR}/scripts/orchestrate.py" which TOOL --cwd DIR` does the same resolution. Run it from the repo so the repo's mise config applies. If mise reports an untrusted config file, stop and ask the owner before running `mise trust`.

Put the same rule in every delegated prompt (see `references/prompt-template.md`), because the agent's shell has the same problem.

## 1. Triage for parallelism

Read each task's dependencies, referenced paths and acceptance criteria. For every candidate, answer:

1. Are its dependencies Done and merged into the branch you will fork from? If a dependency landed after you planned, fork from the new head.
2. Which files and data will it touch? Two tasks that append to the same document will conflict at the end of the file; two that edit the same tool will conflict throughout.
3. Does it need something that worktrees do not get: gitignored data, a disc image, an editor, a license, a single-writer database? Worktrees only contain tracked files.
4. Is it mechanical (a hash, count or test can prove it) or open-ended research? Only mechanical work goes to a small local model. gnhf's candidacy check ("no judgment calls") applies; research is done directly or with a hard step budget.

Report the groups to the owner with the reasons before creating anything. Say plainly which tasks cannot run in parallel and why.

## 2. Worktrees

Create each worktree from the current head with the project's tool (here: `wt switch --create <name> --no-cd -y`). Then check that every path the task needs exists inside the worktree, or that the tools resolve it from the main checkout. If gitignored data is shared, make the tools resolve it from one place instead of copying it.

When removing worktrees, `cd` to the main repo first: removing the current directory bricks every later Bash call in the session. Check each worktree for untracked files before `wt remove -f`, and say what will be lost.

## 3. Delegate

For each task, launch through `gnhf`. Add the constraints block from `references/prompt-template.md` to every prompt. It forbids writing outside the worktree, requires owner decisions to go into a `DECISIONS-<id>.md` file instead of being made, forbids attribution and forbids marking tasks Done.

Before launching, count the agent processes that already exist for that directory (`"${SKILL_DIR}/scripts/orchestrate.py" agents`). A silent first launch is easy to mistake for a failed one and relaunch, which leaves two agents editing one worktree.

## 4. Monitor

Run `"${SKILL_DIR}/scripts/orchestrate.py" agents`. For each process it shows cwd, elapsed time, tool-call count, idle seconds and the most repeated command. A tool-call count in the hundreds with no commits and one command repeated dozens of times is a loop: stop it. Do not poll on a timer; check when a run is due or when a completion notice arrives. Kill only processes you started.

A background-task completion notice arrives for every process you stop, including ones you killed. Check what ended before reacting.

## 5. Verify independently

For every deliverable, re-derive the evidence yourself before believing the report:

1. Re-hash generated trees and compare with the hash lists the agent committed (`"${SKILL_DIR}/scripts/orchestrate.py" hashtree DIR`, or `shasum -a 256 -c` run from the directory the list is relative to; file names contain spaces, so never split lines with awk).
2. Re-run one producer end to end and confirm the output tree is unchanged.
3. Spot-check one number from each report against the source (a recorded hash, size or count in the docs).
4. Read the diff, not the summary. Check for files outside the worktree, new symlinks and scratch directories.
5. Read the `DECISIONS-<id>.md` file. An agent will note a disagreement in its checks file and leave it out of the decisions file.

State in your own report which items you verified and which you only relayed.

## 6. Surface decisions

Batch the owner's decisions across all runs into one message. Give each its options and your recommendation. Anything that deletes, moves, merges or publishes is the owner's call unless they already authorized it. Record the answers in the task notes.

## 7. Merge

Merge in dependency order, using `--no-ff` so each task stays one unit. Merge branches that add tools before any refactor that changes the paths those tools use. When two branches both appended to the same file, keep both sections. For files with mixed line endings, edit as bytes: a text-mode rewrite normalizes every line and buries the real change in the diff.

## 8. Clean up

Remove worktrees and merged branches (see step 2), then list what exists outside the repo that the agents created and remove it only after confirming it is unreferenced. Save anything reusable about the run (model quirks, new pitfalls) to memory or this skill.

## Pitfalls and prompt template

`references/pitfalls.md` lists the traps seen in real runs, with the symptom and the fix for each. `references/prompt-template.md` holds the constraints block.

## Bundled scripts

`scripts/orchestrate.py` has three subcommands: `agents`, `hashtree` and `which`. `scripts/test_orchestrate.py` is its PEP 723 test suite: run it directly.
