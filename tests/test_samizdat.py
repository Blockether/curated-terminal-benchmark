import json
import sqlite3
from pathlib import Path

import pytest
from harbor.models.agent.context import AgentContext

from ctb import arch, credentials, matrix
from ctb.agents import samizdat as samizdat_module
from ctb.agents.samizdat import Samizdat
from ctb.cli import host_env, image_deps
from ctb.proxy import codex_body
from ctb.report import transcripts
from ctb.report.trials import summarize
from ctb.resources import summary


@pytest.fixture
def proxy_vars(monkeypatch):
    monkeypatch.setenv("CTB_PROXY_URL", "http://host.containers.internal:5555")
    monkeypatch.setenv("CTB_PROXY_KEY", "k3y")


def samizdat(model, logs=Path("/tmp/ctb-test-logs")):
    return Samizdat(logs_dir=logs, model_name=model)


def test_samizdat_reaches_the_model_through_the_proxy(proxy_vars):
    gpt = samizdat("openai/gpt-6.2-sol").config()
    assert ':base-url "http://host.containers.internal:5555/v1"' in gpt
    assert ':model "gpt-6.2-sol"' in gpt and ':reasoning-effort "medium"' in gpt
    assert ":type :openai-responses" in gpt and ':text-verbosity "low"' in gpt
    assert ":approval {:mode :yolo}" in gpt and "k3y" not in gpt
    assert samizdat("openai/gpt-6.2-sol").secret_env() == {"CTB_PROXY_KEY": "k3y"}


def test_samizdat_command_runs_one_run_in_the_task_directory(proxy_vars):
    command = samizdat("openai/gpt-6.2-sol").command("say 'hi'")
    assert "HARNESS_ROOT=$root" in command and "samizdat_drive.py" in command
    assert "--headless" in command
    assert "HARNESS_DB=/logs/agent/samizdat.sqlite3" in command
    # The same heap in every task; 25% of a 4 GB container ran out of memory.
    assert "export JOLT_MAX_HEAP=2g " in command
    assert "printf %s 'say '\"'\"'hi'\"'\"'' > $HOME/problem.txt" in command
    assert command.endswith('rm -rf "$root/.samizdat"; exit $code')
    # The eval tool starts `jolt nrepl-server`: jolt and its deps come from the archive.
    jolt = f"/installed-agent/samizdat-{samizdat_module.VERSION}-{arch.GNU}-linux/jolt"
    assert f'export PATH="$PATH:{jolt}/bin" JOLT_GITLIBS_DIR={jolt}/gitlibs; ' in command
    assert command.index("JOLT_GITLIBS_DIR") < command.index("--headless")


IMAGE = """(def nrepl-sha
  "The jolt-lang/nrepl the image runs: \\"quoted\\" text."
  "eb33e8b56fb6145d23c6e63f70151b0df7ada41f")

(def nrepl-sdeps
  "The -Sdeps map."
  (pr-str {:deps {'jolt-lang/nrepl {:git/url "https://github.com/jolt-lang/nrepl"
                                    :git/sha nrepl-sha}
                  'yogthos/sci {:git/url "https://github.com/yogthos/sci.git"
                                :git/sha "0784dfcbe81a9469413f6aea7e6c1b9eb12a3cec"}}
           :nrepl/middleware ['nrepl.middleware/default-middleware]}))

(defn spawn-argv [] nil)
"""


def test_image_deps_are_the_git_deps_of_the_project_image(tmp_path):
    source = tmp_path / "image.clj"
    source.write_text(IMAGE)
    assert image_deps(source) == (
        '{:deps {jolt-lang/nrepl {:git/url "https://github.com/jolt-lang/nrepl" '
        ':git/sha "eb33e8b56fb6145d23c6e63f70151b0df7ada41f"} '
        'yogthos/sci {:git/url "https://github.com/yogthos/sci.git" '
        ':git/sha "0784dfcbe81a9469413f6aea7e6c1b9eb12a3cec"}}}'
    )
    source.write_text(IMAGE.replace("jolt-lang/nrepl {", "other/nrepl {"))
    with pytest.raises(RuntimeError, match="samizdat.repl.image changed"):
        image_deps(source)


def test_samizdat_needs_the_proxy(monkeypatch):
    monkeypatch.delenv("CTB_PROXY_URL", raising=False)
    monkeypatch.delenv("CTB_PROXY_KEY", raising=False)
    with pytest.raises(RuntimeError, match="CTB_PROXY_URL"):
        samizdat("openai/gpt-6.2-sol").secret_env()
    trial = matrix.Trial(matrix.AGENTS["samizdat"], "openai", "t")
    with pytest.raises(credentials.CredentialError):
        host_env(trial, Path("/tmp"))


def test_host_env_gives_samizdat_the_proxy_url_and_key(tmp_path, monkeypatch):
    monkeypatch.setattr(credentials, "fresh_codex_vis", lambda *_a: None)

    class FakeProxy:
        port, key = 4242, "secret"

    env = host_env(matrix.Trial(matrix.AGENTS["samizdat"], "openai", "t"), tmp_path, FakeProxy())
    assert env["CTB_PROXY_URL"] == "http://host.containers.internal:4242"
    assert env["CTB_PROXY_KEY"] == "secret"


def test_samizdat_tokens_come_from_the_saved_run(tmp_path, proxy_vars):
    usage = {"prompt-tokens": 100, "cache-hit-tokens": 80, "completion-tokens": 7, "turns": 3}
    (tmp_path / "samizdat-run.json").write_text(
        json.dumps({"run": {"status": "completed", "usage": usage}})
    )
    context = AgentContext()
    samizdat("openai/gpt-6.2-sol", tmp_path).populate_context_post_run(context)
    assert (context.n_input_tokens, context.n_cache_tokens, context.n_output_tokens) == (100, 80, 7)
    assert context.metadata == {"samizdat": {"status": "completed", "turns": 3}}


def test_codex_requests_of_one_conversation_share_a_prompt_cache_key():
    def body(*turns):
        messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}]
        messages += [{"role": "user", "content": t} for t in turns]
        return codex_body({"model": "gpt-6.2-sol", "messages": messages})

    other = codex_body({"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": "b"}]})
    assert body()["prompt_cache_key"] == body("more")["prompt_cache_key"]
    assert body()["prompt_cache_key"] != other["prompt_cache_key"]


def test_codex_requests_get_the_gpt_settings_of_every_agent():
    body = codex_body(
        {
            "model": "gpt-6.2-sol",
            "messages": [{"role": "user", "content": "a"}],
            "reasoning_effort": "medium",
        }
    )
    assert body["text"] == {"verbosity": "low"}
    assert body["reasoning"] == {"effort": "medium", "summary": "auto"}


def test_samizdat_exports_full_turn_text(tmp_path):
    from ctb.agents.samizdat_drive import export_transcript

    calls = []

    def get(path):
        calls.append(path)
        if path.endswith("/branches/b"):
            return {"turns": [{"turn": 1}]}
        return {"turn": 1, "assistant_text": "Complete reply", "reasoning_text": "Reasoning"}

    output = tmp_path / "transcript.json"
    export_transcript("r", {"branches": [{"id": "b"}], "run": {}}, output, get=get)
    saved = json.loads(output.read_text())
    assert saved["branches"][0]["turns"][0]["assistant_text"] == "Complete reply"
    assert calls[-1] == "/v1/runs/r/branches/b/turns/1"


def test_samizdat_uses_the_pinned_build_of_this_cpu(proxy_vars):
    from ctb.agents.samizdat import ARCHIVE_NAME, COMMIT, SAMIZDAT, VERSION

    instance = samizdat("openai/gpt-6.2-sol")
    assert VERSION == COMMIT[:8]
    assert instance.ARCHIVE.name == ARCHIVE_NAME == f"samizdat-{VERSION}-{arch.GNU}-linux.tar.gz"
    assert SAMIZDAT == f"/installed-agent/samizdat-{VERSION}-{arch.GNU}-linux/samizdat"


def test_samizdat_installs_runtime_libraries(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from ctb.agents.base import CuratedAgent

    monkeypatch.setattr(CuratedAgent, "install", AsyncMock())
    agent = samizdat("openai/gpt-6.2-sol", tmp_path)
    monkeypatch.setattr(agent, "_get_system_package_manager", AsyncMock(return_value="apt-get"))
    execute = AsyncMock()
    monkeypatch.setattr(agent, "exec_as_root", execute)
    environment = SimpleNamespace(
        exec=AsyncMock(return_value=SimpleNamespace(return_code=0)),
        upload_file=AsyncMock(),
    )
    asyncio.run(agent.install(environment))
    command = execute.call_args.kwargs["command"]
    assert "libsqlite3-0" in command
    assert "libssl3" in command
    environment.upload_file.assert_awaited_once()


def test_samizdat_tool_times_come_from_the_harness_events(tmp_path):
    # samizdat-transcript.json has no tool times; samizdat.sqlite3 records each dispatch.
    turn = {"branch_id": "B1", "turn": 1, "tool_name": "shell", "args": "{}", "result": "ok"}
    turn |= {"created_at": "2026-11-23T10:18:30.287Z", "elapsed_ms": 4271, "category": "success"}
    (tmp_path / "samizdat-transcript.json").write_text(
        json.dumps({"branches": [{"turns": [turn]}]})
    )
    db = sqlite3.connect(tmp_path / "samizdat.sqlite3")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute(
        "CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, branch_id TEXT, turn INTEGER,"
        " kind TEXT NOT NULL, data TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)"
    )
    for kind, at in (
        ("dispatch", "10:18:30.244"),
        ("action", "10:18:30.283"),
        ("turn", "10:18:30.287"),
    ):
        db.execute(
            "INSERT INTO events (branch_id, turn, kind, created_at) VALUES ('B1', 1, ?, ?)",
            (kind, f"2026-11-23T{at}Z"),
        )
    db.commit()
    events = transcripts.read_samizdat(tmp_path, "openai/gpt-6.2-sol")
    db.close()
    [tool] = [e for e in events if e["kind"] == "tool"]
    assert (tool["ms"], tool["ms_source"]) == (43, "derived")
    assert summarize(events)["tool_ms"] == 43


def test_samizdat_memory_counts_its_server_and_the_jolt_of_eval(tmp_path):
    home = samizdat_module.HOME
    assert f"package\\t%s\\n' {home};" in Samizdat.FOOTPRINT
    rows = [
        {"kind": "start", "epoch": 0, "interval": 1.0, "tick": 100},
        {"kind": "proc", "pid": 2, "ppid": 0, "start": 1, "exe": "/usr/bin/bash", "argv": ["bash"]},
        {
            "kind": "proc",
            "pid": 3,
            "ppid": 2,
            "start": 2,
            "exe": samizdat_module.SAMIZDAT,
            "argv": [],
        },
        {
            "kind": "proc",
            "pid": 4,
            "ppid": 3,
            "start": 3,
            "exe": f"{samizdat_module.JOLT}/bin/jolt",
            "argv": [],
        },
        *(
            {
                "kind": "sample",
                "t": t,
                "cpu_usec": 0,
                "mem": 0,
                "procs": [[2, 1 << 20, 0], [3, 2 << 30, 0], [4, 1 << 28, 0]],
            }
            for t in (0.0, 1.0)
        ),
    ]
    (tmp_path / "resources.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (tmp_path / "footprint.json").write_text(json.dumps({"package": {"paths": [home], "bytes": 1}}))
    assert summary(tmp_path)["agent_rss_max"] == (2 << 30) + (1 << 28)
