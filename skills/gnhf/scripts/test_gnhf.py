#!/usr/bin/env -S uv run --script

# /// script
# requires-python = ">=3.13,<3.14"
# dependencies = [
#     "pytest>=8.0",
#     "python-decouple>=3.8",
# ]
# [tool.uv]
# exclude-newer = "2026-10-01T00:00:00Z"
# ///

# pyright: reportMissingImports=false

"""
Usage:
    ./test_gnhf.py [pytest args...]

Args:
    Any arguments are passed through to pytest.

Note:
    PEP 723 self-contained test suite for gnhf.py -- run directly, `uv run`
    resolves pytest + python-decouple into an isolated environment.
"""

import contextlib
import http.server
import importlib.util
import json
import os
import pytest
import signal
import subprocess
import sys
import threading
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
GNHF_PATH = SCRIPT_DIR / "gnhf.py"

spec = importlib.util.spec_from_file_location("gnhf", GNHF_PATH)
gnhf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gnhf)


def run_gnhf(args, **kwargs):
    kwargs.setdefault("stdout", subprocess.PIPE)
    kwargs.setdefault("stderr", subprocess.PIPE)
    kwargs.setdefault("text", True)
    return subprocess.run([sys.executable, str(GNHF_PATH), *args], **kwargs)


def make_fake_bin(tmp_path, name, body):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / name
    script.write_text(f"#!/usr/bin/env python3\n{body}\n")
    script.chmod(0o755)
    return bin_dir


def prepend_path(monkeypatch, bin_dir):
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def kill_on_teardown():
    pids = []
    yield pids
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(os.getpgid(pid), signal.SIGKILL)


def extract_launched_pid(output):
    for line in output.splitlines():
        if line.startswith("LAUNCHED:"):
            for token in line.split():
                if token.startswith("pid="):
                    return int(token.removeprefix("pid="))
    return None


# --- is_rate_limited ---


@pytest.mark.parametrize(
    "text",
    [
        '{"code": "concurrency_limit", "message": "backend busy"}',
        '{"code":"concurrency_limit"}',
        "rate_limit_error: too many concurrent sessions",
        "HTTP 429 received from upstream",
        "status 429 Too Many Requests",
        "429 Too Many Requests",
    ],
)
def test_is_rate_limited_true(text):
    assert gnhf.is_rate_limited(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "used 429 tokens for this request",
        "the call took 429ms to complete",
        "",
        "ordinary traceback: ValueError: bad thing happened",
    ],
)
def test_is_rate_limited_false(text):
    assert gnhf.is_rate_limited(text) is False


# --- backoff ---


def test_raw_backoff_monotonic_and_capped():
    base, cap = 10, 40
    delays = [gnhf._raw_backoff(attempt, base, cap) for attempt in range(1, 6)]
    assert delays == [10, 20, 40, 40, 40]


def test_backoff_delay_applies_jitter_within_bounds():
    base, cap = 10, 40
    for attempt in range(1, 4):
        raw = gnhf._raw_backoff(attempt, base, cap)
        for _ in range(20):
            delay = gnhf.backoff_delay(attempt, base, cap)
            assert raw * 0.8 <= delay <= raw * 1.2


# --- config precedence ---


def test_config_default_when_nothing_set(monkeypatch):
    monkeypatch.delenv("GNHF_PROBE", raising=False)
    config = gnhf.load_config(None)
    assert config("GNHF_PROBE", default=25, cast=float) == 25.0


def test_config_process_env_overrides_default(monkeypatch):
    monkeypatch.setenv("GNHF_PROBE", "99")
    config = gnhf.load_config(None)
    assert config("GNHF_PROBE", default=25, cast=float) == 99.0


def test_config_env_file_value_used(tmp_path, monkeypatch):
    monkeypatch.delenv("GNHF_PROBE", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("GNHF_PROBE=42\n")
    config = gnhf.load_config(env_file)
    assert config("GNHF_PROBE", default=25, cast=float) == 42.0


def test_config_process_env_overrides_env_file(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("GNHF_PROBE=42\n")
    monkeypatch.setenv("GNHF_PROBE", "7")
    config = gnhf.load_config(env_file)
    assert config("GNHF_PROBE", default=25, cast=float) == 7.0


def test_cli_flag_beats_env_and_default(monkeypatch):
    monkeypatch.setenv("GNHF_PROBE", "99")
    args = gnhf.parse_args(["-l", "-C", "/tmp", "-o", "/tmp/x.log", "-p", "3", "--", "true"])
    assert args.probe == 3.0


# --- default model and served-model listing ---


def test_default_model_is_qwen4_on_aperture():
    assert (gnhf.DEFAULT_PROVIDER, gnhf.DEFAULT_MODEL) == ("aperture", "qwen4-35b-a3b")


def test_smoke_cmd_pi_passes_provider_and_model():
    cmd, err = gnhf.build_smoke_cmd("pi", "aperture", "qwen4-35b-a3b") if gnhf.shutil.which("pi") else (None, None)
    if cmd is not None:
        assert cmd[:5] == ["pi", "--provider", "aperture", "--model", "qwen4-35b-a3b"]


def test_qualify_model_joins_provider_for_opencode():
    assert gnhf.qualify_model("aperture", "qwen4-35b-a3b") == "aperture/qwen4-35b-a3b"


def test_qualify_model_keeps_an_already_qualified_model():
    assert gnhf.qualify_model("aperture", "other/qwen4") == "other/qwen4"


def test_qualify_model_without_provider_or_model():
    assert gnhf.qualify_model(None, "m") == "m"
    assert gnhf.qualify_model("aperture", None) is None


def test_opencode_smoke_cmd_uses_a_qualified_model(tmp_path, monkeypatch):
    prepend_path(monkeypatch, make_fake_bin(tmp_path, "opencode", "pass"))
    cmd, err = gnhf.build_smoke_cmd("opencode", "aperture", "qwen4-35b-a3b")
    assert err is None
    assert cmd[cmd.index("--model") + 1] == "aperture/qwen4-35b-a3b"


@pytest.fixture
def models_server():
    """Serve /v1/models on a local port; yields (base_url, set_body)."""
    state = {"body": {"data": []}, "status": 200}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(state["status"])
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(state["body"]).encode())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1", state
    server.shutdown()


LOCAL_QWEN4 = {"id": "qwen4-35b-a3b", "metadata": {"provider": {"name": "Qwen4-35B-A3B-FP8 @ mf (vLLM)"}}}
LOCAL_OMLX = {"id": "Inkling-2-Mini", "metadata": {"provider": {"name": "oMLX @ mini-nw"}}}
CLOUD_CLAUDE = {"id": "claude-opus-5", "metadata": {"provider": {"name": "Anthropic (Subscription)"}}}
CLOUD_GPT = {"id": "gpt-5.5", "metadata": {"provider": {"name": "OpenAI (Subscription)"}}}
CLOUD_QWEN = {"id": "alibaba/qwen3-coder-next", "metadata": {"provider": {"name": "Aperture"}}}


def test_list_models_returns_served_ids(models_server):
    url, state = models_server
    state["body"] = {"data": [LOCAL_QWEN4, CLOUD_GPT]}
    assert gnhf.list_models(url) == ["qwen4-35b-a3b", "gpt-5.5"]


def test_is_local_recognizes_self_hosted_providers():
    assert gnhf.is_local(LOCAL_QWEN4) and gnhf.is_local(LOCAL_OMLX)


def test_is_local_rejects_vendor_passthrough_and_missing_metadata():
    assert not any(gnhf.is_local(m) for m in (CLOUD_CLAUDE, CLOUD_GPT, CLOUD_QWEN, {"id": "x"}))


def test_run_list_models_shows_local_models_with_their_host_and_hides_passthrough(models_server, capsys):
    url, state = models_server
    state["body"] = {"data": [CLOUD_CLAUDE, LOCAL_QWEN4, CLOUD_GPT, LOCAL_OMLX, CLOUD_QWEN]}
    assert gnhf.run_list_models(url) == gnhf.EXIT_OK
    out = capsys.readouterr().out
    assert out.startswith("SERVED: 2 local of 5 models")
    assert "qwen4-35b-a3b" in out and "@ mf (vLLM)" in out and "Inkling-2-Mini" in out
    assert "claude-opus-5" not in out and "gpt-5.5" not in out
    assert "3 hosted passthrough models hidden" in out


def test_run_list_models_lists_local_before_passthrough_when_included(models_server, capsys):
    url, state = models_server
    state["body"] = {"data": [CLOUD_CLAUDE, LOCAL_QWEN4]}
    assert gnhf.run_list_models(url, include_passthrough=True) == gnhf.EXIT_OK
    out = capsys.readouterr().out
    assert out.index("qwen4-35b-a3b") < out.index("claude-opus-5")
    assert "hidden" not in out


def test_run_list_models_filter_applies_to_the_shown_models(models_server, capsys):
    url, state = models_server
    state["body"] = {"data": [LOCAL_QWEN4, LOCAL_OMLX, CLOUD_QWEN]}
    assert gnhf.run_list_models(url, pattern="qwen", include_passthrough=True) == gnhf.EXIT_OK
    out = capsys.readouterr().out
    assert "qwen4-35b-a3b" in out and "alibaba/qwen3-coder-next" in out and "Inkling-2-Mini" not in out


def test_run_list_models_with_no_local_models_says_so_and_still_succeeds(models_server, capsys):
    url, state = models_server
    state["body"] = {"data": [CLOUD_GPT]}
    assert gnhf.run_list_models(url) == gnhf.EXIT_OK
    out = capsys.readouterr().out
    assert out.startswith("SERVED: 0 local of 1 models")
    assert "no local models" in out


def test_run_list_models_unreachable_endpoint_fails(capsys):
    assert gnhf.run_list_models("http://127.0.0.1:9/v1", timeout_s=2) == gnhf.EXIT_FAIL
    assert capsys.readouterr().out.startswith("FAIL:")


def test_list_models_mode_is_selectable():
    args = gnhf.parse_args(["--list-models"])
    assert args.list_models is True and args.include_passthrough is False


def test_include_passthrough_flag():
    assert gnhf.parse_args(["--list-models", "--include-passthrough"]).include_passthrough is True


def test_list_models_cannot_combine_with_smoke_test():
    with pytest.raises(SystemExit):
        gnhf.parse_args(["--list-models", "-s", "pi"])


# --- with_model_flags ---


def test_with_model_flags_pi_inserts_provider_and_model_after_the_binary():
    cmd = ["pi", "-p", "--session-id", "x", "@prompt.md"]
    assert gnhf.with_model_flags(cmd, "aperture", "qwen4-35b-a3b") == [
        "pi",
        "--provider",
        "aperture",
        "--model",
        "qwen4-35b-a3b",
        "-p",
        "--session-id",
        "x",
        "@prompt.md",
    ]


def test_with_model_flags_opencode_inserts_a_qualified_model_after_run():
    cmd = ["opencode", "run", "@prompt.md"]
    assert gnhf.with_model_flags(cmd, "aperture", "qwen4-35b-a3b") == [
        "opencode",
        "run",
        "--model",
        "aperture/qwen4-35b-a3b",
        "@prompt.md",
    ]


@pytest.mark.parametrize("flag", ["--model", "-m", "--models", "--model=other"])
def test_with_model_flags_keeps_an_explicit_model(flag):
    cmd = ["pi", flag, "other", "-p", "x"]
    assert gnhf.with_model_flags(cmd, "aperture", "qwen4-35b-a3b") == cmd


def test_with_model_flags_empty_model_leaves_the_cli_default():
    cmd = ["pi", "-p", "x"]
    assert gnhf.with_model_flags(cmd, "aperture", "") == cmd


def test_with_model_flags_ignores_other_commands():
    cmd = [sys.executable, "script.py"]
    assert gnhf.with_model_flags(cmd, "aperture", "qwen4-35b-a3b") == cmd


def test_with_model_flags_matches_the_binary_by_basename():
    cmd = ["/usr/local/bin/pi", "-p", "x"]
    assert gnhf.with_model_flags(cmd, "aperture", "m")[1:5] == ["--provider", "aperture", "--model", "m"]


# --- loop detector ---


def write_session(root, cwd, name, commands, mtime=None):
    directory = gnhf.pi_session_dir(Path(cwd), root)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    lines = [
        json.dumps(
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "toolCall", "name": "bash", "arguments": {"command": command}}],
                },
            }
        )
        for command in commands
    ]
    path.write_text("\n".join(lines) + "\n")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def test_normalize_command_collapses_digits():
    assert gnhf.normalize_command("grep -n foo file.c:12") == gnhf.normalize_command("grep -n foo file.c:99")


def test_top_repeat_counts_the_most_repeated_normalized_command():
    assert gnhf.top_repeat(["ls 1", "ls 2", "pwd"]) == ("ls N", 2)
    assert gnhf.top_repeat([]) == ("", 0)


def test_pi_session_dir_encodes_the_cwd():
    root = Path("/sessions")
    assert gnhf.pi_session_dir(Path("/Users/a/b"), root) == root / "--Users-a-b--"


def test_session_commands_reads_assistant_bash_calls(tmp_path):
    path = write_session(tmp_path, "/w", "a.jsonl", ["ls", "pwd"])
    assert gnhf.session_commands(path) == ["ls", "pwd"]


def test_find_loop_below_threshold_is_none(tmp_path):
    write_session(tmp_path, "/w", "a.jsonl", ["grep x"] * 4)
    assert gnhf.find_loop("/w", since=0, max_repeat=5, sessions_root=tmp_path) is None


def test_find_loop_at_threshold_returns_command_and_count(tmp_path):
    write_session(tmp_path, "/w", "a.jsonl", ["grep x"] * 5 + ["pwd"])
    assert gnhf.find_loop("/w", since=0, max_repeat=5, sessions_root=tmp_path) == ("grep x", 5)


def test_find_loop_ignores_sessions_older_than_since(tmp_path):
    write_session(tmp_path, "/w", "old.jsonl", ["grep x"] * 9, mtime=1000)
    assert gnhf.find_loop("/w", since=2000, max_repeat=5, sessions_root=tmp_path) is None


def test_find_loop_without_sessions_is_none(tmp_path):
    assert gnhf.find_loop("/w", since=0, max_repeat=5, sessions_root=tmp_path) is None


def test_run_watch_kills_the_group_of_a_looping_agent(tmp_path, kill_on_teardown):
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    kill_on_teardown.append(proc.pid)
    write_session(tmp_path, "/w", "a.jsonl", ["grep x"] * 6)
    log_path = tmp_path / "run.log"
    rc = gnhf.run_watch(proc.pid, "/w", 0, 5, 0.05, log_path, sessions_root=tmp_path)
    assert rc == gnhf.EXIT_LOOP_KILLED
    assert proc.wait(timeout=5) != 0
    assert "LOOP_KILLED:" in log_path.read_text()


def test_run_watch_returns_ok_when_the_process_is_already_gone(tmp_path):
    proc = subprocess.Popen(["true"])
    proc.wait()
    rc = gnhf.run_watch(proc.pid, "/w", 0, 5, 0.05, tmp_path / "run.log", sessions_root=tmp_path)
    assert rc == gnhf.EXIT_OK


def test_watch_command_runs_the_watch_mode_with_the_loop_options():
    cmd = gnhf.watch_command(42, "/w", "/l.log", 1.5, 30, 10)
    assert cmd[1:3] == [str(GNHF_PATH), "-W"] and cmd[3] == "42"
    for flag, value in [("-C", "/w"), ("-o", "/l.log"), ("--since", "1.5"), ("--max-repeat", "30"), ("--watch-interval", "10")]:
        assert cmd[cmd.index(flag) + 1] == value


def test_watch_mode_is_selectable():
    args = gnhf.parse_args(["-W", "7", "-C", "/w", "-o", "/l.log"])
    assert args.watch == 7 and args.max_repeat == gnhf.MAX_REPEAT_DEFAULT


def test_watch_mode_requires_cwd_and_log():
    with pytest.raises(SystemExit):
        gnhf.parse_args(["-W", "7"])


def test_launch_starts_a_watcher_for_pi(tmp_path, monkeypatch, kill_on_teardown):
    prepend_path(monkeypatch, make_fake_bin(tmp_path, "pi", "import time; time.sleep(10)"))
    calls = []
    monkeypatch.setattr(gnhf, "spawn_watcher", lambda *a, **k: calls.append(a))
    rc = gnhf.run_launch(
        cwd=str(tmp_path), log_path=str(tmp_path / "run.log"), ttl=30, command=["pi", "-p", "x"], max_repeat=30, **LAUNCH_TUNING
    )
    assert rc == gnhf.EXIT_OK and len(calls) == 1


def test_launch_without_max_repeat_starts_no_watcher(tmp_path, monkeypatch):
    prepend_path(monkeypatch, make_fake_bin(tmp_path, "pi", "import time; time.sleep(10)"))
    calls = []
    monkeypatch.setattr(gnhf, "spawn_watcher", lambda *a, **k: calls.append(a))
    gnhf.run_launch(cwd=str(tmp_path), log_path=str(tmp_path / "run.log"), ttl=30, command=["pi", "-p", "x"], **LAUNCH_TUNING)
    assert calls == []


# --- mode selection ---


def test_no_mode_selected_is_usage_error():
    result = run_gnhf([])
    assert result.returncode == gnhf.EXIT_USAGE


def test_both_modes_selected_is_usage_error():
    result = run_gnhf(["-s", "pi", "-l", "--", "true"])
    assert result.returncode == gnhf.EXIT_USAGE


def test_launch_without_command_is_usage_error(tmp_path):
    result = run_gnhf(["-l", "-C", str(tmp_path), "-o", str(tmp_path / "x.log")])
    assert result.returncode == gnhf.EXIT_USAGE


def test_launch_without_cwd_or_log_is_usage_error():
    result = run_gnhf(["-l", "--", "true"])
    assert result.returncode == gnhf.EXIT_USAGE


# --- smoke-test mode ---


def test_smoke_test_pass(tmp_path, monkeypatch):
    bin_dir = make_fake_bin(tmp_path, "pi", 'print("PONG")')
    prepend_path(monkeypatch, bin_dir)
    rc = gnhf.run_smoke_test(
        agent="pi",
        provider=None,
        model=None,
        path=str(tmp_path),
        timeout_s=10,
        max_retries=1,
        base_backoff=0.05,
        max_backoff=0.1,
    )
    assert rc == gnhf.EXIT_OK


def test_smoke_test_opencode_uses_cwd_not_path_flag(tmp_path, monkeypatch):
    bin_dir = make_fake_bin(
        tmp_path,
        "opencode",
        "import os, sys\n"
        "if '--path' in sys.argv: print('Unrecognized flag: --path'); sys.exit(1)\n"
        "print('PONG' if os.getcwd() == os.path.realpath(os.environ['EXPECT_CWD']) and os.environ.get('PWD') == os.environ['EXPECT_CWD'] else 'WRONG')",
    )
    prepend_path(monkeypatch, bin_dir)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("EXPECT_CWD", str(work))
    rc = gnhf.run_smoke_test(
        agent="opencode",
        provider=None,
        model=None,
        path=str(work),
        timeout_s=10,
        max_retries=1,
        base_backoff=0.05,
        max_backoff=0.1,
    )
    assert rc == gnhf.EXIT_OK


def test_smoke_test_rate_limited_exhausts_retries(tmp_path, monkeypatch):
    bin_dir = make_fake_bin(
        tmp_path,
        "pi",
        'import sys; print(\'{"code":"concurrency_limit"}\'); sys.exit(1)',
    )
    prepend_path(monkeypatch, bin_dir)
    rc = gnhf.run_smoke_test(
        agent="pi",
        provider=None,
        model=None,
        path=str(tmp_path),
        timeout_s=10,
        max_retries=1,
        base_backoff=0.05,
        max_backoff=0.1,
    )
    assert rc == gnhf.EXIT_RATE_LIMITED


def test_smoke_test_ordinary_failure_is_not_rate_limited(tmp_path, monkeypatch):
    bin_dir = make_fake_bin(
        tmp_path,
        "pi",
        'import sys; print("boom: connection refused"); sys.exit(1)',
    )
    prepend_path(monkeypatch, bin_dir)
    rc = gnhf.run_smoke_test(
        agent="pi",
        provider=None,
        model=None,
        path=str(tmp_path),
        timeout_s=10,
        max_retries=1,
        base_backoff=0.05,
        max_backoff=0.1,
    )
    assert rc == gnhf.EXIT_FAIL


# --- launch mode ---

LAUNCH_TUNING = dict(probe=0.3, base_backoff=0.05, max_backoff=0.1, max_429=3, total_backoff_cap=5)


def test_launch_creates_missing_log_dir(tmp_path, kill_on_teardown, capsys):
    log_path = tmp_path / "nested" / "does" / "not" / "exist" / "run.log"
    script = tmp_path / "sleeper.py"
    script.write_text("import time; time.sleep(5)\n")
    rc = gnhf.run_launch(
        cwd=str(tmp_path),
        log_path=str(log_path),
        ttl=30,
        command=[sys.executable, str(script)],
        **LAUNCH_TUNING,
    )
    assert rc == gnhf.EXIT_OK
    assert log_path.exists()
    pid = extract_launched_pid(capsys.readouterr().out)
    if pid:
        kill_on_teardown.append(pid)


def test_launch_rate_limited_immediately_gives_up_at_ceiling(tmp_path):
    script = tmp_path / "always_429.py"
    script.write_text('import sys; print(\'{"code":"concurrency_limit"}\'); sys.exit(1)\n')
    log_path = tmp_path / "run.log"
    rc = gnhf.run_launch(
        cwd=str(tmp_path),
        log_path=str(log_path),
        ttl=30,
        command=[sys.executable, str(script)],
        **LAUNCH_TUNING,
    )
    assert rc == gnhf.EXIT_RATE_LIMITED
    attempts = log_path.read_text().count("gnhf launch attempt")
    assert attempts == LAUNCH_TUNING["max_429"]


def test_launch_survives_after_two_429s(tmp_path, kill_on_teardown, capsys):
    counter_file = tmp_path / "counter"
    script = tmp_path / "flaky.py"
    script.write_text(
        "import sys, pathlib, time\n"
        f"counter_file = pathlib.Path({str(counter_file)!r})\n"
        "n = int(counter_file.read_text()) if counter_file.exists() else 0\n"
        "n += 1\n"
        "counter_file.write_text(str(n))\n"
        "if n <= 2:\n"
        "    print('{\"code\":\"concurrency_limit\"}')\n"
        "    sys.exit(1)\n"
        "time.sleep(10)\n"
    )
    log_path = tmp_path / "run.log"
    rc = gnhf.run_launch(
        cwd=str(tmp_path),
        log_path=str(log_path),
        ttl=30,
        command=[sys.executable, str(script)],
        **LAUNCH_TUNING,
    )
    assert rc == gnhf.EXIT_OK
    assert "concurrency_limit" in log_path.read_text()
    pid = extract_launched_pid(capsys.readouterr().out)
    if pid:
        kill_on_teardown.append(pid)


def test_launch_early_exit_is_not_rate_limited(tmp_path):
    script = tmp_path / "ordinary_fail.py"
    script.write_text('import sys; print("Traceback: boom"); sys.exit(1)\n')
    log_path = tmp_path / "run.log"
    rc = gnhf.run_launch(
        cwd=str(tmp_path),
        log_path=str(log_path),
        ttl=30,
        command=[sys.executable, str(script)],
        **LAUNCH_TUNING,
    )
    assert rc == gnhf.EXIT_EARLY_EXIT
    attempts = log_path.read_text().count("gnhf launch attempt")
    assert attempts == 1


def test_launch_sleep_past_probe_reports_launched_pid(tmp_path, kill_on_teardown, capsys):
    script = tmp_path / "sleeper.py"
    script.write_text("import time; time.sleep(10)\n")
    log_path = tmp_path / "run.log"
    rc = gnhf.run_launch(
        cwd=str(tmp_path),
        log_path=str(log_path),
        ttl=30,
        command=[sys.executable, str(script)],
        **LAUNCH_TUNING,
    )
    assert rc == gnhf.EXIT_OK
    out = capsys.readouterr().out
    assert "LAUNCHED: pid=" in out
    pid = extract_launched_pid(out)
    if pid:
        kill_on_teardown.append(pid)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, *sys.argv[1:]]))
