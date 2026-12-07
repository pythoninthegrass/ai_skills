#!/usr/bin/env -S uv run --script

# /// script
# requires-python = ">=3.13,<3.14"
# dependencies = []
# ///

"""
Usage:
    ./orchestrate.py agents [--names pi,opencode]
    ./orchestrate.py hashtree DIR
    ./orchestrate.py which TOOL [--cwd DIR]

Args:
    agents      List running agent CLIs with cwd, elapsed time, last session activity and the most repeated command.
    hashtree    Print "<sha256> <file count>" for a directory tree, to compare before and after a move or regeneration.
    which       Resolve a runtime through ~/.local/bin/mise first, then fall back to PATH.

Note:
    Standard library only. Exit codes: 0 ok, 1 tool not found.
"""

import argparse
import collections
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path


def normalize_command(command: str) -> str:
    """Collapse digits so commands that differ only by a number count as the same command."""
    return re.sub(r"\d+", "N", command).strip()


def top_repeat(commands: list[str]) -> tuple[str, int]:
    """Return the most repeated normalized command and its count, or ("", 0) for none."""
    counts = collections.Counter(normalize_command(c) for c in commands)
    return counts.most_common(1)[0] if counts else ("", 0)


def pi_session_dir(cwd: Path, sessions_root: Path | None = None) -> Path:
    """Return the directory where pi keeps sessions started from cwd."""
    root = sessions_root if sessions_root is not None else Path.home() / ".pi" / "agent" / "sessions"
    return root / ("--" + str(cwd).strip("/").replace("/", "-") + "--")


def hash_tree(path: Path) -> tuple[str, int]:
    """Hash every file's relative path and content, in sorted order, into one digest."""
    lines = []
    for root, _dirs, files in os.walk(path):
        for name in files:
            full = Path(root) / name
            digest = hashlib.sha256(full.read_bytes()).hexdigest()
            lines.append(f"{full.relative_to(path)}\0{digest}\n")
    lines.sort()
    return hashlib.sha256("".join(lines).encode()).hexdigest(), len(lines)


def find_mise(home: Path | None = None) -> Path | None:
    """Return ~/.local/bin/mise if it is executable; non-interactive shells often lack it on PATH."""
    mise = (home if home is not None else Path.home()) / ".local" / "bin" / "mise"
    return mise if os.access(mise, os.X_OK) else None


def resolve_tool(name: str, home: Path | None = None, cwd: Path | None = None) -> str | None:
    """Resolve a runtime through mise first (honoring the repo's mise config), then PATH."""
    mise = find_mise(home)
    if mise is not None:
        result = subprocess.run([str(mise), "which", name], capture_output=True, text=True, cwd=cwd)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    return shutil.which(name)


def session_stats(jsonl: Path) -> tuple[int, tuple[str, int]]:
    """Return (tool call count, top repeated command) for a pi session file."""
    commands, calls = [], 0
    for line in jsonl.read_text(errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        message = entry.get("message") or {}
        if entry.get("type") != "message" or message.get("role") != "assistant":
            continue
        for block in message.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "toolCall":
                calls += 1
                command = (block.get("arguments") or {}).get("command")
                if command:
                    commands.append(command)
    return calls, top_repeat(commands)


def process_cwd(pid: int) -> str:
    out = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True).stdout
    return next((line[1:] for line in out.splitlines() if line.startswith("n")), "?")


def cmd_agents(names: set[str]) -> int:
    ps = subprocess.run(["ps", "-axo", "pid=,etime=,command="], capture_output=True, text=True).stdout
    found = 0
    for line in ps.splitlines():
        pid, etime, command = line.split(None, 2)
        if Path(command.split()[0]).name not in names or int(pid) == os.getpid():
            continue
        found += 1
        cwd = process_cwd(int(pid))
        detail = "no session file"
        sessions = sorted(pi_session_dir(Path(cwd)).glob("*.jsonl"), key=lambda p: p.stat().st_mtime) if cwd != "?" else []
        if sessions:
            latest = sessions[-1]
            calls, (repeat, count) = session_stats(latest)
            idle = int(time.time() - latest.stat().st_mtime)
            detail = f"{calls} tool calls, idle {idle}s, top repeat x{count}: {repeat[:60]!r}"
        print(f"{pid:>7} {etime:>10} {cwd}  {detail}")
    if not found:
        print("no matching agent processes")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    agents = sub.add_parser("agents")
    agents.add_argument("--names", default="pi,opencode")
    tree = sub.add_parser("hashtree")
    tree.add_argument("dir", type=Path)
    which = sub.add_parser("which")
    which.add_argument("tool")
    which.add_argument("--cwd", type=Path)
    args = parser.parse_args()
    if args.cmd == "agents":
        return cmd_agents(set(args.names.split(",")))
    if args.cmd == "hashtree":
        digest, count = hash_tree(args.dir)
        print(digest, count)
        return 0
    resolved = resolve_tool(args.tool, cwd=args.cwd)
    if resolved is None:
        print(f"{args.tool}: not found via mise or PATH", file=sys.stderr)
        return 1
    print(resolved)
    return 0


if __name__ == "__main__":
    sys.exit(main())
