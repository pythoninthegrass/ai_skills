---
name: gnhf
description: >
  Launch a bounded, low-supervision overnight (or long-unattended) coding
  agent run against one well-specced task, in an isolated worktree, using
  whichever agent CLI and model is currently configured — not a hardcoded
  one. Use when the user says "gnhf", "good night have fun", "run this
  overnight", "let an agent work on this while I'm away/asleep", "burn this
  task unattended", or asks to set up a long-running agent session bounded
  by a time or turn budget with minimal check-ins.
argument-hint: "<task-id-or-description> [ttl] [max-turns]"
---

# gnhf

## Resolve `SKILL_DIR` (do this before running the bundled script)

`scripts/gnhf.py` is a direct sibling of this file in every install
layout. Set `SKILL_DIR` to the absolute path of the directory containing
THIS SKILL.md you just Read (your harness told you that path in the Read
result), e.g.:

```text
Read ~/.claude/skills/gnhf/SKILL.md → SKILL_DIR=~/.claude/skills/gnhf
Read .agents/skills/gnhf/SKILL.md   → SKILL_DIR=.agents/skills/gnhf
```

Note: this is a personal, from-scratch skill, unrelated to the `gnhf` npm
package (`kunchenguid/gnhf`) that also occupies this name. Don't adopt that
tool's CLI, config file, or Companion/Hands-Off skill — this one is simpler
and modeled on how this user actually runs unattended agents (manual git
worktree, a plain background process, `timeout` for the wall-clock bound).

## Overview

One agent, one task, one isolated worktree, bounded by a TTL (wall clock)
or a turn count, minimally supervised until it finishes, bails, or the
bound expires. The agent CLI and model must be resolved from whatever is
currently configured — never hardcode a specific agent/model pairing,
because both get rotated over time.

Every environment-specific path mentioned below (config repos, worktree
conventions, prompt templates) is a signal to check *if present*, not a
requirement. Test for existence before reading; treat a missing one as
"skip and fall through," not a failure. This is what keeps the skill
working on a machine that doesn't have this user's particular config repos
checked out.

## 1. Resolve the agent + model

Prefer local models: the default is `aperture` / `qwen4-35b-a3b`, a self-hosted model. `gnhf.py` passes it to the agent CLI unless a flag, `GNHF_PROVIDER`/`GNHF_MODEL` in the environment or `skills/gnhf/.env` says otherwise (set `GNHF_MODEL=` empty to let the CLI use its own default). The default is a convenience, not a fact about the gateway: models get rotated, so confirm it is still served before trusting it, and never hardcode a model ID anywhere else in this skill or in a prompt.

1. `which pi opencode claude codex copilot 2>/dev/null` — which agent CLIs are actually on `PATH` right now. If none are found, stop here and report that no supported agent CLI is installed; don't guess or try to install one. Default to `pi` if more than one is found and nothing else disambiguates (matches this user's usual setup).
2. **Smoke-test the default.** Run it with no model flags, so the qwen4 default applies:

   ```bash
   "${SKILL_DIR}/scripts/gnhf.py" -s pi
   # or:
   "${SKILL_DIR}/scripts/gnhf.py" -s opencode
   ```

   The script prints the exact command it ran (`pi --provider aperture --model qwen4-35b-a3b ...`, or `opencode ... --model aperture/qwen4-35b-a3b`), so you can report a concrete model name.

   `gnhf.py -s` exits with one of:

   | Exit | Meaning |
   | --- | --- |
   | 0 | `PASS:` — this candidate works |
   | 1 | `FAIL:` — genuinely broken (missing binary, wrong reply, unreachable, model not served) |
   | 3 | `RATE_LIMITED:` — 429s past the retry ceiling; **not** a model failure, see below |

   Exit 3 means the script already retried with backoff and the gateway is still saturated. It is **not** a reason to try another model: models behind one gateway can share a backend, so switching may not relieve contention. Treat a persistent exit 3 as step 4's bail condition (wait it out or bail), never as a reason to descend the rest of this ladder.
3. **Only if step 2 exits 1** (read the smoke-test's tail-of-output diagnosis first; "it was slow" is not a failure and exit 3 is not this step): ask Aperture which local models it serves now:

   ```bash
   "${SKILL_DIR}/scripts/gnhf.py" -L
   ```

   Local models come first and are the only ones listed by default. A model is local when its provider name carries a host marker (`Qwen4-35B-A3B-FP8 @ mf (vLLM)`, `oMLX @ mini-nw`). Aperture also passes through to hosted vendors (Anthropic, OpenAI, Alibaba and others, hundreds of models); `gnhf.py` hides them behind `--include-passthrough` on purpose, because they cost money and send repo content to a third party. **Present the local options to the user** and let them choose: say that the default failed and why, list the local candidates with their hosts, and recommend one. Do not pick a replacement yourself, and do not offer a hosted model unless the user asks for one. `-f REGEX` narrows the list. Then smoke-test the choice explicitly:

   ```bash
   "${SKILL_DIR}/scripts/gnhf.py" -s pi -P aperture -m "<chosen-id>"
   "${SKILL_DIR}/scripts/gnhf.py" -s opencode -P aperture -m "<chosen-id>"
   ```

   If `-L` prints `FAIL: cannot list models`, the gateway is unreachable: go to step 4. If it prints `no local models found`, tell the user and ask whether a hosted model is acceptable (then re-run with `--include-passthrough`). If the agent CLI exits on an extension load error, `pi -ne` (no extensions) isolates it from the model. opencode v2 has no `--path` flag: `gnhf.py` sets the child's cwd and `PWD` instead.
4. **If the user's choice also fails, or the endpoint is unreachable**: bail out cleanly. Report the specific blocker (which command failed, what it printed) rather than launching the real task on a guess.

Always say which agent+model you resolved and from where ("script default" vs. "user chose it after the default failed"), so a stale assumption is easy to catch.

Each smoke-test invocation sends one prompt, waits up to `--timeout` seconds (default 300 — observed cold-start latency on a fresh backend has run into minutes; don't treat a slow first response as a functional failure), and checks for the expected reply, retrying transient 429s on its own backoff before giving up. Exit 0 with `PASS: ...` means that candidate works. Exit 1 means don't use that candidate: read the tail of output it prints to understand why (agent not installed, backend unreachable, wrong model id) before moving to the next step. Exit 3 (`RATE_LIMITED:`) is its own case, handled above.

## 2. Pick a task that's actually a good candidate for this

Do not launch against just any open task. Require, in order:

- **Well-specced**: concrete Acceptance Criteria, not vague/exploratory
  ones; the Description pins down scope with specifics (file paths, line
  ranges, function/symbol names) rather than "figure out a good approach."
- **Prior art**: a structurally similar task has already landed in this
  repo — check recent commits / closed tasks with the same label or
  pattern. If nothing comparable has ever been done successfully, this is
  not yet a good unattended-run candidate; either scope it down or run it
  supervised instead.
- **No judgment calls**: the task doesn't require product/design decisions,
  and doesn't require touching the repo's own gating/verification tooling
  (a local model left unsupervised must not be in a position to loosen the
  thing that certifies its own work).

Reject and pick something else rather than launching anyway if a task
fails any of these — that's the actual purpose of this checklist.

Find the task through whatever this repo actually uses (Backlog.md MCP
task, `TODO.md` entry, a GitHub issue) — don't assume one system across
repos.

## 3. Isolate in a worktree

Create a dedicated git worktree for this run rather than working in the
main checkout or an existing feature branch. Follow the repo's own
established convention if it has one (e.g. a sibling `manual-wt/<TASK-ID>`
directory pattern next to an automated driver's own worktrees); otherwise
a plain sibling directory named after the task/branch is fine:

```bash
git worktree add /path/to/worktrees/<TASK-ID> -b <TASK-ID>
```

If the model backing this run is local/self-hosted (nothing leaves the
box), and the task needs gitignored source material the repo normally
keeps out of remote-model reach, symlink those directories into the
worktree from the main checkout. If the model is a remote/hosted one,
don't — respect whatever privacy boundary the repo documents (this is
usually spelled out per-backend, e.g. a "local vs remote planner" split in
existing driver prompt templates).

## 4. Build the prompt

Prefer the repo's own prompt conventions if any exist (grep for something
like a driver/burn prompt template) and adapt it rather than inventing new
rules from scratch. Keep the local-only finish protocol in every prompt.
Otherwise use this minimal skeleton:

```text
You are working alone in this repository checkout, a dedicated git
worktree on branch <TASK-ID>. Complete exactly ONE task, given in full
below, end to end.

HARD RULES:
- Never relax or edit this repo's own verification/gating tooling to make
  a stuck task pass. If something genuinely can't be verified with the
  existing gates, that's a BAIL — name the blocker and stop.
- Never fabricate a passing check you did not just run. If a tool/pipeline
  fails repeatedly and you work around it by hand, say so plainly — that's
  an accepted outcome here, but claiming a run that didn't happen is not.
- Match the surrounding code/prose style; comments explain WHAT or WHY,
  never "improved"/"fixed"/"new".
- Never end a turn with narration alone. Print-mode CLIs (`pi -p`,
  `opencode run`) read a final message with no tool call as the end of
  the session and exit mid-task. End a turn only with a tool call, or
  with the `MANUAL_RUN:` line once the STUCK/FINISH protocol has run.

STUCK POLICY: if the same blocker persists across ~3 distinct fix attempts
with no genuine progress, STOP. Write the blocker into the task's notes,
print a line starting `MANUAL_RUN: BAILED —` describing it, and end your
turn.

FINISH PROTOCOL: when every Acceptance Criteria item is genuinely
satisfied, update the task's status/notes, commit locally on this branch,
then print a line starting `MANUAL_RUN: DONE —` summarizing the local commit.
Do not push, open a PR, merge, or modify another checkout.

Your diff should touch only what this task's Acceptance Criteria describe.

---

<full task description + acceptance criteria, verbatim>
```

## 5. Launch, bounded — with backoff

The wall-clock bound (TTL) is the primary and simplest bound. Launch through
`gnhf.py -l`, not a bare `nohup timeout ... &` — it wraps the same `timeout`
bound in a probe window and 429 backoff/retry, so a launch that dies on
gateway contention doesn't get reported as a task outcome:

```bash
"${SKILL_DIR}/scripts/gnhf.py" -l \
    -C /path/to/worktrees/<TASK-ID> \
    -o /path/to/logs/<TASK-ID>.log \
    -T <TTL_SECONDS> \
    -- <agent> <agent-specific-flags> --session-id <task-id>-run -p "@/path/to/prompt.md"
```

Default `TTL_SECONDS` to 10800 (3h) unless the user gives a different
budget.

`-l` adds the smoke-tested model (`-P`/`-m`, env or `.env`, same resolution as `-s`) to a `pi` or `opencode` command that names none. Without it the CLI falls back to its own default model, which may be down (a 502 inside the probe window, reported as `EARLY_EXIT`). Pass `-P`/`-m` to `-l` if you smoke-tested a non-default model, or put `--model` in the agent command to override.

`gnhf.py -l` exits with one of:

| Exit | Meaning | What to do |
| --- | --- | --- |
| 0 | `LAUNCHED: pid=... attempt=... ttl_expires=...` | move to step 6, monitor this PID |
| 3 | `RATE_LIMITED:` — 429s past the retry ceiling | see below — never call this BAILED |
| 4 | `EARLY_EXIT:` — died inside the probe window, not a 429 | a real dispatch failure (bad flag, missing binary, unreadable prompt) — report it, don't retry it |

Exit 3 and exit 4 mean the task never got a turn. Neither is a `BAILED`
verdict, and neither is a reason to consider the task attempted. Only a
process that survives the probe window (exit 0) and later produces a
`MANUAL_RUN: DONE —` / `MANUAL_RUN: BAILED —` marker or an exit via
`timeout` at the TTL counts as a real outcome.

Before giving up on a persistent exit 3, an optional, strictly non-blocking
signal — never let this stall a retry that's already scheduled:

```bash
command -v aperture >/dev/null && aperture logs --range 15m --json || true
```

`aperture logs` is an **admin-only** surface — a standard user gets a
permission error, and that's routine, not a blocker. Treat any failure
(binary absent, non-zero exit, empty output, auth denied) as "no signal
available" and keep backing off on the schedule already in progress. When
the signal *is* available: another login mid-session means keep backing
off; nothing in flight pointing at the backend itself is when step 1's
model-listing fallback (step 1.3: list what is served and ask the user) is actually the
right move instead.

A `pi` launch also starts a detached watcher (`gnhf.py -W`) that reads the agent's session log every 30s and kills the process group when one command repeats 30 times (`--max-repeat`, `GNHF_MAX_REPEAT`; 0 disables). It appends `LOOP_KILLED: ...` to the run log; treat that like a thrashing kill in step 7, not as `BAILED`. A legitimate command that you expect to run more than 30 times needs a higher `--max-repeat`.

A turn/iteration bound (`max-turns`) only applies when the agent is
literally invoked once per turn with session continuation (e.g. opencode's
`--continue <session-id>` pattern, or repeated `pi -p --session-id`
calls) — most agent CLIs (including `pi -p`) run their own internal
multi-step tool-call loop inside a single invocation, so `timeout` alone
already bounds that. Only build an external per-turn loop-and-check
wrapper if the user explicitly wants turn-level granularity (e.g. to
inspect/steer between turns) rather than a single long-lived process.

## 6. Monitor with minimal oversight

The TTL clock starts at the `LAUNCHED:` line from step 5, not at the first
invocation — any attempts killed for rate-limiting don't count against the
budget.

Use `ScheduleWakeup`, not a blocking sleep, to check back periodically
(every 15–20 minutes is reasonable for a multi-hour run). Each check
should be non-blocking:

```bash
tail -n 40 /path/to/logs/<TASK-ID>.log
ps -p <PID> -o pid,etime,stat
cd /path/to/worktrees/<TASK-ID> && git log --oneline -5 && git status --short
```

Only intervene (nudge the run, or kill it) on genuine thrashing signals:
the same failing command repeating verbatim, no commits after a long
stretch with the identical error recurring, or the log showing an obvious
loop. A run that's slow but making incremental progress (new draft
attempts, changing error messages, partial test passes) is not thrashing —
let it continue.

A process that exits with no `MANUAL_RUN:` marker and no TTL kill is not
an outcome — it is the CLI quitting mid-task, most often because its last
turn was tool-less narration (see the HARD RULES bullet in the step-4
skeleton). Check the session log's final turn, then resume the same
session (`pi --session-id <id> -p "@resume.md"`) with a short prompt that
restates the rules and where the run left off; relaunch through `-l` as
usual rather than treating it as BAILED.

Otherwise let it run until a `MANUAL_RUN: DONE —` / `MANUAL_RUN: BAILED —`
marker appears, the process exits (including via `timeout` killing it at
the TTL), or you've confirmed real thrashing.

## 7. Finish

On `MANUAL_RUN: BAILED —`, TTL expiry, a thrashing kill, `RATE_LIMITED`
(step 5 exit 3), or `EARLY_EXIT` (step 5 exit 4): don't push anything.
Report the blocker and the worktree + log paths for manual review.
`RATE_LIMITED` and `EARLY_EXIT` are distinct from `BAILED` — they mean the
task never got a turn at all, not that the agent tried and gave up.

On `MANUAL_RUN: DONE —`, review the local result before reporting it:

1. `git diff --stat <base>..<head>` — confirm the diff touches only what
   the task's Acceptance Criteria describe (task file, the specific
   ref/tools paths named in the task), not unrelated trees. Confirm any
   untracked entries are pre-existing gitignored symlinks (`analysis`,
   `extracted`), not real content that should've been `.gitignore`d or
   was accidentally staged.
2. Check the task file's Acceptance Criteria are actually checked `[x]`,
   not just claimed done in prose.

After review, finish locally. Leave the branch and worktree intact for the user. The launch request authorizes local work only; pushing, opening a PR, merging, or updating the main checkout requires separate, explicit authorization from the user as a follow-up.

Report the outcome, the worktree and log paths, and any local commit verified with `git log` or `git diff`. If review finds a scope violation, unmet acceptance criterion, or fabricated evidence, report it as a review failure even if the worker claimed `DONE`.

## Bundled scripts

`scripts/gnhf.py` — a self-contained `uv run --script` (PEP 723) tool with
two modes:

- `-s`/`--smoke-test <pi|opencode>` — verifies the agent can reach its
  currently configured model and produce a real response (see step 1),
  retrying transient 429s on its own backoff before reporting `FAIL:` or
  `RATE_LIMITED:`.
- `-l`/`--launch -- <agent command...>` — launches the real task run
  (see step 5), bounded by `timeout` at the given TTL, with a probe window
  and exponential backoff/retry on 429 concurrency-limit contention.

- `-W`/`--watch PID` — the loop watcher that `-l` starts for `pi` runs
  (see step 5); run it by hand only to attach a watcher to an existing run.

Every tunable (TTL, probe window, backoff base/cap, retry ceilings) resolves
through `python-decouple`: CLI flag > process env > `skills/gnhf/.env` >
hardcoded default. See `.env.example` for the full list of `GNHF_*` names —
copy it to `.env` in this same directory to override the defaults for this
machine. Run `scripts/gnhf.py -h` for the full flag list, and review the
script before first use to verify behavior.

`scripts/test_gnhf.py` — the accompanying pytest suite, also a
self-contained `uv run --script`. Run it directly (`./scripts/test_gnhf.py`)
after changing `gnhf.py`.
