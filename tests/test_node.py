"""Codex, OpenCode and Pi come from local archives. Their setup downloads no Node and no package."""

import asyncio
import subprocess
import tarfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ctb import node
from ctb.agents.codex import Codex
from ctb.agents.opencode import OpenCode
from ctb.agents.pi import Pi
from ctb.matrix import AGENTS

MODEL = "openai/gpt-6.2-sol"
CASES = [(Codex, "codex"), (OpenCode, "opencode"), (Pi, "pi")]


def agent_of(kind, name, tmp_path):
    version = {"version": AGENTS[name].version} if AGENTS[name].version else {}
    return kind(logs_dir=tmp_path / "logs", model_name=MODEL, **version)


@pytest.mark.parametrize("kind, name", CASES)
def test_setup_downloads_no_node_and_no_package(tmp_path, monkeypatch, kind, name):
    monkeypatch.setattr(node, "ARTIFACTS", tmp_path)
    agent = agent_of(kind, name, tmp_path)
    agent.package().archive().write_bytes(b"test archive")
    monkeypatch.setattr(agent, "ensure_system_dependencies", AsyncMock())
    commands = AsyncMock()
    monkeypatch.setattr(agent, "exec_as_root", commands)
    monkeypatch.setattr(agent, "exec_as_agent", commands)
    environment = SimpleNamespace(upload_file=AsyncMock())
    asyncio.run(agent.install(environment))
    environment.upload_file.assert_awaited_once_with(agent.package().archive(), node.UPLOAD)
    sent = "\n".join(call.kwargs["command"] for call in commands.call_args_list)
    assert f"{name} --version" in sent
    for word in ("curl", "http", "nvm install", "npm i"):
        assert word not in sent


@pytest.mark.parametrize("kind, name", CASES)
def test_a_missing_archive_names_the_command_that_makes_it(tmp_path, monkeypatch, kind, name):
    monkeypatch.setattr(node, "ARTIFACTS", tmp_path)
    agent = agent_of(kind, name, tmp_path)
    monkeypatch.setattr(agent, "ensure_system_dependencies", AsyncMock())
    with pytest.raises(FileNotFoundError, match="ctb fetch"):
        asyncio.run(agent.install(SimpleNamespace(upload_file=AsyncMock())))


def test_the_archive_name_has_each_version():
    name = node.Package("@scope/tool", "1.2.3", "tool").archive().name
    assert name.startswith(f"tool-1.2.3-node-{node.VERSION}-")


def test_the_unpacked_agent_is_first_on_path(tmp_path, monkeypatch):
    home, tree = tmp_path / "home", tmp_path / f"v{node.VERSION}"
    (tree / "bin").mkdir(parents=True)
    home.mkdir()
    for name in ("node", "tool"):
        (tree / "bin" / name).write_text(f"#!/bin/sh\necho {name} from the archive\n")
        (tree / "bin" / name).chmod(0o755)
    upload = tmp_path / "upload.tar.gz"
    with tarfile.open(upload, "w:gz") as out:
        out.add(tree, arcname=tree.name)
    monkeypatch.setattr(node, "UPLOAD", str(upload))
    environment = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    for command in (node.install_command("tool"), ". ~/.nvm/nvm.sh; node; tool"):
        done = subprocess.run(
            ["bash", "-c", command], env=environment, capture_output=True, text=True, check=True
        )
        assert done.stdout.splitlines() == ["node from the archive", "tool from the archive"]
