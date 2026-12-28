import argparse
import hashlib
import json

import pytest

from ctb import arch, cli, credentials, matrix, seal_guard
from ctb.agents import kmet


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(cli, "ARTIFACTS", tmp_path / "artifacts")
    monkeypatch.setattr(cli, "engine_arch", lambda env=None: arch.ARCH)
    return tmp_path


def run_args(**extra):
    base = {
        "round": "r",
        "agents": "kmet",
        "models": "openai",
        "tasks": "html-js-filter",
        "parallel": 1,
        "timeout_multiplier": 0.25,
        "allow_emulation": False,
    }
    return argparse.Namespace(**{**base, **extra})


def test_a_short_token_blocks_the_trial(monkeypatch, tmp_path):
    def short(*_args):
        raise credentials.ExpiringToken("short")

    monkeypatch.setattr(cli, "podman_ready", lambda: True)
    monkeypatch.setattr(cli, "host_env", short)
    trial = matrix.Trial(matrix.AGENTS["kmet"], "openai", "t")
    assert (
        cli.run_trial(trial, tmp_path / "jobs", tmp_path, 0.25) == "blocked kmet__openai__t: short"
    )


def test_a_short_vis_token_blocks_a_kmet_trial_before_harbor(monkeypatch, tmp_path):
    vis = tmp_path / "vis.json"
    vis.write_text(json.dumps({"access_token": "V", "expires_at_ms": credentials.now_ms()}))
    monkeypatch.setattr(credentials, "VIS_CODEX", vis)
    # The Vis refresh request does not renew this token.
    monkeypatch.setattr(credentials.subprocess, "run", lambda *_a, **_k: None)
    monkeypatch.setattr(cli, "podman_ready", lambda *_a: True)

    def harbor(*_a, **_k):
        raise AssertionError("Harbor started with a short token")

    monkeypatch.setattr(cli.subprocess, "Popen", harbor)
    trial = matrix.Trial(matrix.AGENTS["kmet"], "openai", "t")
    line = cli.run_trial(trial, tmp_path / "jobs", tmp_path, 0.25)
    assert line.startswith("blocked kmet__openai__t: ")
    assert not (tmp_path / "jobs" / trial.job).exists()


def test_a_task_marked_alone_runs_with_no_other_trial(root, monkeypatch):
    # Oracle run of 2026-11: the reference solution of kv-live-surgery passed alone (617 ms) and
    # failed its 2 s limit (2367 ms) when one other trial ran on the host.
    import threading
    import time

    active, seen, lock = set(), {}, threading.Lock()

    def trial(t, *_a):
        with lock:
            active.add(t.task)
            for task in active:
                seen.setdefault(task, set()).update(active)
        time.sleep(0.05)
        with lock:
            active.discard(t.task)
        return f"done {t.task}"

    monkeypatch.setattr(cli, "run_trial", trial)
    tasks = "html-js-filter,kv-live-surgery,photonic-waveguide-routing"
    cli.run(run_args(tasks=tasks, parallel=3))
    assert seen["kv-live-surgery"] == {"kv-live-surgery"}
    assert len(seen) == 3


def test_run_records_each_trial_once(root, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(cli, "run_trial", lambda *a: calls.append(a) or "done kmet: reward=1.0")
    cli.run(run_args())
    assert "done kmet" in capsys.readouterr().out and len(calls) == 1
    record = json.loads((root / "jobs/r/ctb-runs.json").read_text())
    assert record[0]["pins"]["kmet"] == kmet.COMMIT and record[0]["parallel"] == 1


def write_result(root, job, reward):
    agent, family, task = job.split("__")
    trial_dir = root / "jobs/r" / job / "t__1"
    trial_dir.mkdir(parents=True)
    result = {
        "task_name": f"terminal-bench/{task}",
        "trial_name": "t__1",
        "started_at": "2026-10-11T10:00:00Z",
        "finished_at": "2026-10-11T10:05:00Z",
        "config": {"agent": {"name": agent, "model_name": cli.MODELS[family]}},
        "verifier_result": {"rewards": {"reward": reward}},
        "agent_result": {"n_input_tokens": 10, "n_cache_tokens": 4, "n_output_tokens": 2},
        "agent_info": {"name": agent, "version": "1.0"},
        "task_checksum": "abc",
    }
    (trial_dir / "result.json").write_text(json.dumps(result))
    return trial_dir / "result.json"


def write_runs(root, dirty):
    (root / "jobs/r").mkdir(parents=True, exist_ok=True)
    (root / "jobs/r/ctb-runs.json").write_text(json.dumps([{"commit": "c", "dirty": dirty}]))


def test_seal_writes_rows_hashes_and_a_digest_once(root):
    write_runs(root, dirty=False)
    write_result(root, "kmet__openai__html-js-filter", 1.0)
    cli.seal(run_args())
    sealed = json.loads((root / "results/r.json").read_text())
    row = sealed["rows"][0]
    assert (row["agent"], row["reward"], row["cache"], row["agent_version"]) == (
        "kmet",
        1.0,
        4,
        "1.0",
    )
    result = root / row["result"]
    assert row["result_sha256"] == hashlib.sha256(result.read_bytes()).hexdigest()
    digest = sealed.pop("digest")
    assert digest == hashlib.sha256(json.dumps(sealed, sort_keys=True).encode()).hexdigest()
    with pytest.raises(SystemExit, match="already sealed"):
        cli.seal(run_args())


def test_seal_lists_all_evidence_so_the_commit_audit_accepts_it(root):
    write_runs(root, dirty=False)
    result = write_result(root, "kmet__openai__html-js-filter", 1.0)
    agent = result.parent / "agent"
    agent.mkdir()
    (agent / ".hidden").write_text("a log")
    (agent / "link").symlink_to(".hidden")
    cli.seal(run_args())
    names = ("results/r.json", "results/r-transcripts-seal.json")
    staged = {name: (root / name).read_bytes() for name in names}
    listed = {f["path"]: f for f in json.loads(staged[names[1]])["files"]}
    assert listed[agent.relative_to(root).as_posix() + "/link"]["target"] == ".hidden"
    assert seal_guard.validate(root, staged, set()) == len(listed)
    (agent / "later.txt").write_text("not in the list")
    with pytest.raises(seal_guard.UnsafeSeal, match="omits a trial file"):
        seal_guard.validate(root, staged, set())


def test_seal_refuses_missing_trials_and_dirty_runs(root):
    write_runs(root, dirty=False)
    with pytest.raises(SystemExit, match="1 trials have no result"):
        cli.seal(run_args())
    write_runs(root, dirty=True)
    write_result(root, "kmet__openai__html-js-filter", 0.0)
    with pytest.raises(SystemExit, match="clean harness commit"):
        cli.seal(run_args())


def test_rows_read_the_trials_of_a_round_and_skip_job_results(root):
    write_result(root, "kmet__openai__html-js-filter", 1.0)
    (root / "jobs/r/kmet__openai__html-js-filter/result.json").write_text('{"stats": {}}')
    assert cli.rows(root / "jobs/r") == [
        {
            "agent": "kmet",
            "model": "openai/gpt-6.2-sol",
            "task": "terminal-bench/html-js-filter",
            "reward": 1.0,
            "error": None,
            "input": 10,
            "output": 2,
        }
    ]
    assert cli.rows(root / "jobs/missing") == []


def test_summary_counts_the_level_of_a_dataset_task_name(root, capsys):
    write_result(root, "kmet__openai__html-js-filter", 1.0)
    cli.summary(argparse.Namespace(round="r", json=None))
    columns = capsys.readouterr().out.splitlines()[1].split()
    assert columns[:3] == ["kmet", "openai/gpt-6.2-sol", "1/1"]
    assert sorted(columns[3:5]) == ["0/0", "1/1"]


def test_run_trial_needs_podman(root, monkeypatch):
    monkeypatch.setattr(cli, "podman_ready", lambda env=None: False)
    trial = matrix.Trial(matrix.AGENTS["codex"], "openai", "t")
    with pytest.raises(cli.PodmanDown, match="not reachable"):
        cli.run_trial(trial, root / "jobs", root, 0.25)


def test_run_trial_drops_a_job_when_podman_stops_during_it(root, monkeypatch):
    probes = iter([True, False])
    monkeypatch.setattr(cli, "podman_ready", lambda env=None: next(probes))
    monkeypatch.setattr(cli, "host_env", lambda *a: {})
    monkeypatch.setattr(cli, "harbor_command", lambda *a: ["true"])
    monkeypatch.setattr(cli, "hard_limit", lambda *a: 60)
    trial = matrix.Trial(matrix.AGENTS["codex"], "openai", "t")
    (root / "jobs" / trial.job / "t__1").mkdir(parents=True)
    with pytest.raises(cli.PodmanDown, match="stopped during"):
        cli.run_trial(trial, root / "jobs", root, 0.25)
    assert not (root / "jobs" / trial.job).exists()


def test_run_stops_with_a_message_when_podman_is_down(root, monkeypatch):
    def down(*_):
        raise cli.PodmanDown("Podman is not reachable")

    monkeypatch.setattr(cli, "run_trial", down)
    with pytest.raises(SystemExit, match="not reachable"):
        cli.run(run_args())


def test_hard_limit_adds_every_task_timeout_and_a_margin(tmp_path, monkeypatch):
    task = tmp_path / "t"
    task.mkdir()
    (task / "task.toml").write_text(
        "[agent]\ntimeout_sec = 28800.0\n"
        "[verifier]\ntimeout_sec = 300.0\n"
        "[verifier.environment]\nbuild_timeout_sec = 600.0\n"
        "[environment]\nbuild_timeout_sec = 600.0\n"
    )
    monkeypatch.setattr(cli, "DATASET", tmp_path)
    setup = cli.AGENT_SETUP_TIMEOUT_S * cli.SETUP_MULTIPLIER
    assert cli.hard_limit("t", 0.25) == 7200 + 300 + 600 + 600 + setup + cli.HARD_LIMIT_MARGIN_S


def test_run_trial_stops_a_trial_that_harbor_does_not_stop(root, monkeypatch):
    # The baseline round of 2026-10-11 ran samizdat 50 minutes past its 2 h agent timeout.
    removed = []
    monkeypatch.setattr(cli, "podman_ready", lambda env=None: True)
    monkeypatch.setattr(cli, "host_env", lambda *a: {})
    monkeypatch.setattr(cli, "harbor_command", lambda *a: ["sh", "-c", "sleep 30 & wait"])
    monkeypatch.setattr(cli, "hard_limit", lambda *a: 0.5)
    monkeypatch.setattr(cli, "remove_containers", lambda job, env: removed.append(job.name))
    trial = matrix.Trial(matrix.AGENTS["samizdat"], "openai", "t")
    line = cli.run_trial(trial, root / "jobs", root, 0.25)
    assert line.startswith(f"done {trial.job}: exit=timeout reward=None")
    assert removed == [trial.job]
    error = cli.trial_result(root / "jobs", trial)["exception_info"]
    assert error["exception_type"] == "HarnessTimeoutError"
    found = cli.harbor_trial(root / "jobs", trial)
    assert (found.agent, found.model, found.reward, found.error) == (
        "samizdat",
        cli.MODELS["openai"],
        None,
        "HarnessTimeoutError",
    )


def test_run_trial_keeps_a_result_that_harbor_wrote_while_stopping(root, monkeypatch):
    trial = matrix.Trial(matrix.AGENTS["samizdat"], "openai", "t")
    own = root / "jobs" / trial.job / "t__1"
    write = f"mkdir -p {own} && echo '{{\"verifier_result\": null}}' > {own}/result.json"
    monkeypatch.setattr(cli, "podman_ready", lambda env=None: True)
    monkeypatch.setattr(cli, "host_env", lambda *a: {})
    monkeypatch.setattr(cli, "harbor_command", lambda *a: ["sh", "-c", f"{write}; sleep 30"])
    monkeypatch.setattr(cli, "hard_limit", lambda *a: 1)
    monkeypatch.setattr(cli, "remove_containers", lambda job, env: None)
    cli.run_trial(trial, root / "jobs", root, 0.25)
    assert not (root / "jobs" / trial.job / cli.TIMEOUT_DIR).exists()
