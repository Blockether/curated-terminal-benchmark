import argparse
import asyncio
import hashlib
import io
import json
import shlex
import subprocess
import tarfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from harbor.models.agent.context import AgentContext

from ctb import arch, cli, credentials
from ctb.agents import vis
from ctb.agents.kmet import Kmet, KmetEvalOnly
from ctb.agents.opencode import (
    LOCAL_DATA,
    OpenCode,
    OpenCodeHangError,
    has_final_answer,
    opencode_auth_json,
    processes_command,
    session_id,
    stop_command,
    stopped_error,
    watchdog_verdict,
)
from ctb.agents.pi import Pi, PiShellOnly, pi_auth_json
from ctb.agents.vis import Vis, VisPromptCheck, VisPromptFull, VisSolo, VisTeam
from ctb.agents.wisp import Wisp
from ctb.cli import harbor_command
from ctb.matrix import AGENTS, Trial


def agent(cls, model, logs=Path("/tmp/ctb-test-logs")):
    return cls(logs_dir=logs, model_name=model)


def test_vis_team_uses_the_gateway_path_with_council_on():
    team = agent(VisTeam, "openai/gpt-6.2-sol").command("do 'it'")
    solo = agent(VisSolo, "openai/gpt-6.2-sol").command("x")
    assert "--name team --persist --toggles verbosity=low,council=true,subagents=true" in team
    assert "--db :memory" not in team
    assert "openai-codex/gpt-6.2-sol --reasoning-effort medium" in team
    assert "--name solo --db :memory --toggles verbosity=low,council=false" in solo
    assert "openai-codex/gpt-6.2-sol" in solo
    assert "--trajectory /logs/agent/trajectory.json --full-trace-json-stream" in solo
    assert "'do '\"'\"'it'\"'\"''" in team


BUILD = {
    "repo": "Blockether/vis",
    "run_id": 7,
    "commit": "a" * 40,
    "asset": "vis-agent-linux-x64.tar.gz",
}


def bundle_bytes(commit):
    """A gzip tar with only the build stamp of a Vis bundle."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        data = f"0.0.0 {commit} main 2026-01-01T00:00:00Z\n".encode()
        info = tarfile.TarInfo("./vis-agent-native.build")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def write_settings(path, build, profiles):
    lines = ["[build]"] + [f"{key} = {json.dumps(value)}" for key, value in build.items()]
    for name, profile in profiles.items():
        lines.append(f"[profiles.{name}]")
        lines += [f"{key} = {value}" for key, value in profile.items()]
    path.write_text("\n".join(lines) + "\n")


@pytest.fixture
def pinned(tmp_path, monkeypatch):
    """A profiles.toml with a pinned fixture bundle under a temporary artifacts/."""
    data = bundle_bytes(BUILD["commit"])
    build = {**BUILD, "sha256": hashlib.sha256(data).hexdigest()}
    profiles = {
        "solo": {"persist": "false"},
        "lean": {
            "persist": "false",
            "effort": '"high"',
            "extensions": "[]",
            "toggles": '{ council = false, fold_hints = "off" }',
            "config": '{ providers = [{ id = "openai-codex", timeout_s = 9 }] }',
        },
    }
    write_settings(tmp_path / "profiles.toml", build, profiles)
    monkeypatch.setattr(vis, "SETTINGS", tmp_path / "profiles.toml")
    monkeypatch.setattr(vis, "ARTIFACTS", tmp_path / "artifacts")
    return build, data


def test_vis_profile_kwarg_sets_every_switch(pinned):
    lean = VisSolo(logs_dir=Path("/tmp/l"), model_name="openai/gpt-6.2-sol", profile="lean")
    command = lean.command("x")
    assert (
        "--name lean --db :memory --toggles verbosity=low,council=false,fold_hints=off" in command
    )
    assert "--extensions none --model openai-codex/gpt-6.2-sol --reasoning-effort high" in command
    config = json.loads(command.split("printf %s ", 1)[1].split(" > ", 1)[0].strip("'"))
    # The overlay replaces a list; it merges only tables.
    assert config["providers"] == [{"id": "openai-codex", "timeout_s": 9}]
    assert config["default_model"] == "gpt-6.2-sol"
    with pytest.raises(ValueError, match="Unknown Vis profile 'nope'; use one of lean, solo"):
        VisSolo(logs_dir=Path("/tmp/l"), model_name="openai/gpt-6.2-sol", profile="nope")


def test_vis_profile_build_pins_its_own_build(pinned):
    build, _ = pinned
    vis.SETTINGS.write_text(
        vis.SETTINGS.read_text()
        + "[profiles.next]\npersist = true\n"
        + f'build = {{ run_id = 43, commit = "{"b" * 40}", sha256 = "c" }}\n'
    )
    model = "openai/gpt-6.2-sol"
    later = VisSolo(logs_dir=Path("/tmp/l"), model_name=model, profile="next")
    assert (later.build["run_id"], later.build["commit"]) == (43, "b" * 40)
    assert later.build["asset"] == build["asset"]
    assert later.ARCHIVE.parts[-2] == "43"
    assert VisSolo(logs_dir=Path("/tmp/l"), model_name=model).build == build
    assert [pin["run_id"] for pin in vis.builds()] == [build["run_id"], 43]


def test_vis_arms_use_the_task_python_and_keep_the_task_text():
    team = agent(VisTeam, "openai/gpt-6.2-sol").command("do 'it'")
    solo = agent(VisSolo, "openai/gpt-6.2-sol").command("x")
    for command in (team, solo):
        config = json.loads(command.split("printf %s ", 1)[1].split(" > ", 1)[0].strip("'"))
        assert config["python"]["environment"] == "project"
        # A py tool must not install packages into the task container.
        assert config["python"]["dependency_sync"] == "never"
        assert 'export PATH=/installed-agent:"$PATH" && /installed-agent/vis-agent' in command
    # Subagents resolve toggles from the configuration, not from --toggles.
    team_config = json.loads(team.split("printf %s ", 1)[1].split(" > ", 1)[0].strip("'"))
    assert team_config["toggles"]["subagents"] is True
    # Profiles without a note keep the task text as it is, after -p.
    assert "-p -- x >" in solo
    names = [AGENTS[name].harbor.rpartition(":")[2] for name in vis.AGENT_PROFILES]
    assert names == ["VisSolo", "VisTeam", "Vis", "VisPromptFull", "VisPromptCheck"]
    assert set(vis.AGENT_PROFILES.values()) <= set(vis.settings()["profiles"])


def test_vis_of_today_sets_the_effort_in_its_configuration():
    arms = {"prompt-full": VisPromptFull, "prompt-short": Vis, "prompt-check": VisPromptCheck}
    commands = [agent(cls, "openai/gpt-6.2-sol").command("do 'it'") for cls in arms.values()]
    for name, command in zip(arms, commands, strict=True):
        config = json.loads(command.split("printf %s ", 1)[1].split(" > ", 1)[0].strip("'"))
        # `balanced` is medium for GPT. This Vis refuses --reasoning-effort and the JSON trace.
        assert config["providers"] == [{"id": "openai-codex", "reasoning_level": "balanced"}]
        assert "--reasoning-effort" not in command and "--full-trace" not in command
        assert (
            f"vis-agent-native -p --json --name {name} --model openai-codex/gpt-6.2-sol" in command
        )
        # The status of the run is the status of the trial, not that of the gateway stop.
        assert command.index("status=$?") < command.index("gateway stop")
        assert command.endswith("exit $status")
    # The arms differ only in the build, which has the prompt.
    assert commands[0].replace("prompt-full", "prompt-short") == commands[1]
    assert commands[0].replace("prompt-full", "prompt-check") == commands[2]


def test_vis_of_today_brings_its_c_library_for_an_older_image(monkeypatch, tmp_path):
    monkeypatch.setattr(vis, "check", lambda *_: None)
    vis_agent = agent(Vis, "openai/gpt-6.2-sol", tmp_path)
    vis_agent.build = {**vis_agent.build, "run_id": 7}
    monkeypatch.setattr(vis, "ARTIFACTS", tmp_path)
    vis_agent.ARCHIVE = vis.archive(vis_agent.build)
    vis_agent.ARCHIVE.parent.mkdir(parents=True)
    vis_agent.ARCHIVE.write_bytes(b"bundle")
    vis_agent.exec_as_root = AsyncMock()
    vis_agent._get_system_package_manager = AsyncMock(return_value="apt-get")
    environment = AsyncMock()
    with pytest.raises(FileNotFoundError, match="Missing Vis C library"):
        asyncio.run(vis_agent.install(environment))
    environment.upload_file.assert_not_awaited()
    glibc = vis.glibc_archive(vis_agent.build)
    assert glibc != vis_agent.ARCHIVE
    glibc.write_bytes(b"glibc")
    asyncio.run(vis_agent.install(environment))
    uploads = [call.args for call in environment.upload_file.await_args_list]
    assert uploads == [
        (vis_agent.ARCHIVE, "/tmp/ctb-agent.tar.gz"),
        (glibc, "/tmp/ctb-glibc.tar.gz"),
    ]
    # The bundle goes first, so the programs that load the new C library replace the old ones.
    unpack = vis_agent.exec_as_root.await_args_list[-1].kwargs["command"]
    assert unpack == vis.GLIBC_UNPACK


@pytest.mark.parametrize(("have", "unpacks"), [("2.36", True), ("2.39", False), ("2.41", False)])
def test_vis_replaces_the_c_library_only_when_it_is_too_old(have, unpacks):
    stubs = f"getconf() {{ echo glibc {have}; }}; tar() {{ echo unpack; }}; chmod() {{ :; }}; rm() {{ :; }}; "
    run = subprocess.run(
        ["bash", "-c", stubs + vis.GLIBC_UNPACK], capture_output=True, text=True, check=True
    )
    assert run.stdout == ("unpack\n" if unpacks else "")


def test_vis_of_today_reads_the_totals_of_its_result(tmp_path):
    context = AgentContext()
    vis_agent = agent(Vis, "openai/gpt-6.2-sol", tmp_path)
    vis_agent.populate_context_post_run(context)
    assert context.n_input_tokens is None
    result = {
        "status": "completed",
        "iteration_count": 2,
        "tokens": {"input": 30, "cached": 20, "output": 5},
        "cost": {"total_cost": 0.5},
    }
    (tmp_path / "vis-result.json").write_text(json.dumps(result))
    vis_agent.populate_context_post_run(context)
    assert (context.n_input_tokens, context.n_cache_tokens, context.n_output_tokens) == (30, 20, 5)
    assert context.metadata["vis"]["estimated_metered_api_cost_usd"] == 0.5
    assert context.cost_usd is None


def test_vis_instruction_note_goes_after_the_task(pinned):
    note = "Use Council subagents for this task: delegate independent parts with council.run."
    vis.SETTINGS.write_text(
        vis.SETTINGS.read_text()
        + f"[profiles.noted]\npersist = true\ninstruction_note = {json.dumps(note)}\n"
    )
    noted = VisSolo(logs_dir=Path("/tmp/l"), model_name="openai/gpt-6.2-sol", profile="noted")
    expected = shlex.quote(f"do 'it'\n\n{note}")
    assert f"-- {expected} >" in noted.command("do 'it'")


@pytest.mark.parametrize("release", [None, "v0.5.0"])
def test_vis_pin_takes_a_run_of_any_branch(pinned, monkeypatch, tmp_path, release):
    build, data = pinned
    if release:
        vis.SETTINGS.write_text(
            vis.SETTINGS.read_text().replace("[build]", f'[build]\nrelease = "{release}"')
        )
    calls = []

    def gh(argv, check, **kwargs):
        calls.append(argv)
        if argv[:3] == ["gh", "run", "view"]:
            head = json.dumps({"headSha": "a" * 40, "conclusion": "success"})
            return subprocess.CompletedProcess(argv, 0, stdout=head)
        (Path(argv[argv.index("-D") + 1]) / build["asset"]).write_bytes(data)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(vis.subprocess, "run", gh)
    found = vis.run_build(42)
    assert (found["run_id"], found["commit"], found["sha256"]) == (42, "a" * 40, build["sha256"])
    assert vis.archive(found).parts[-2] == "42"
    vis.write_pin(found)
    vis.extensions_archive(found).write_bytes(b"extensions")
    assert vis.settings()["build"]["run_id"] == 42
    assert "release" not in vis.settings()["build"]
    assert "release" not in found
    assert vis.settings()["profiles"]["solo"] == {"persist": False}
    assert vis.fetch() == vis.archive(found)
    assert len(calls) == 2


def test_vis_api_key_provider_gets_the_key_only_in_the_environment(pinned, monkeypatch):
    monkeypatch.setenv("ZAI_CODING_API_KEY", "private-test-key")
    glm = VisSolo(logs_dir=Path("/tmp/l"), model_name="zai-coding-plan/glm-5.3-flash")
    assert glm.secret_files() == {}
    assert glm.secret_env() == {"ZAI_CODING_API_KEY": "private-test-key"}
    command = glm.command("x")
    assert "--model zai-coding-plan/glm-5.3-flash" in command
    assert "private-test-key" not in command
    monkeypatch.delenv("ZAI_CODING_API_KEY")
    with pytest.raises(RuntimeError, match="ZAI_CODING_API_KEY is required"):
        glm.secret_env()
    with pytest.raises(ValueError, match="got 'another/model'"):
        VisSolo(logs_dir=Path("/tmp/l"), model_name="another/model")


def test_vis_installs_only_the_pinned_build(pinned):
    _, data = pinned
    solo = VisSolo(logs_dir=Path("/tmp/l"), model_name="openai/gpt-6.2-sol")
    solo.exec_as_root = AsyncMock()
    solo.exec_as_agent = AsyncMock()
    solo._get_system_package_manager = AsyncMock(return_value="apt-get")
    environment = AsyncMock()
    with pytest.raises(FileNotFoundError, match="uv run ctb fetch"):
        asyncio.run(solo.install(environment))
    solo.ARCHIVE.parent.mkdir(parents=True)
    solo.ARCHIVE.write_bytes(b"another build")
    with pytest.raises(ValueError, match="not the pinned"):
        asyncio.run(solo.install(environment))
    solo.ARCHIVE.write_bytes(data)
    with pytest.raises(FileNotFoundError, match="Missing Vis extensions"):
        asyncio.run(solo.install(environment))
    environment.upload_file.assert_not_awaited()
    extensions = vis.extensions_archive(solo.build)
    extensions.write_bytes(b"extensions")
    asyncio.run(solo.install(environment))
    uploads = [call.args for call in environment.upload_file.await_args_list]
    assert uploads == [
        (solo.ARCHIVE, "/tmp/ctb-agent.tar.gz"),
        (extensions, "/tmp/ctb-extensions.tar.gz"),
    ]
    assert solo.ARCHIVE.parts[-3:] == ("vis-builds", "7", "vis-agent-linux-x64.tar.gz")
    assert extensions.parent == solo.ARCHIVE.parent
    command = solo.exec_as_root.await_args_list[-1].kwargs["command"]
    assert "mv /tmp/ctb-extensions.tar.gz /installed-agent/extras/vis-extensions.tar.gz" in command
    # Setup unpacks the Vis home as the agent user, so the timed agent run does not pay for it.
    unpack = solo.exec_as_agent.await_args_list[-1].kwargs["command"]
    assert "tar -xzf /installed-agent/extras/vis-extensions.tar.gz -C /tmp/ctb-home/.vis" in unpack
    assert "$HOME" not in unpack


@pytest.mark.parametrize("release", [None, "v0.5.0"])
def test_vis_fetch_checks_the_commit_of_the_build(pinned, monkeypatch, release):
    build, data = pinned
    if release:
        build["release"] = release
    calls = []

    def download(argv, check):
        calls.append(argv)
        if argv[0] == "podman":
            # The extensions build writes its archive into the mounted bundle directory.
            out = next(a for a in argv if a.startswith("OUT=")).removeprefix("OUT=")
            mount = argv[argv.index("-v") + 1].removesuffix(":/x")
            (Path(mount) / out).write_bytes(b"extensions")
            return
        if release:
            assert argv[:4] == ["gh", "release", "download", release]
        directory = Path(argv[argv.index("-D") + 1])
        (directory / build["asset"]).write_bytes(payload)

    monkeypatch.setattr(vis.subprocess, "run", download)
    payload = bundle_bytes("b" * 40)
    with pytest.raises(ValueError, match="built b+, not the pinned a+"):
        vis.fetch(build)
    payload = data
    path = vis.fetch(build)
    assert path.read_bytes() == data
    if not release:
        assert calls[-2][:4] == ["gh", "run", "download", "7"]
    specs = " ".join(f"{name}@{version}" for name, version in vis.EXTENSIONS.items())
    assert calls[-1][0] == "podman" and f"EXTENSIONS={specs}" in calls[-1]
    assert vis.extensions_archive(build).read_bytes() == b"extensions"
    vis.fetch(build)
    assert len(calls) == 3
    # A new extension pin builds a new archive; the archive of the old pin is not used.
    monkeypatch.setitem(vis.EXTENSIONS, "Blockether/vis-lang-python", "0.0.1")
    vis.fetch(build)
    assert len(calls) == 4 and "EXTENSIONS=Blockether/vis-lang-python@0.0.1" in calls[-1]


def test_vis_metrics_come_from_the_result_frame(pinned, tmp_path):
    frames = [
        {"event": "trace-chunk", "payload": {}},
        {
            "event": "result",
            "payload": {
                "content": [
                    {"type": "prose", "markdown": "Done."},
                    {"type": "error", "message": "Provider quota exhausted"},
                ],
                "tokens": {"input": 100, "cached": 80, "output": 7},
                "cost": {"total_cost": 0.5},
                "duration-ms": 900,
                "iteration-count": 3,
            },
        },
    ]
    (tmp_path / "vis-trace.jsonl").write_text("\n".join(map(json.dumps, frames)) + "\n")
    context = AgentContext()
    agent(VisSolo, "openai/gpt-6.2-sol", tmp_path).populate_context_post_run(context)
    assert tokens(context) == (100, 80, 7)
    assert context.cost_usd is None
    metadata = context.metadata["vis"]
    assert metadata["model"] == "openai/gpt-6.2-sol"
    assert metadata["profile"] == "solo"
    assert metadata["instruction_note"] is None
    assert metadata["build"] == {"run_id": 7, "commit": "a" * 40, "sha256": pinned[0]["sha256"]}
    assert (metadata["duration_ms"], metadata["iteration_count"]) == (900, 3)
    assert metadata["estimated_metered_api_cost_usd"] == 0.5
    assert metadata["error_count"] == 1


def test_run_record_holds_the_vis_build_and_profiles_only_for_vis_runs(
    pinned, tmp_path, monkeypatch
):
    monkeypatch.setattr(cli, "git_state", lambda: {"commit": "c", "dirty": False})
    monkeypatch.setattr(cli, "pins", dict)
    monkeypatch.setattr(cli, "ARTIFACTS", tmp_path / "none")
    args = argparse.Namespace(
        agents="vis-solo,codex", models="m", tasks="all", parallel=1, timeout_multiplier=1.0
    )
    cli.record_run(tmp_path, args)
    cli.record_run(tmp_path, argparse.Namespace(**{**vars(args), "agents": "codex"}))
    first, second = json.loads((tmp_path / "ctb-runs.json").read_text())
    assert first["vis"]["build"]["run_id"] == 7
    assert first["vis"]["profiles"] == {"vis-solo": {"name": "solo", "persist": False}}
    assert first["vis"]["extensions"] == vis.EXTENSIONS
    # No extensions archive exists yet, so the record has no digest for it.
    assert first["vis"]["extensions_sha256"] == {}
    assert "vis" not in second


def test_run_refuses_an_emulated_engine_unless_allowed(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "trials", lambda *_: [])
    host = {"value": "riscv64"}
    monkeypatch.setattr(cli, "engine_arch", lambda env=None: host["value"])
    engines = []
    monkeypatch.setattr(cli, "record_run", lambda jobs, args, engine=None: engines.append(engine))
    args = argparse.Namespace(
        round="r",
        agents="codex",
        models="openai",
        tasks="all",
        parallel=1,
        timeout_multiplier=1.0,
        allow_emulation=False,
    )
    with pytest.raises(SystemExit, match="emulation"):
        cli.run(args)
    assert engines == []
    cli.run(argparse.Namespace(**{**vars(args), "allow_emulation": True}))
    assert engines == [{"arch": "riscv64", "emulated": True}]
    # A host of the build CPU runs natively and needs no flag.
    host["value"] = arch.ARCH
    cli.run(args)
    assert engines[-1] == {"arch": arch.ARCH, "emulated": False}


def test_run_record_holds_the_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "git_state", lambda: {"commit": "c", "dirty": False})
    monkeypatch.setattr(cli, "pins", dict)
    monkeypatch.setattr(cli, "ARTIFACTS", tmp_path / "none")
    args = argparse.Namespace(
        agents="codex", models="m", tasks="all", parallel=1, timeout_multiplier=1.0
    )
    cli.record_run(tmp_path, args, {"arch": "amd64", "emulated": False})
    (record,) = json.loads((tmp_path / "ctb-runs.json").read_text())
    assert record["engine"] == {"arch": "amd64", "emulated": False}


def test_run_pins_hold_the_version_of_each_harness():
    assert cli.pins()["harnesses"] == {
        "codex": "0.172.0",
        "opencode": "2.4.3",
        "pi": "1.7.0",
        "xi": "0.6.0",
    }


def test_parallel_run_records_keep_every_record(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "git_state", lambda: {"commit": "c", "dirty": False})
    monkeypatch.setattr(cli, "pins", dict)
    monkeypatch.setattr(cli, "ARTIFACTS", tmp_path / "none")
    args = argparse.Namespace(
        agents="codex", models="m", tasks="all", parallel=1, timeout_multiplier=1.0
    )
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: cli.record_run(tmp_path, args), range(16)))
    assert len(json.loads((tmp_path / "ctb-runs.json").read_text())) == 16
    assert not (tmp_path / "ctb-runs.json.tmp").exists()


def test_kmet_selects_subscription_auth_and_medium_effort():
    kmet = agent(Kmet, "openai/gpt-6.2-sol").command("x")
    assert "--model openai-codex/gpt-6.2-sol --thinking medium" in kmet
    assert "KMET_CODING_AGENT_DIR=$HOME/.kmet/agent" in kmet
    assert "--mode edn --session-dir /logs/agent/kmet-sessions" in kmet


def test_kmet_models_edn_defines_the_benchmark_model(monkeypatch):
    # kmet refuses a model that its Codex catalog does not have; models.edn adds it.
    from edn_format import Keyword, loads

    from ctb import credentials
    from ctb.matrix import MODELS

    access = credentials.Access("t", 9_999_999_999_000, "acct")
    monkeypatch.setattr(credentials, "codex_vis", lambda _seconds: access)
    edn = loads(agent(Kmet, MODELS["openai"]).secret_files()[".kmet/agent/models.edn"])
    models = edn[Keyword("providers")][Keyword("openai-codex")][Keyword("models")]
    assert [m[Keyword("id")] for m in models] == [MODELS["openai"].split("/")[1]]


def test_kmet_eval_only_selects_only_the_eval_tool():
    kmet = agent(Kmet, "openai/gpt-6.2-sol").command("x")
    one = agent(KmetEvalOnly, "openai/gpt-6.2-sol").command("x")
    assert KmetEvalOnly.name() == "kmet-eval-only"
    assert "--tools eval " in one
    assert one.replace("--tools eval ", "", 1) == kmet


def test_kmet_eval_only_uses_the_kmet_install_without_harbor_kwargs():
    command = harbor_command(Trial(AGENTS["kmet-eval-only"], "openai", "t"), Path("/j"), 0.25)
    assert command[command.index("-a") + 1] == "ctb.agents.kmet:KmetEvalOnly"
    assert "--ak" not in command


def test_samizdat_gets_at_least_6_gib(tmp_path, monkeypatch):
    for task, memory in (("small", 4096), ("large", 12288)):
        (tmp_path / task).mkdir()
        (tmp_path / task / "task.toml").write_text(f"[environment]\nmemory_mb = {memory}\n")
    monkeypatch.setattr(cli, "DATASET", tmp_path)
    small = harbor_command(Trial(AGENTS["samizdat"], "openai", "small"), Path("/j"), 0.25)
    large = harbor_command(Trial(AGENTS["samizdat"], "openai", "large"), Path("/j"), 0.25)
    other = harbor_command(Trial(AGENTS["kmet-eval-only"], "openai", "small"), Path("/j"), 0.25)
    assert small[small.index("--override-memory-mb") + 1] == "6144"
    assert "--override-memory-mb" not in large
    assert "--override-memory-mb" not in other


def test_builtin_agents_get_effort_and_a_pinned_version_as_harbor_kwargs():
    command = harbor_command(Trial(AGENTS["codex"], "openai", "t"), Path("/j"), 0.25)
    assert command[command.index("-a") + 1] == "ctb.agents.codex:Codex"
    assert command[-6:] == [
        "--ak",
        "reasoning_effort=medium",
        "--ak",
        "reasoning_summary=auto",
        "--ak",
        "version=0.172.0",
    ]


def test_agent_setup_gets_more_time_than_the_harbor_default():
    command = harbor_command(Trial(AGENTS["codex"], "openai", "t"), Path("/j"), 0.25)
    assert command[command.index("--agent-setup-timeout-multiplier") + 1] == "5"


def test_opencode_and_pi_use_the_chatgpt_subscription_with_medium_effort():
    opencode = agent(OpenCode, "openai/gpt-6.2-sol")
    assert opencode.options.variant == "medium"
    assert opencode._version == "2.4.3"
    # OpenCode 2 has no --variant flag; the variant follows the model after `#`.
    assert "--model='openai/gpt-6.2-sol#medium'" in opencode.run_command("x")
    pi = Pi(
        logs_dir=Path("/tmp/ctb-test-logs"),
        model_name="openai/gpt-6.2-sol",
        reasoning_effort="medium",
    )
    assert pi.options.thinking == "medium"
    assert pi._version == "1.7.0"
    assert pi.model_connection.provider == "openai-codex"
    command = harbor_command(Trial(AGENTS["pi"], "openai", "t"), Path("/j"), 0.25)
    assert command[-2:] == ["--ak", "reasoning_effort=medium"]


def test_only_the_gpt_model_runs():
    for cls in (OpenCode, Pi):
        with pytest.raises(ValueError, match="Use --model openai/gpt-6.2-sol"):
            agent(cls, "anthropic/claude-opus-5-5")
    assert "--extension" not in agent(Pi, "openai/gpt-6.2-sol").build_cli_flags()


def test_pi_shell_only_selects_only_the_bash_tool():
    pi = agent(Pi, "openai/gpt-6.2-sol").build_cli_flags()
    shell_only = agent(PiShellOnly, "openai/gpt-6.2-sol").build_cli_flags()
    assert PiShellOnly.name() == "pi-shell-only"
    assert shell_only == " ".join(part for part in ("--tools bash", pi) if part)
    command = harbor_command(Trial(AGENTS["pi-shell-only"], "openai", "t"), Path("/j"), 0.25)
    assert command[command.index("-a") + 1] == "ctb.agents.pi:PiShellOnly"
    assert command[-2:] == ["--ak", "reasoning_effort=medium"]


def test_opencode_sends_low_gpt_verbosity():
    gpt = agent(OpenCode, "openai/gpt-6.2-sol")
    # OpenCode sets GPT verbosity only for gpt-5.x ids, so ctb sends pi's `low` itself.
    assert gpt._opencode_config["provider"] == {
        "openai": {"models": {"gpt-6.2-sol": {"options": {"textVerbosity": "low"}}}}
    }


def test_opencode_and_pi_logins_cannot_rotate_the_host_login():
    access = credentials.Access("A", 123, account_id="acc")
    assert json.loads(opencode_auth_json(access)) == [
        {
            "id": "cred_ctb",
            "integrationID": "openai",
            "label": "OAuth",
            "active": True,
            "value": {
                "type": "oauth",
                "methodID": "chatgpt-browser",
                "refresh": "",
                "access": "A",
                "expires": 123,
                "metadata": {"accountID": "acc"},
            },
        }
    ]
    assert json.loads(pi_auth_json(access))["openai-codex"]["refresh"] == ""


def tokens(context):
    return context.n_input_tokens, context.n_cache_tokens, context.n_output_tokens


def test_wisp_tokens_include_subagent_sessions(tmp_path):
    sessions = tmp_path / "wisp-sessions"
    usage = {"prompt_tokens": 100, "completion_tokens": 7}
    usage["prompt_tokens_details"] = {"cached_tokens": 80}
    for name, setup in (("ctb", {}), ("infer", {"parent": str(sessions / "ctb")})):
        (sessions / name).mkdir(parents=True)
        (sessions / name / "wisp.run.json").write_text(json.dumps(setup))
        (sessions / name / "wisp.usage").write_text(json.dumps(usage) + "\n")
    context = AgentContext()
    agent(Wisp, "openai/gpt-6.2-sol", tmp_path).populate_context_post_run(context)
    assert tokens(context) == (200, 160, 14)
    assert context.metadata["wisp"] == {"requests": 2, "subagents": 1}


def test_kmet_tokens_come_from_completed_native_messages(tmp_path):
    (tmp_path / "kmet.edn").write_text(
        "{:type :message-update :message {:usage {:input 999}}}\n"
        "{:type :message-end :message {:role :assistant :usage "
        "{:input_tokens 105 :output_tokens 7 :input_tokens_details {:cached_tokens 80 :cache_write_tokens 5}}}}\n"
    )
    context = AgentContext()
    agent(Kmet, "openai/gpt-6.2-sol", tmp_path).populate_context_post_run(context)
    assert tokens(context) == (105, 80, 7)


def opencode_text(text="done"):
    part = {"type": "text", "text": text}
    return json.dumps({"type": "text", "sessionID": "ses_1", "part": part}, ensure_ascii=False)


def opencode_finish(reason, tokens=None):
    part = {"type": "step-finish", "reason": reason, "cost": 0, "tokens": tokens or {}}
    return json.dumps({"type": "step_finish", "part": part})


def test_opencode_watchdog_stops_a_finished_run_that_does_not_exit():
    # Baseline payments-pipeline-fix: a final answer after 11 minutes, then 109 idle minutes.
    output = "\n".join(
        ["not json", opencode_finish("tool-calls"), opencode_text(), opencode_finish("stop")]
    )
    assert has_final_answer(output)
    assert watchdog_verdict(output, idle_s=119, idle_limit_s=1800) is None
    assert watchdog_verdict(output, idle_s=120, idle_limit_s=1800) == "final"


def test_opencode_watchdog_reports_a_silent_run_without_a_final_answer_as_a_hang():
    # Baseline interleaved-vigenere: OpenCode wrote nothing for 112 minutes after a tool call.
    output = "\n".join([opencode_text(), opencode_finish("tool-calls")])
    assert not has_final_answer(output)
    assert watchdog_verdict(output, idle_s=1799, idle_limit_s=1800) is None
    assert watchdog_verdict(output, idle_s=1800, idle_limit_s=1800) == "hang"


def test_opencode_data_stays_off_the_host_mounted_logs_directory():
    env = agent(OpenCode, "openai/gpt-6.2-sol").opencode_env()
    assert env["XDG_DATA_HOME"] == f"{LOCAL_DATA}/xdg-data"
    assert env["XDG_STATE_HOME"] == f"{LOCAL_DATA}/xdg-state"
    # The pinned OpenCode must not update itself during a run.
    assert env["OPENCODE_DISABLE_AUTOUPDATE"] == "1"


def test_opencode_installs_the_pinned_opencode_2_package():
    opencode = agent(OpenCode, "openai/gpt-6.2-sol")
    commands = []

    async def fake_exec(environment, command, env=None, **kwargs):
        commands.append(command)

    opencode.ensure_system_dependencies = AsyncMock()
    opencode.exec_as_agent = fake_exec
    asyncio.run(opencode.install(None))
    assert "npm i -g @opencode/cli@2.4.3 && opencode --version" in commands[0]
    assert "opencode-ai" not in commands[0]


def test_opencode_setup_writes_its_config_and_database_without_a_login():
    opencode = agent(OpenCode, "openai/gpt-6.2-sol")
    calls = []

    async def fake_exec(environment, command, env=None, **kwargs):
        calls.append((command, env or {}))

    opencode.ensure_system_dependencies = AsyncMock()
    opencode.exec_as_agent = fake_exec
    asyncio.run(opencode.install(None))
    command, env = calls[-1]
    assert "~/.config/opencode/opencode.json" in command
    assert "opencode --standalone session list" in command
    assert f"{LOCAL_DATA}/clean-db" in command
    assert env["XDG_DATA_HOME"] == f"{LOCAL_DATA}/xdg-data"
    assert not set(env) & set(opencode.model_connection.env)


def test_opencode_run_only_imports_the_login_into_a_clean_database(monkeypatch):
    # The timed run must not write the config again, and a second run after the database of the
    # first run was deleted must start from the clean copy.
    opencode = agent(OpenCode, "openai/gpt-6.2-sol")
    commands = []

    async def fake_exec(environment, command, env=None, **kwargs):
        commands.append(command)

    monkeypatch.setattr(credentials, "codex_vis", lambda minimum: credentials.Access("A", 1))
    monkeypatch.setattr("ctb.agents.opencode.stage_files", AsyncMock())
    monkeypatch.setattr(OpenCode, "_watch", AsyncMock())
    opencode.exec_as_agent = fake_exec
    opencode.exec_as_root = fake_exec
    asyncio.run(opencode.run("x", None, AgentContext()))
    data = f"{LOCAL_DATA}/xdg-data/opencode"
    assert commands[0].startswith(f"[ -f {data}/opencode.db ] || ")
    assert f"cp {LOCAL_DATA}/clean-db/* {data}/" in commands[0]
    assert "auth import" in commands[0]
    assert not any(".config/opencode" in command for command in commands)
    assert any("opencode run --standalone" in command for command in commands)
    assert f"rm -f {data}/opencode.db*" in commands[-1]


def test_opencode_gets_the_instruction_verbatim_on_stdin():
    # OpenCode 2.2.0 reads the words after `--` twice and quotes each one that has a space.
    instruction = '--start\nSay "it\'s" and C:\\x'
    command = agent(OpenCode, "openai/gpt-6.2-sol").run_command(instruction)
    pipe = command.split("; ", 1)[1]
    assert pipe.startswith(f"printf '%s' {shlex.quote(instruction)} | opencode run --standalone ")
    assert " -- " not in pipe and "--variant" not in pipe
    assert "--format=json --thinking --auto 2>&1 | stdbuf -oL tee /logs/agent/opencode.txt" in pipe
    printed = subprocess.run(
        ["bash", "-c", pipe.split(" | ", 1)[0]], capture_output=True, text=True, check=True
    )
    assert printed.stdout == instruction


def test_opencode_stop_command_does_not_match_its_own_shell():
    command = stop_command("TERM")
    # Only argv[0] is matched; OpenCode 2 also runs a private `opencode.exe serve` child.
    assert 'case "${a##*/}" in opencode|opencode.exe)' in command
    assert "kill -TERM" in command and "pkill" not in command


def test_opencode_stopped_after_a_final_answer_is_not_a_failure():
    # Harbor runs OpenCode with pipefail, so the stopped run fails with exit 143.
    exit_143 = RuntimeError("Command failed (exit 143)")
    assert stopped_error(["final"], exit_143) is None
    assert isinstance(stopped_error(["hang"], exit_143), OpenCodeHangError)
    assert isinstance(stopped_error(["hang"], None), OpenCodeHangError)
    assert stopped_error([], exit_143) is exit_143
    assert stopped_error([], None) is None


def test_opencode_hang_still_runs_the_verifier():
    # Harbor verifies the task after NonZeroAgentExitCodeError, not after other errors.
    from harbor.agents.installed.base import NonZeroAgentExitCodeError

    assert issubclass(OpenCodeHangError, NonZeroAgentExitCodeError)


def test_opencode_hang_keeps_a_process_list_in_the_trial_logs():
    command = processes_command("/logs/agent/opencode/processes.txt")
    assert "/proc/[0-9]*" in command and "wchan" in command
    assert command.endswith("> /logs/agent/opencode/processes.txt 2>/dev/null; true")


def test_kmet_ignores_interleaved_tool_events_for_usage(tmp_path):
    (tmp_path / "kmet.edn").write_text(
        '{:type :tool-execution-end :content "partial{:type :tool-execution-end :id "a|b"}\n'
        "{:type :message-end :message {:role :assistant :usage "
        "{:input_tokens 105 :output_tokens 7 :input_tokens_details {:cached_tokens 80}}}}\n"
    )
    context = AgentContext()
    agent(Kmet, "openai/gpt-6.2-sol", tmp_path).populate_context_post_run(context)
    assert tokens(context) == (105, 80, 7)


def test_kmet_reads_a_message_with_unicode_line_separators(tmp_path):
    (tmp_path / "kmet.edn").write_text(
        '{:type :message-end :message {:role :assistant :content "a\u2028b\x85c" :usage '
        "{:input_tokens 105 :output_tokens 7 :input_tokens_details {:cached_tokens 80}}}}\n"
    )
    context = AgentContext()
    agent(Kmet, "openai/gpt-6.2-sol", tmp_path).populate_context_post_run(context)
    assert tokens(context) == (105, 80, 7)


def test_opencode_final_answer_may_hold_a_unicode_line_separator():
    output = "\n".join([opencode_text("a\u2028b"), opencode_finish("stop")])
    assert has_final_answer(output)
    assert session_id(output) == "ses_1"


def test_opencode_tokens_come_from_the_session_export(tmp_path):
    # OpenCode 2 writes no step_finish for the last step, so its JSON lines miss that usage.
    first = {"input": 100, "output": 20, "reasoning": 5, "cache": {"read": 50, "write": 0}}
    (tmp_path / "opencode.txt").write_text(
        "\n".join(
            [
                json.dumps({"type": "step_start", "timestamp": 1, "part": {}}),
                opencode_finish("tool-calls", first),
                json.dumps({"type": "step_start", "timestamp": 2, "part": {}}),
                opencode_text(),
            ]
        )
    )
    last = {"input": 10, "output": 3, "reasoning": 0, "cache": {"read": 150, "write": 0}}
    exported = {
        "messages": [
            {"type": "user", "text": "x"},
            {"type": "assistant", "finish": "tool-calls", "cost": 0, "tokens": first},
            {"type": "assistant", "finish": "stop", "cost": 0, "tokens": last},
            {"type": "idle"},
        ]
    }
    (tmp_path / "opencode").mkdir()
    (tmp_path / "opencode" / "session.json").write_text(json.dumps(exported))
    context = AgentContext()
    agent(OpenCode, "openai/gpt-6.2-sol", tmp_path).populate_context_post_run(context)
    assert tokens(context) == (310, 200, 28)  # Visible output plus reasoning.
    assert context.cost_usd is None


def test_opencode_without_a_session_export_keeps_the_json_line_totals(tmp_path):
    used = {"input": 100, "output": 20, "cache": {"read": 50}}
    (tmp_path / "opencode.txt").write_text(
        json.dumps({"type": "step_start", "timestamp": 1, "part": {}})
        + "\n"
        + opencode_finish("stop", used)
    )
    context = AgentContext()
    agent(OpenCode, "openai/gpt-6.2-sol", tmp_path).populate_context_post_run(context)
    assert tokens(context) == (150, 50, 20)


def test_task_fixes_give_the_interleaved_verifier_what_the_agent_environment_has(tmp_path):
    task = tmp_path / "interleaved-vigenere"
    (task / "tests").mkdir(parents=True)
    (task / "tests" / "test.sh").write_text("pytest\n")
    (task / "task.toml").write_text('[environment]\ndocker_image = "upstream"\n')

    fixed = cli.apply_task_fixes(tmp_path)

    assert "interleaved-vigenere/tests/data/words.txt" in fixed
    # Without a prebuilt image, Harbor builds both environments from the fixed Dockerfiles.
    assert "docker_image" not in (task / "task.toml").read_text()
    pin = next(
        line
        for line in (cli.SOURCE / "ctb" / "toolkit-requirements.txt").read_text().splitlines()
        if line.startswith("numpy==")
    )
    for dockerfile in (task / "environment" / "Dockerfile", task / "tests" / "Dockerfile"):
        assert f"pip install --no-cache-dir {pin}" in dockerfile.read_text()
    script = (task / "tests" / "test.sh").read_text()
    assert script.index("cp -R /tests/data /app/data") < script.index("pytest --ctrf")
    assert "pip install" in script and "/app/requirements.txt" in script
    assert script.index("pip install") < script.index("pytest --ctrf")


def test_task_fixes_skip_a_task_that_the_dataset_does_not_have(tmp_path):
    assert cli.apply_task_fixes(tmp_path) == []
    assert not (tmp_path / "interleaved-vigenere").exists()


def test_vis_unpacks_its_extensions_and_keeps_its_runtime_apart(pinned):
    command = agent(VisSolo, "openai/gpt-6.2-sol").command("x")
    runtime = "$HOME/.vis-runtime"
    assert (
        "export VIS_HOME=$HOME/.vis && "
        "{ [ -f $HOME/.vis/.ctb-extensions ] || { mkdir -p $HOME/.vis && "
        "tar -xzf /installed-agent/extras/vis-extensions.tar.gz -C $HOME/.vis && "
        "touch $HOME/.vis/.ctb-extensions; }; } && "
        f"mkdir -m 700 -p {runtime} && mkdir -m 700 -p {runtime}/tmp && "
        f"export VIS_RUNTIME_DIR={runtime} TMPDIR={runtime}/tmp "
        "VIS_PYTHON_PACKAGES=/installed-agent/ctb-python/lib/python3.14/site-packages && "
        "/installed-agent/vis-agent"
    ) in command


def test_vis_keeps_its_logs_and_exit_status(pinned):
    command = agent(VisSolo, "openai/gpt-6.2-sol").command("x")
    assert command.endswith(
        "2> /logs/agent/vis-stderr.log; status=$?; "
        "cp -R $HOME/.vis/logs /logs/agent/vis-logs 2>/dev/null; exit $status"
    )


def test_opencode_deletes_its_login_when_the_login_import_fails(monkeypatch, tmp_path):
    from harbor.agents.installed.base import NonZeroAgentExitCodeError

    from ctb.agents import opencode as module

    monkeypatch.setattr(credentials, "codex_vis", lambda minimum: credentials.Access("A", 1))
    monkeypatch.setattr(module, "stage_files", AsyncMock())
    opencode = agent(OpenCode, "openai/gpt-6.2-sol", tmp_path)
    root = []

    async def fake_exec(environment, command, env=None, **kwargs):
        if "auth import" in command:
            raise NonZeroAgentExitCodeError("auth import failed")

    async def fake_root(environment, command, **kwargs):
        root.append(command)

    opencode.exec_as_agent = fake_exec
    opencode.exec_as_root = fake_root
    with pytest.raises(NonZeroAgentExitCodeError):
        asyncio.run(opencode.run("x", None, AgentContext()))
    assert root and root[-1].endswith(f"rm -f {LOCAL_DATA}/xdg-data/opencode/opencode.db*; true")
