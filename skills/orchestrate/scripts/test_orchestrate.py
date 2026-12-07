#!/usr/bin/env -S uv run --script

# /// script
# requires-python = ">=3.13,<3.14"
# dependencies = [
#     "pytest>=8.0",
# ]
# ///

# pyright: reportMissingImports=false

"""
Usage:
    ./test_orchestrate.py [pytest args...]

Args:
    Any arguments are passed through to pytest.

Note:
    PEP 723 self-contained test suite for orchestrate.py -- run directly, `uv run`
    resolves pytest into an isolated environment.
"""

import importlib.util
import os
import pytest
import stat
import sys
from pathlib import Path

SCRIPT = Path(__file__).with_name("orchestrate.py")
spec = importlib.util.spec_from_file_location("orchestrate", SCRIPT)
orch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(orch)


def test_normalize_command_collapses_digits():
    assert orch.normalize_command("rg -n 0x40000000 src/a.c; echo r1=$?") == orch.normalize_command(
        "rg -n 0x80000000 src/a.c; echo r9=$?"
    )


def test_normalize_command_keeps_different_commands_apart():
    assert orch.normalize_command("rg foo") != orch.normalize_command("fd foo")


def test_top_repeat_reports_the_most_common_command_and_count():
    commands = ["rg 1"] * 5 + ["fd x", "rg 2"]
    assert orch.top_repeat(commands) == ("rg N", 6)


def test_top_repeat_of_nothing_is_empty():
    assert orch.top_repeat([]) == ("", 0)


def test_pi_session_dir_follows_the_cwd_dash_convention(tmp_path):
    got = orch.pi_session_dir(Path("/Users/lance/git/azure-dreams-reimagined.task-002"), sessions_root=tmp_path)
    assert got == tmp_path / "--Users-lance-git-azure-dreams-reimagined.task-002--"


def test_hash_tree_is_stable_and_detects_content_changes(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.txt").write_text("one")
    (tmp_path / "y.txt").write_text("two")
    first = orch.hash_tree(tmp_path)
    assert first == orch.hash_tree(tmp_path)
    assert first[1] == 2
    (tmp_path / "y.txt").write_text("three")
    assert orch.hash_tree(tmp_path)[0] != first[0]


def test_hash_tree_detects_a_renamed_file(tmp_path):
    (tmp_path / "x.txt").write_text("one")
    before = orch.hash_tree(tmp_path)
    (tmp_path / "x.txt").rename(tmp_path / "z.txt")
    assert orch.hash_tree(tmp_path)[0] != before[0]


def _fake_mise(home: Path, resolved: str) -> None:
    mise = home / ".local" / "bin" / "mise"
    mise.parent.mkdir(parents=True)
    mise.write_text(f"#!/bin/sh\n[ \"$1\" = which ] && echo {resolved}\n")
    mise.chmod(mise.stat().st_mode | stat.S_IEXEC)


def test_resolve_tool_prefers_mise_over_path(tmp_path):
    _fake_mise(tmp_path, "/opt/mise/python")
    assert orch.resolve_tool("python", home=tmp_path) == "/opt/mise/python"


def test_resolve_tool_falls_back_to_path_without_mise(tmp_path):
    assert orch.resolve_tool("sh", home=tmp_path) == orch.shutil.which("sh")


def test_resolve_tool_falls_back_to_path_when_mise_does_not_know_the_tool(tmp_path):
    mise = tmp_path / ".local" / "bin" / "mise"
    mise.parent.mkdir(parents=True)
    mise.write_text("#!/bin/sh\nexit 1\n")
    mise.chmod(mise.stat().st_mode | stat.S_IEXEC)
    assert orch.resolve_tool("sh", home=tmp_path) == orch.shutil.which("sh")


def test_resolve_tool_returns_none_when_nothing_has_it(tmp_path):
    assert orch.resolve_tool("definitely-not-a-real-tool-xyz", home=tmp_path) is None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, *sys.argv[1:]]))
