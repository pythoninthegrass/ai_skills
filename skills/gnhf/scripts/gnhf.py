#!/usr/bin/env -S uv run --script

# /// script
# requires-python = ">=3.13,<3.14"
# dependencies = [
#     "python-decouple>=3.8",
# ]
# [tool.uv]
# exclude-newer = "2026-10-01T00:00:00Z"
# ///

# pyright: reportMissingImports=false

"""
Usage:
    gnhf.py -s <pi|opencode> [smoke-test options]
    gnhf.py -L [--aperture-url URL] [--filter REGEX] [--include-passthrough]
    gnhf.py -l [launch options] -- <agent command...>
    gnhf.py -W <pid> -C <cwd> -o <log> [--max-repeat N] [--watch-interval S]

Args:
    -s, --smoke-test AGENT   verify AGENT can reach its model (default
                             aperture/qwen4-35b-a3b) and produce a real response
    -L, --list-models        list the local (self-hosted) models the aperture endpoint
                             serves now, to present as options when the default
                             fails; hosted vendor passthroughs need --include-passthrough
    -l, --launch             run AGENT COMMAND detached, bounded by --ttl,
                             with a probe window and 429 backoff/retry; a pi launch
                             also starts a watcher (see -W) unless --max-repeat is 0
    -W, --watch PID          kill PID's process group when its pi session repeats one
                             command --max-repeat times (default 30; 0 disables)

Note:
    Exit codes are shared across both modes:
      0  OK             -- PASS: / LAUNCHED:
      1  FAIL           -- unreachable, wrong reply, agent missing
      2  usage error
      3  RATE_LIMITED   -- 429s persisted past the retry ceiling
      4  EARLY_EXIT     -- died inside the probe window, not a 429
      5  LOOP_KILLED    -- watcher stopped an agent repeating one command

    Codes 3 and 4 both mean the task never got a turn. Neither is ever a task
    verdict (BAILED/DONE) -- see SKILL.md step 5.

    Defaults for every tunable below are resolved through python-decouple:
    CLI flag > process env > skills/gnhf/.env > hardcoded default. See
    .env.example for the full list of GNHF_* names.
"""

import argparse
import collections
import contextlib
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from decouple import Config, RepositoryEmpty, RepositoryEnv
from pathlib import Path

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2
EXIT_RATE_LIMITED = 3
EXIT_EARLY_EXIT = 4
EXIT_LOOP_KILLED = 5

SMOKE_TEST_PROMPT = "Reply with exactly this one word and nothing else: PONG"

# Used when neither a flag, the environment nor .env names a model; set GNHF_MODEL= (empty) to use the CLI's own default.
DEFAULT_PROVIDER = "aperture"
DEFAULT_MODEL = "qwen4-35b-a3b"

RATE_LIMIT_PATTERNS = [
    re.compile(r'"code"\s*:\s*"concurrency_limit"'),
    re.compile(r"rate_limit_error", re.IGNORECASE),
    re.compile(r"\b(?:status|http)\b[^\n]{0,10}\b429\b", re.IGNORECASE),
    re.compile(r"\b429\b[^\n]{0,20}\btoo many requests\b", re.IGNORECASE),
]

SCRIPT_DIR = Path(__file__).resolve().parent
ENV_FILE = SCRIPT_DIR.parent / ".env"  # skills/gnhf/.env, not cwd-relative


def load_config(env_file):
    """Build a decouple Config that reads process env, then env_file if it
    exists. Deliberately not decouple's AutoConfig singleton -- that searches
    upward from cwd for a .env, which would pick up an unrelated one from
    whatever task worktree this script happens to be running in."""
    if env_file is not None and Path(env_file).exists():
        return Config(RepositoryEnv(str(env_file)))
    return Config(RepositoryEmpty())


config = load_config(ENV_FILE)

TTL_DEFAULT = config("GNHF_TTL", default=10800, cast=int)
PROBE_DEFAULT = config("GNHF_PROBE", default=25, cast=float)
BASE_BACKOFF_DEFAULT = config("GNHF_BASE_BACKOFF", default=75, cast=float)
MAX_BACKOFF_DEFAULT = config("GNHF_MAX_BACKOFF", default=900, cast=float)
MAX_429_DEFAULT = config("GNHF_MAX_429", default=6, cast=int)
TOTAL_BACKOFF_CAP_DEFAULT = config("GNHF_TOTAL_BACKOFF_CAP", default=2700, cast=float)
MAX_REPEAT_DEFAULT = config("GNHF_MAX_REPEAT", default=30, cast=int)
WATCH_INTERVAL_DEFAULT = config("GNHF_WATCH_INTERVAL", default=30, cast=float)
TIMEOUT_DEFAULT = config("GNHF_TIMEOUT", default=300, cast=int)
MAX_RETRIES_DEFAULT = config("GNHF_MAX_RETRIES", default=2, cast=int)
PROVIDER_DEFAULT = config("GNHF_PROVIDER", default=DEFAULT_PROVIDER)
MODEL_DEFAULT = config("GNHF_MODEL", default=DEFAULT_MODEL)
APERTURE_URL_DEFAULT = config("GNHF_APERTURE_URL", default="http://ai/v1")

PROBE_POLL_INTERVAL = 0.05


def is_rate_limited(text):
    return any(pattern.search(text) for pattern in RATE_LIMIT_PATTERNS)


def _raw_backoff(attempt, base, cap):
    return min(base * (2 ** (attempt - 1)), cap)


def backoff_delay(attempt, base, cap):
    return _raw_backoff(attempt, base, cap) * random.uniform(0.8, 1.2)


def print_tail(text, n):
    for line in text.splitlines()[-n:]:
        print(line, file=sys.stderr)


def parse_args(argv):
    if "--" in argv:
        idx = argv.index("--")
        main_argv, launch_cmd = argv[:idx], argv[idx + 1 :]
    else:
        main_argv, launch_cmd = argv, []

    parser = argparse.ArgumentParser(
        prog="gnhf.py",
        description="Smoke-test or launch an agent CLI against aperture, "
        "surviving 429 concurrency-limit contention instead of failing on it.",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("-s", "--smoke-test", metavar="AGENT", choices=["pi", "opencode"])
    mode.add_argument("-l", "--launch", action="store_true")
    mode.add_argument("-L", "--list-models", action="store_true")
    mode.add_argument("-W", "--watch", type=int, metavar="PID")

    # smoke-test options
    parser.add_argument("-P", "--provider", default=PROVIDER_DEFAULT)
    parser.add_argument("-m", "--model", default=MODEL_DEFAULT)
    parser.add_argument("-d", "--path", default=None)
    parser.add_argument("-u", "--aperture-url", default=APERTURE_URL_DEFAULT)
    parser.add_argument("-f", "--filter", default=None, help="regex to narrow --list-models output (case-insensitive)")
    parser.add_argument(
        "--include-passthrough", action="store_true", help="also list hosted vendor models (Anthropic, OpenAI, ...)"
    )
    parser.add_argument("-t", "--timeout", type=int, default=TIMEOUT_DEFAULT)
    parser.add_argument("-r", "--max-retries", type=int, default=MAX_RETRIES_DEFAULT)

    # launch options
    parser.add_argument("-C", "--cwd", default=None)
    parser.add_argument("-o", "--log", default=None)
    parser.add_argument("-T", "--ttl", type=int, default=TTL_DEFAULT)
    parser.add_argument("-p", "--probe", type=float, default=PROBE_DEFAULT)
    parser.add_argument("-b", "--base-backoff", type=float, default=BASE_BACKOFF_DEFAULT)
    parser.add_argument("-B", "--max-backoff", type=float, default=MAX_BACKOFF_DEFAULT)
    parser.add_argument("-n", "--max-429", type=int, default=MAX_429_DEFAULT)
    parser.add_argument("-c", "--total-backoff-cap", type=float, default=TOTAL_BACKOFF_CAP_DEFAULT)
    parser.add_argument("--max-repeat", type=int, default=MAX_REPEAT_DEFAULT)

    # watch options
    parser.add_argument("--since", type=float, default=0.0)
    parser.add_argument("--watch-interval", type=float, default=WATCH_INTERVAL_DEFAULT)

    args = parser.parse_args(main_argv)
    args.launch_cmd = launch_cmd

    if args.launch:
        if not launch_cmd:
            parser.error("--launch requires a command after --")
        if not args.cwd or not args.log:
            parser.error("--launch requires --cwd and --log")

    if args.watch is not None and (not args.cwd or not args.log):
        parser.error("--watch requires --cwd and --log")

    return args


def qualify_model(provider, model):
    """opencode names a model provider/model; pi takes the provider as a separate flag."""
    if not model or not provider or "/" in model:
        return model
    return f"{provider}/{model}"


def with_model_flags(command, provider, model):
    """Add the resolved model to a pi or opencode launch command that names none, so the run never falls back to the CLI's own default."""
    if not command or not model:
        return command
    agent = Path(command[0]).name
    if agent not in ("pi", "opencode"):
        return command
    if any(arg in ("--model", "-m", "--models") or arg.startswith("--model=") for arg in command):
        return command
    if agent == "pi":
        return (
            [command[0], "--provider", provider, "--model", model, *command[1:]]
            if provider
            else [command[0], "--model", model, *command[1:]]
        )
    split = 2 if command[1:2] == ["run"] else 1
    return [*command[:split], "--model", qualify_model(provider, model), *command[split:]]


def fetch_models(base_url, timeout_s=10):
    with urllib.request.urlopen(f"{base_url.rstrip('/')}/models", timeout=timeout_s) as response:
        return json.load(response)["data"]


def list_models(base_url, timeout_s=10):
    return [entry["id"] for entry in fetch_models(base_url, timeout_s)]


def provider_name(entry):
    return ((entry.get("metadata") or {}).get("provider") or {}).get("name") or ""


def is_local(entry):
    """Self-hosted models carry a host marker in the provider name ('... @ mf (vLLM)'); vendor passthroughs do not."""
    return " @ " in provider_name(entry)


def run_list_models(base_url, timeout_s=10, pattern=None, include_passthrough=False):
    try:
        entries = fetch_models(base_url, timeout_s)
    except (OSError, ValueError, KeyError) as exc:
        print(f"FAIL: cannot list models at {base_url}: {exc}")
        return EXIT_FAIL
    total = len(entries)
    local = [entry for entry in entries if is_local(entry)]
    passthrough = [entry for entry in entries if not is_local(entry)]
    if pattern:
        matches = lambda entry: re.search(pattern, entry["id"], re.IGNORECASE)  # noqa: E731
        local = [entry for entry in local if matches(entry)]
        passthrough = [entry for entry in passthrough if matches(entry)]
    print(f"SERVED: {len(local)} local of {total} models at {base_url}")
    if local:
        for entry in local:
            print(f"  {entry['id']}  ({provider_name(entry)})")
    else:
        print("  no local models found")
    if include_passthrough:
        for entry in passthrough:
            print(f"  {entry['id']}  ({provider_name(entry) or 'hosted passthrough'}, hosted)")
    elif passthrough:
        print(f"  ({len(passthrough)} hosted passthrough models hidden; --include-passthrough shows them)")
    return EXIT_OK


def build_smoke_cmd(agent, provider, model):
    if agent == "pi":
        if not shutil.which("pi"):
            return None, "FAIL: pi is not on PATH"
        cmd = ["pi"]
        if provider:
            cmd += ["--provider", provider]
        if model:
            cmd += ["--model", model]
        cmd += ["-p", SMOKE_TEST_PROMPT, "--no-session"]
        return cmd, None
    if agent == "opencode":
        if not shutil.which("opencode"):
            return None, "FAIL: opencode is not on PATH"
        cmd = ["opencode", "run", SMOKE_TEST_PROMPT]
        if model:
            cmd += ["--model", qualify_model(provider, model)]
        return cmd, None
    return None, f"Unknown agent: {agent} (expected 'pi' or 'opencode')"


def run_with_timeout(cmd, timeout_s, cwd=None):
    start = time.monotonic()
    # opencode run resolves its working directory from $PWD before the process cwd
    env = {**os.environ, "PWD": str(cwd)} if cwd else None
    try:
        proc = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout_s, text=True, cwd=cwd, env=env
        )
        rc, output = proc.returncode, proc.stdout
    except subprocess.TimeoutExpired as exc:
        rc = 124
        output = exc.output if isinstance(exc.output, str) else (exc.output or b"").decode(errors="replace")
    return rc, time.monotonic() - start, output


def run_smoke_test(agent, provider, model, path, timeout_s, max_retries, base_backoff, max_backoff):
    cmd, err = build_smoke_cmd(agent, provider, model)
    if cmd is None:
        print(err, file=sys.stderr)
        return EXIT_FAIL

    attempt = 0
    while True:
        attempt += 1
        print(f"Running: {' '.join(cmd)} (timeout {timeout_s}s)", file=sys.stderr)
        rc, elapsed, output = run_with_timeout(cmd, timeout_s, cwd=path)

        if rc == 124:
            print(f"FAIL: timed out after {timeout_s}s waiting for a response", file=sys.stderr)
            print("--- last output ---", file=sys.stderr)
            print_tail(output, 40)
            return EXIT_FAIL

        if rc != 0:
            if is_rate_limited(output):
                if attempt > max_retries:
                    print(f"RATE_LIMITED: {agent} still rate-limited after {attempt} attempts", file=sys.stderr)
                    print("--- output ---", file=sys.stderr)
                    print_tail(output, 60)
                    return EXIT_RATE_LIMITED
                delay = backoff_delay(attempt, base_backoff, max_backoff)
                print(f"RATE_LIMITED: attempt {attempt}, retrying in {delay:.0f}s", file=sys.stderr)
                time.sleep(delay)
                continue
            print(f"FAIL: {agent} exited with status {rc} after {elapsed:.0f}s", file=sys.stderr)
            print("--- output ---", file=sys.stderr)
            print_tail(output, 60)
            return EXIT_FAIL

        if re.search(r"pong", output, re.IGNORECASE):
            print(f"PASS: {agent} responded correctly in {elapsed:.0f}s")
            return EXIT_OK

        print(f"FAIL: {agent} ran without error but did not return the expected reply", file=sys.stderr)
        print("--- output ---", file=sys.stderr)
        print_tail(output, 60)
        return EXIT_FAIL


def _kill_process_group(proc):
    try:
        pgid = os.getpgid(proc.pid)
    except ProcessLookupError:
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
        proc.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pgid, signal.SIGKILL)


def normalize_command(command):
    """Collapse digits so commands that differ only by a number count as the same command."""
    return re.sub(r"\d+", "N", command).strip()


def top_repeat(commands):
    """Return the most repeated normalized command and its count, or ("", 0) for none."""
    counts = collections.Counter(normalize_command(c) for c in commands)
    return counts.most_common(1)[0] if counts else ("", 0)


def pi_session_dir(cwd, sessions_root=None):
    """Return the directory where pi keeps sessions started from cwd."""
    root = Path(sessions_root) if sessions_root is not None else Path.home() / ".pi" / "agent" / "sessions"
    return root / ("--" + str(cwd).strip("/").replace("/", "-") + "--")


def session_commands(jsonl):
    """Return the bash commands an assistant issued in a pi session file."""
    commands = []
    for line in Path(jsonl).read_text(errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        message = entry.get("message") or {}
        if entry.get("type") != "message" or message.get("role") != "assistant":
            continue
        for block in message.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "toolCall":
                command = (block.get("arguments") or {}).get("command")
                if command:
                    commands.append(command)
    return commands


def find_loop(cwd, since, max_repeat, sessions_root=None):
    """Return (command, count) when the newest session since `since` repeated one command max_repeat times, else None."""
    sessions = [p for p in pi_session_dir(cwd, sessions_root).glob("*.jsonl") if p.stat().st_mtime >= since]
    if not sessions:
        return None
    command, count = top_repeat(session_commands(max(sessions, key=lambda p: p.stat().st_mtime)))
    return (command, count) if count >= max_repeat else None


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def run_watch(pid, cwd, since, max_repeat, interval, log_path, sessions_root=None):
    """Kill the agent's process group when its session repeats one command max_repeat times; exit quietly once it ends."""
    while _pid_alive(pid):
        loop = find_loop(cwd, since, max_repeat, sessions_root)
        if loop:
            command, count = loop
            message = f"LOOP_KILLED: pid={pid} repeated x{count}: {command[:80]!r}"
            with open(log_path, "a") as logf:
                logf.write(f"\n{message}\n")
            print(message, file=sys.stderr)
            with contextlib.suppress(ProcessLookupError, PermissionError):
                pgid = os.getpgid(pid)
                os.killpg(pgid, signal.SIGTERM)
                time.sleep(2)
                os.killpg(pgid, signal.SIGKILL)
            return EXIT_LOOP_KILLED
        time.sleep(interval)
    return EXIT_OK


def watch_command(pid, cwd, log_path, since, max_repeat, interval):
    return [
        sys.executable,
        str(Path(__file__).resolve()),
        "-W",
        str(pid),
        "-C",
        str(cwd),
        "-o",
        str(log_path),
        "--since",
        str(since),
        "--max-repeat",
        str(max_repeat),
        "--watch-interval",
        str(interval),
    ]


def spawn_watcher(pid, cwd, log_path, since, max_repeat, interval):
    subprocess.Popen(
        watch_command(pid, cwd, log_path, since, max_repeat, interval),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def run_launch(
    cwd,
    log_path,
    ttl,
    probe,
    base_backoff,
    max_backoff,
    max_429,
    total_backoff_cap,
    command,
    max_repeat=0,
    watch_interval=WATCH_INTERVAL_DEFAULT,
):
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    attempt = 0
    total_backoff = 0.0
    started = time.time()

    with open(log_path, "a") as logf:
        while True:
            attempt += 1
            logf.write(f"\n--- gnhf launch attempt {attempt} at {datetime.now().isoformat()} ---\n")
            logf.flush()
            attempt_offset = logf.tell()

            full_cmd = ["timeout", str(ttl), *command]
            proc = subprocess.Popen(full_cmd, cwd=cwd, stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)

            def attempt_output():
                with open(log_path, errors="replace") as f:
                    f.seek(attempt_offset)
                    return f.read()

            rate_limited = False
            exited_early = False
            deadline = time.monotonic() + probe
            while time.monotonic() < deadline:
                time.sleep(PROBE_POLL_INTERVAL)
                if is_rate_limited(attempt_output()):
                    rate_limited = True
                    break
                if proc.poll() is not None:
                    exited_early = True
                    break

            if not rate_limited and not exited_early and proc.poll() is not None:
                if is_rate_limited(attempt_output()):
                    rate_limited = True
                else:
                    exited_early = True

            if rate_limited:
                _kill_process_group(proc)
                if attempt >= max_429 or total_backoff >= total_backoff_cap:
                    print(
                        f"RATE_LIMITED: gave up after {attempt} attempts, {total_backoff:.0f}s of backoff",
                        file=sys.stderr,
                    )
                    return EXIT_RATE_LIMITED
                delay = backoff_delay(attempt, base_backoff, max_backoff)
                total_backoff += delay
                print(f"RATE_LIMITED: attempt {attempt}, backing off {delay:.0f}s", file=sys.stderr)
                time.sleep(delay)
                continue

            if exited_early:
                print(
                    f"EARLY_EXIT: process exited during the {probe}s probe window, not rate-limited -- a real dispatch failure",
                    file=sys.stderr,
                )
                return EXIT_EARLY_EXIT

            if max_repeat > 0 and Path(command[0]).name == "pi":
                spawn_watcher(proc.pid, cwd, log_path, started, max_repeat, watch_interval)
            ttl_expires = (datetime.now() + timedelta(seconds=max(ttl - probe, 0))).isoformat()
            print(f"LAUNCHED: pid={proc.pid} attempt={attempt} ttl_expires={ttl_expires}")
            return EXIT_OK


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)

    if args.list_models:
        return run_list_models(args.aperture_url, pattern=args.filter, include_passthrough=args.include_passthrough)

    if args.watch is not None:
        return run_watch(args.watch, args.cwd, args.since, args.max_repeat, args.watch_interval, args.log)

    if args.launch:
        return run_launch(
            cwd=args.cwd,
            log_path=args.log,
            ttl=args.ttl,
            probe=args.probe,
            base_backoff=args.base_backoff,
            max_backoff=args.max_backoff,
            max_429=args.max_429,
            total_backoff_cap=args.total_backoff_cap,
            command=with_model_flags(args.launch_cmd, args.provider, args.model),
            max_repeat=args.max_repeat,
            watch_interval=args.watch_interval,
        )

    return run_smoke_test(
        agent=args.smoke_test,
        provider=args.provider,
        model=args.model,
        path=args.path,
        timeout_s=args.timeout,
        max_retries=args.max_retries,
        base_backoff=BASE_BACKOFF_DEFAULT,
        max_backoff=MAX_BACKOFF_DEFAULT,
    )


if __name__ == "__main__":
    sys.exit(main())
