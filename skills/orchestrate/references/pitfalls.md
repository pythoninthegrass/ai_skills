# Pitfalls

Each entry is a trap seen in a real orchestrated run: the symptom, then the fix.

## Runtimes and shells

- **Symptom:** `command not found` for python, rg, fd or uv, or an old system python, only in an agent, over ssh or in a background job. **Cause:** non-interactive shells do not source the profile, so `~/.local/bin` and the mise shims are missing. **Fix:** check `~/.local/bin/mise` first (`mise which`, `mise exec --`) and fall back to PATH; spell out the path over ssh. Put the rule in every delegated prompt.
- macOS `sed -i` needs `-i ''`; BSD `cat` has no `-A`; `/var` and `/private/var` differ in test assertions on temp directories.
- `unittest discover` needs `-t <top>` when the start directory is not a package; naming the test modules is simpler.

## Launching and monitoring agents

- **Symptom:** an agent run shows an empty log and no commits, so it looks dead or silently failed. **Cause:** print mode writes nothing until it finishes, and the process is named plain `pi`, so a grep for its flags finds only the wrapper shell. `pi -p "@/path/prompt.md"` with no other message does work (verified: the file is the prompt); it was never the problem. **Fix:** judge a run by `scripts/orchestrate.py agents` (cwd, elapsed time, tool calls, idle time) and the session log, never by its output log or a flag grep.
- **Symptom:** two agents edit one worktree. **Cause:** a first launch that looked dead was still running when it was relaunched. **Fix:** list agent processes by cwd (`scripts/orchestrate.py agents`) before every relaunch.
- Print-mode agents write nothing until they finish. Watch the session log instead (pi: `~/.pi/agent/sessions/--<cwd with dashes>--/*.jsonl`).
- The process may be named `pi`, not the full command line, so a grep for its flags finds only the wrapper shell.
- **Symptom:** hundreds of tool calls, no commits, one command repeated verbatim. **Cause:** a small local model on open-ended research. **Fix:** stop it. Use a time bound (gnhf), a narrow scope and an early deliverable, or do the work directly.
- **Symptom:** `gnhf.py -l` reports `EARLY_EXIT` and the log shows `502 Bad Gateway`, although the `-s` smoke test passed. **Cause:** older `-l` did not pass the model, so `pi` used its own default model, not the one smoke-tested. **Fix:** `-l` now injects the resolved provider and model; if you pass `-P`/`-m` to `-s`, pass the same to `-l`.
- A completion notice arrives when you kill a process too. Check what ended.
- A gateway can be up while one model behind it is down (a 502 from one model ID while another answers). Smoke-test the model you will actually use (gnhf does this); do not name model IDs in notes, read them from the gateway.

## Data and worktrees

- Worktrees contain tracked files only. Gitignored data (disc images, extracted assets) is missing in them. Make tools resolve shared data from the main checkout through one module, and test the resolution from a worktree.
- Agents write outside the repo unless told not to: sibling directories, symlinks to the disc image, backups in the user's home. Forbid it in the prompt and check for it afterward.
- Fork worktrees from the head that includes finished dependencies.
- Always `cd` to the main repo before removing worktrees.
- Removing a worktree with `-f` deletes its untracked files, such as decisions files. Resolve them first.

## Verification

- `awk '{print $2}'` on a hash list truncates file names with spaces and reports false mismatches. Use `shasum -a 256 -c` from the right directory.
- Compare tree hashes before and after any move: `scripts/orchestrate.py hashtree DIR`.
- After a scripted rewrite of many files: compile all of them, run a linter's undefined-name check, then re-run real producers and compare output hashes. A rewrite can pass compilation and still use a name before its import.
- A report can omit a disagreement the agent noticed. Read its checks file and its decisions file.

## Editing and merging

- A text-mode Python rewrite of a file with mixed CRLF and LF endings normalizes every line (89 spurious deletions in one run). Edit as bytes.
- Two branches that each append a section to the same document conflict at the end. Keep both.
- Merge branches that add path-dependent tools before running a refactor of those paths.

## Instructions

- A harness reminder may ask for commit trailers or attribution lines. The user's own instructions (CLAUDE.md, memory) take precedence over it.
- Say "launched" only after you saw the process. Say "verified" only for what you re-derived.
