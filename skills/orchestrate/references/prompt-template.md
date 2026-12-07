# Prompt constraints block

Append this to the task text of every delegated prompt, filling in the placeholders. It exists because agents wrote outside the repo, made owner decisions themselves and cited work they had not verified.

```text
You are working on <TASK-ID> in this git worktree (your current directory). Make code and doc changes inside this directory only.

Locations:
- Read-only reference: <paths, for example the decomp checkout>. Never modify, build in, or run git write commands in them.
- Shared local data (gitignored, outside the worktree): <paths and how to reach them>. Never delete or overwrite anything there unless this task explicitly regenerates it, and compare hashes before overwriting.
- Do not create files, symlinks or scratch directories outside the worktree or the locations above. If a tool wants to write elsewhere, stop and report it.

Runtimes:
- Use the mise-managed runtimes. Resolve a tool with `~/.local/bin/mise which <tool>` or run it with `~/.local/bin/mise exec -- <tool>`; fall back to PATH only if mise is missing. Your shell does not source the user's profile, so python, rg, fd and uv are often not on PATH.

Rules:
- Satisfy the acceptance criteria. Verify every result against a recorded hash, size or count, and show the numbers. If something cannot be reproduced, say exactly what is missing. Never invent data or citations.
- Use the project's backlog tool to check met criteria and append notes. Do not mark the task Done.
- Commit with conventional commits. No attribution trailers. Do not push.
- Anything that is the owner's decision goes in DECISIONS-<ID>.md at the worktree root (not committed), one entry per decision, with options and your recommendation. Do not decide it yourself. Include any disagreement you found between a document and the data, even if you also noted it elsewhere.
- Stop and report instead of repeating a failing command. Do not run the same search more than a few times.

Finish with: criteria met, criteria unresolved or blocked, files and counts produced, commit hashes.
```

For a local model, also give a concrete early deliverable ("write the table skeleton first and fill it in") and a narrow scope. Open-ended "investigate everything" prompts loop.
