"""Fetch agents, run the curated matrix in Harbor and summarize PASS rates."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
from pathlib import Path

from blockether.vis.evals import HarborTrial, read_trial, read_trials, seal_round

from ctb import arch, credentials, node, privacy, seal_guard, toolkit
from ctb.agents import codex, kmet, opencode, pi, samizdat, vis, wisp, xi
from ctb.agents.base import EFFORT, min_token_seconds
from ctb.matrix import (
    AGENTS,
    DEFAULT_AGENTS,
    MODELS,
    Trial,
    load_tasks,
    select_tasks,
    trials,
)
from ctb.metrics import repeated, round_metrics
from ctb.paths import ARTIFACTS, ROOT, SOURCE
from ctb.proxy import Proxy

RESULTS = ROOT / "results"
# `harbor download terminal-bench/terminal-bench@4.0.0 --output-dir artifacts/datasets` puts it here.
DATASET = Path(os.environ.get("CTB_DATASET", ARTIFACTS / "datasets" / "terminal-bench"))
COMPOSE = ARTIFACTS / "docker-compose"
# Tracked verifier fixes, copied over the downloaded dataset before each run.
TASK_FIXES = ROOT / "task-fixes"
VERIFIER = "ctb.verifier:Verifier"
KMET_REPO = "https://github.com/kmetia/kmet-agent.git"
# The kmet libraries in deps.edn. The bb build reads each one from a sibling checkout.
KMET_LIBRARY = re.compile(r'kmet/([\w-]+)\s+\{:git/url\s+"([^"]+)"\s+:git/sha\s+"([0-9a-f]{40})"\}')
SAMIZDAT_REPO = "https://github.com/samizdat-code/samizdat.git"
# Task containers reach the host proxy here (Podman's name for the host).
PROXY_HOST = "host.containers.internal"
BB_MIN = "1.13.232"
SRC = ARTIFACTS / "src"
# deps.edn of samizdat names GitHub deps by SSH URL. Its release.yml lets git fetch them over HTTPS.
GITHUB_HTTPS = {
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "url.https://github.com/.insteadOf",
    "GIT_CONFIG_VALUE_0": "git@github.com:",
}
SAMIZDAT_PACKAGES = (
    "apt-get update -qq && apt-get install -y -qq curl git ca-certificates cmake g++ "
    "libsqlite3-dev libssl-dev zlib1g-dev >/dev/null && "
)
# The steps of samizdat's release.yml on ubuntu-22.04, without its test and smoke steps.
SAMIZDAT_BUILD = (
    "jolt tui-native && "
    'LD_PRELOAD="$(g++ -print-file-name=libstdc++.so)" '
    "jolt -A:tui build -m samizdat.main -o samizdat"
)
# The jolt release for arch.ARCH, checked against the SHA-256 that jolt publishes with it.
JOLT_RELEASE = (
    f"jolt_archive=jolt-$JOLT_VERSION-{arch.GNU}-linux.tar.gz && "
    'jolt_url="https://github.com/jolt-lang/jolt/releases/download/$JOLT_VERSION/$jolt_archive" && '
    'curl -fsSL -o /tmp/jolt.tar.gz "$jolt_url" && '
    'test "$(sha256sum /tmp/jolt.tar.gz | cut -d" " -f1)" = "$(curl -fsSL "$jolt_url.sha256" | cut -c1-64)" && '
    "mkdir -p /opt/jolt && tar xzf /tmp/jolt.tar.gz -C /opt/jolt && "
    'export PATH="$(dirname "$(find /opt/jolt -name jolt -type f -perm -u+x | head -1)"):$PATH" && '
)
# The jolt of the build and the git deps of samizdat's project image, for the archive (samizdat.JOLT).
JOLT_COPY = (
    'rm -rf /src/ctb-jolt && mkdir -p /src/ctb-jolt/bin && cp "$(command -v jolt)" /src/ctb-jolt/bin/ && '
    'cd "$(mktemp -d)" && JOLT_GITLIBS_DIR=/src/ctb-jolt/gitlibs jolt -Sdeps "$SDEPS" -P'
)


def sh(command: list[str], cwd: Path | None = None, env: dict | None = None) -> None:
    subprocess.run(command, cwd=cwd, env=env, check=True)


def checkout(repo: str, commit: str, name: str) -> Path:
    path = SRC / name
    if not path.is_dir():
        SRC.mkdir(parents=True, exist_ok=True)
        sh(["git", "clone", "-q", repo, str(path)])
    sh(["git", "fetch", "-q", "--tags", "origin"], cwd=path)
    sh(["git", "checkout", "-q", "--force", commit], cwd=path)
    sh(["git", "clean", "-qfd", "-e", "target-linux"], cwd=path)
    return path


def pack(binary: Path, archive: Path, name: str) -> None:
    # A running round uploads the archive for each trial, so replace it in one step.
    partial = archive.with_name(archive.name + ".partial")
    with tarfile.open(partial, "w:gz") as out:
        out.add(binary, arcname=name)
    partial.replace(archive)


def apply_patches(path: Path, *names: str) -> None:
    for name in names:
        sh(["git", "apply", str(ROOT / "patches" / name)], cwd=path)


def download(url: str, path: Path, sha256: str | None = None) -> Path:
    """Download to `path`; check the SHA-256 from `url`.sha256 or the given digest."""
    if not path.is_file():
        with urllib.request.urlopen(url, timeout=300) as response:
            path.write_bytes(response.read())
    if sha256 is None:
        with urllib.request.urlopen(url + ".sha256", timeout=60) as response:
            sha256 = response.read().decode().split()[0]
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != sha256:
        path.unlink()
        raise RuntimeError(f"SHA-256 mismatch for {url}: {actual} != {sha256}")
    return path


def image_deps(source: Path) -> str:
    """The git deps of samizdat's project image, as `-Sdeps` (samizdat.repl.image/nrepl-sdeps)."""
    text = source.read_text()
    sha = re.search(r'\(def nrepl-sha\s+"(?:[^"\\]|\\.)*"\s+"([0-9a-f]{40})"\)', text)
    block = text.partition("(def nrepl-sdeps")[2].partition("\n(def")[0]
    deps = re.findall(
        r"'([\w./-]+) \{:git/url \"([^\"]+)\"\s+:git/sha (nrepl-sha|\"[0-9a-f]{40}\")\}", block
    )
    if sha is None or "jolt-lang/nrepl" not in {lib for lib, _, _ in deps}:
        raise RuntimeError(f"no image deps in {source}: samizdat.repl.image changed")
    pins = " ".join(
        f'{lib} {{:git/url "{url}" :git/sha "{sha.group(1) if pin == "nrepl-sha" else pin.strip(chr(34))}"}}'
        for lib, url, pin in deps
    )
    return f"{{:deps {{{pins}}}}}"


def fetch_samizdat() -> Path:
    """Build samizdat at samizdat.COMMIT in an Ubuntu 22.04 container for arch.ARCH, as its CI does."""
    archive = samizdat.Samizdat.ARCHIVE
    if not archive.is_file():
        path = checkout(SAMIZDAT_REPO, samizdat.COMMIT, "samizdat")
        cache = SRC / f"samizdat-jolt-cache-{arch.ARCH}"
        cache.mkdir(parents=True, exist_ok=True)
        mounts = ["-v", f"{path}:/src", "-v", f"{cache}:/root/.jolt"]
        script = SAMIZDAT_PACKAGES + JOLT_RELEASE + SAMIZDAT_BUILD
        sdeps = image_deps(path / "src/samizdat/repl/image.clj")
        sh(
            ["podman", "run", "--rm", "--platform", arch.PLATFORM, *mounts, "-w", "/src"]
            + ["-e", f"JOLT_VERSION={samizdat.JOLT_VERSION}", "-e", f"SDEPS={sdeps}"]
            + [part for name, value in GITHUB_HTTPS.items() for part in ("-e", f"{name}={value}")]
            + ["docker.io/library/ubuntu:22.04", "bash", "-c", script + " && " + JOLT_COPY]
        )
        name = f"samizdat-{samizdat.VERSION}-{arch.GNU}-linux"
        partial = archive.with_name(archive.name + ".partial")
        with tarfile.open(partial, "w:gz") as out:
            out.add(path / "samizdat", arcname=f"{name}/samizdat")
            out.add(path / "ctb-jolt", arcname=f"{name}/jolt")
        partial.replace(archive)
    return archive


def fetch_toolkit() -> Path:
    """The Python toolkit of every agent, built from the pinned CPython and requirements."""
    target = toolkit.archive()
    if not target.is_file():
        cpython = download(
            toolkit.CPYTHON_URL, ARTIFACTS / toolkit.CPYTHON_ASSET, toolkit.CPYTHON_SHA256
        )
        toolkit.build(cpython, target)
    return target


def fetch_kmet() -> Path:
    archive = ARTIFACTS / kmet.ARCHIVE_NAME
    if not archive.is_file():
        path = checkout(KMET_REPO, kmet.COMMIT, "kmet-agent")
        for name, repo, commit in KMET_LIBRARY.findall((path / "deps.edn").read_text()):
            checkout(repo, commit, name)
        env = dict(os.environ, PATH=f"{ARTIFACTS / 'tools'}:{os.environ['PATH']}")
        sh(["bb", "dist", arch.KMET], cwd=path, env=env)
        pack(path / "target/dist" / arch.KMET / "kmet", archive, "kmet")
    return archive


def fetch_wisp() -> Path:
    """Pack the Wisp script and its license at wisp.COMMIT. Wisp needs no build."""
    archive = wisp.Wisp.ARCHIVE
    if not archive.is_file():
        path = checkout(wisp.REPO, wisp.COMMIT, "wisp")
        apply_patches(path, *wisp.PATCHES)
        partial = archive.with_name(archive.name + ".partial")
        with tarfile.open(partial, "w:gz") as out:
            for name in ("wisp/wisp", "LICENSE"):
                out.add(path / name, arcname=f"wisp/{name.rpartition('/')[2]}")
        partial.replace(archive)
    return archive


def fetch_xi() -> Path:
    """Pack the Xi npm package at xi.VERSION with its patches. Bun comes at install."""
    archive = xi.Xi.ARCHIVE
    if not archive.is_file():
        package = download(
            xi.PACKAGE_URL, ARTIFACTS / f"xi-agent-{xi.VERSION}.tgz", xi.PACKAGE_SHA256
        )
        path = SRC / "xi"
        shutil.rmtree(path, ignore_errors=True)
        path.mkdir(parents=True)
        with tarfile.open(package) as source:
            source.extractall(path, filter="data")
        app = path / "package"
        # Its own repository: `git apply` in this checkout would take paths from its root.
        sh(["git", "init", "-q"], cwd=app)
        apply_patches(app, *xi.PATCHES)
        shutil.rmtree(app / ".git")
        partial = archive.with_name(archive.name + ".partial")
        with tarfile.open(partial, "w:gz") as out:
            out.add(app, arcname="xi/app")
        partial.replace(archive)
    return archive


def fetch_npm() -> list[Path]:
    """Codex, OpenCode and Pi with their Node, so that no trial downloads them."""
    packages = (
        node.Package(codex.CODEX_PACKAGE, AGENTS["codex"].version, "codex"),
        node.Package(opencode.OPENCODE_PACKAGE, opencode.OPENCODE_VERSION, "opencode"),
        node.Package(pi.PI_PACKAGE, pi.PI_VERSION, "pi", "--ignore-scripts"),
    )
    if any(not package.archive().is_file() for package in packages):
        base = download(node.URL, ARTIFACTS / node.ASSET, node.SHA256)
        for package in packages:
            if not package.archive().is_file():
                node.build(base, package)
    return [package.archive() for package in packages]


def fetch() -> None:
    """Get everything for arch.PLATFORM: the Python toolkit, native Vis, kmet, Wisp, Xi, Samizdat,
    and Codex, OpenCode and Pi with their Node.

    Vis needs the gh CLI: it gets each build of profiles.toml and builds its extensions archive.
    kmet needs Babashka >= BB_MIN on PATH or in artifacts/tools. The toolkit, the Vis extensions,
    and samizdat need Podman.
    """
    ARTIFACTS.mkdir(exist_ok=True)
    archives = [fetch_toolkit(), *(vis.fetch(build) for build in vis.builds())]
    archives += [fetch_kmet(), fetch_wisp(), fetch_xi(), fetch_samizdat(), *fetch_npm()]
    for archive in archives:
        print(f"{archive.name}: {archive.stat().st_size} B")


def podman_config() -> Path:
    """Harbor parses command output; the Podman compose banner breaks that parse."""
    path = ARTIFACTS / "containers.conf"
    if not path.is_file():
        ARTIFACTS.mkdir(exist_ok=True)
        path.write_text("[engine]\ncompose_warning_logs = false\n")
    return path


def host_env(trial: Trial, secret_dir: Path, proxy: Proxy | None = None) -> dict[str, str]:
    """Process environment of one Harbor job; built-in agents read tokens from it."""
    env = dict(os.environ, PYTHONPATH=str(SOURCE), CONTAINERS_CONF_OVERRIDE=str(podman_config()))
    # Compose builds the task images for ARCH even when a base image of another CPU is cached.
    env["DOCKER_DEFAULT_PLATFORM"] = arch.PLATFORM
    privacy.telemetry_off(env)
    if trial.agent.proxy:
        if proxy is None:
            raise credentials.CredentialError(f"{trial.agent.name} needs the model proxy")
        env["CTB_PROXY_URL"] = f"http://{PROXY_HOST}:{proxy.port}"
        env["CTB_PROXY_KEY"] = proxy.key
    if trial.family == "openai":
        # Each GPT agent and the proxy use the Vis token. A short token blocks the trial
        # here, before Harbor builds the task and records a failed result.
        credentials.fresh_codex_vis(min_token_seconds())
    if "PODMAN_COMPOSE_PROVIDER" not in env and COMPOSE.is_file():
        env["PODMAN_COMPOSE_PROVIDER"] = str(COMPOSE)
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
        env.pop(key, None)
    if trial.agent.name == "codex":
        auth = secret_dir / "auth.json"
        auth.write_text(credentials.codex_auth_json(credentials.codex_cli(min_token_seconds())))
        auth.chmod(0o600)
        env["CODEX_AUTH_JSON_PATH"] = str(auth)
    return env


def task_memory_mb(task: str) -> int:
    """The memory (MB) that the task asks for its container; 0 when it gives none."""
    info = tomllib.loads((DATASET / task / "task.toml").read_text())
    return info.get("environment", {}).get("memory_mb") or 0


def harbor_command(trial: Trial, jobs: Path, multiplier: float) -> list[str]:
    command = [
        str(Path(sys.executable).parent / "harbor"),
        "run",
        "-p",
        str(DATASET),
        "-a",
        trial.agent.harbor,
        "-m",
        trial.model,
        "-e",
        "ctb.environment:Podman",
        "-k",
        "1",
        "-n",
        "1",
        "-o",
        str(jobs),
        "--job-name",
        trial.job,
        "-i",
        trial.task,
        "--agent-timeout-multiplier",
        str(multiplier),
        "--agent-setup-timeout-multiplier",
        str(SETUP_MULTIPLIER),
        "--plugin",
        privacy.REDACTOR,
        # One verifier for every task: the task's own tests, with the toolkit of every agent.
        "--verifier",
        VERIFIER,
    ]
    # Harbor gives the override to the agent's and to the verifier's container.
    if trial.agent.memory_mb and task_memory_mb(trial.task) < trial.agent.memory_mb:
        command += ["--override-memory-mb", str(trial.agent.memory_mb)]
    if trial.agent.effort_kwarg:
        command += ["--ak", f"reasoning_effort={EFFORT}"]
    for kwarg in trial.agent.agent_kwargs:
        command += ["--ak", kwarg]
    if trial.agent.version:
        command += ["--ak", f"version={trial.agent.version}"]
    return privacy.check_command(command)


# Harbor's own timeouts can fail to stop a trial; this margin covers setup and teardown.
HARD_LIMIT_MARGIN_S = 1800
# Harbor gives an agent install 360 s. npm and nvm installs under amd64 emulation can take longer,
# and a setup timeout is a harness failure, not an agent failure.
AGENT_SETUP_TIMEOUT_S = 360
SETUP_MULTIPLIER = 5
TIMEOUT_DIR = "ctb-timeout"


def hard_limit(task: str, multiplier: float) -> float:
    """Seconds after which ctb stops a Harbor trial that its own timeouts did not stop."""
    info = tomllib.loads((DATASET / task / "task.toml").read_text())
    environment, verifier = info.get("environment", {}), info.get("verifier", {})
    return (
        info["agent"]["timeout_sec"] * multiplier
        + verifier.get("timeout_sec", 0)
        + environment.get("build_timeout_sec", 0)
        + verifier.get("environment", {}).get("build_timeout_sec", 0)
        + AGENT_SETUP_TIMEOUT_S * SETUP_MULTIPLIER
        + HARD_LIMIT_MARGIN_S
    )


def stop_group(process: subprocess.Popen) -> None:
    """Stop Harbor and its podman compose children."""
    for sig, grace in ((signal.SIGTERM, 60), (signal.SIGKILL, None)):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=grace)
            return
        except subprocess.TimeoutExpired:
            continue


def remove_containers(job: Path, env: dict[str, str]) -> None:
    """Remove the containers of a stopped trial; their names start with the trial name."""
    for trial_dir in (p for p in job.iterdir() if p.is_dir()) if job.is_dir() else []:
        found = subprocess.run(
            ["podman", "ps", "-aq", "--filter", f"name={trial_dir.name.lower()}"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        ids = found.stdout.split()
        if ids:
            subprocess.run(["podman", "rm", "-f", *ids], env=env, capture_output=True, check=False)


def record_timeout(jobs: Path, trial: Trial, limit: float) -> None:
    """Give a trial that ctb stopped a Harbor result without reward, so it counts as a fail."""
    path = jobs / trial.job / TIMEOUT_DIR / "result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    message = f"Harbor did not stop the trial; ctb stopped it after {limit:.0f} seconds"
    agent = {"name": trial.agent.name, "model_name": MODELS[trial.family]}
    path.write_text(
        json.dumps(
            {
                # read_trial needs the task, trial and finish keys of a Harbor result.
                "task_name": trial.task,
                "trial_name": trial.job,
                "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "config": {"agent": agent},
                "agent_info": {"name": trial.agent.name},
                "source": "ctb",
                "verifier_result": None,
                "agent_result": None,
                "exception_info": {
                    "exception_type": "HarnessTimeoutError",
                    "exception_message": message,
                },
            },
            indent=2,
        )
        + "\n"
    )


def trial_result(jobs: Path, trial: Trial) -> dict | None:
    for path in sorted((jobs / trial.job).glob("*/result.json")):
        return json.loads(path.read_text())
    return None


class PodmanDown(RuntimeError):
    """The container VM is not reachable, so no trial can run."""


def engine_arch(env: dict[str, str] | None = None) -> str | None:
    """CPU architecture of the Podman host, or None when Podman is not reachable."""
    try:
        probe = subprocess.run(
            ["podman", "info", "--format", "{{.Host.Arch}}"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return probe.stdout.strip() or None if probe.returncode == 0 else None


def podman_ready(env: dict[str, str] | None = None) -> bool:
    return engine_arch(env) is not None


def run_trial(
    trial: Trial, jobs: Path, logs: Path, multiplier: float, proxy: Proxy | None = None
) -> str:
    if trial_result(jobs, trial) is not None:
        return f"skip {trial.job} (done)"
    if not podman_ready():
        raise PodmanDown("Podman is not reachable: start the VM, then run the round again")
    with tempfile.TemporaryDirectory(prefix="ctb-") as secrets:
        os.chmod(secrets, 0o700)
        try:
            env = host_env(trial, Path(secrets), proxy)
        except credentials.CredentialError as error:
            return f"blocked {trial.job}: {error}"
        started = time.monotonic()
        limit = hard_limit(trial.task, multiplier)
        with open(logs / f"{trial.job}.log", "w") as log:
            harbor = subprocess.Popen(
                harbor_command(trial, jobs, multiplier),
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                code: int | str = harbor.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                stop_group(harbor)
                code = "timeout"
    if not podman_ready(env):
        # A VM stop is not an agent result: remove the job, so the next run repeats it.
        shutil.rmtree(jobs / trial.job, ignore_errors=True)
        raise PodmanDown(
            f"Podman stopped during {trial.job}: start the VM, then run the round again"
        )
    if code == "timeout":
        remove_containers(jobs / trial.job, env)
        if trial_result(jobs, trial) is None:
            record_timeout(jobs, trial, limit)
    reward = reward_of(trial_result(jobs, trial))
    return f"done {trial.job}: exit={code} reward={reward} {time.monotonic() - started:.0f}s"


def reward_of(result: dict | None) -> float | None:
    if not result:
        return None
    rewards = (result.get("verifier_result") or {}).get("rewards") or {}
    return rewards.get("reward")


def apply_task_fixes(dataset: Path | None = None) -> list[str]:
    """Copy each tracked fix over the task that the dataset has, and name the copied files."""
    dataset = dataset or DATASET
    fixed = []
    for source in sorted(p for p in TASK_FIXES.rglob("*") if p.is_file()):
        relative = source.relative_to(TASK_FIXES)
        if not (dataset / relative.parts[0]).is_dir():
            continue
        target = dataset / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        fixed.append(str(relative))
    return fixed


def run(args: argparse.Namespace) -> None:
    # The tasks and agents are built for arch.ARCH. Another host runs them through a translator,
    # such as Rosetta, which changes what tasks that read machine code or ptrace other processes see.
    host = engine_arch()
    if host is not None and host != arch.ARCH and not args.allow_emulation:
        raise SystemExit(
            f"The Podman host is {host}, so the {arch.PLATFORM} tasks run under emulation. "
            f"Run on an {arch.ARCH} host, or give --allow-emulation to record an emulated round."
        )
    jobs = ROOT / "jobs" / args.round
    logs = ROOT / "runs" / args.round
    privacy.private_dir(jobs)
    privacy.private_dir(logs)
    selected = trials(
        args.agents.split(","), args.models.split(","), select_tasks(args.tasks, load_tasks())
    )
    print(f"{len(selected)} trials, parallel {args.parallel}, round {args.round}", flush=True)
    for fixed in apply_task_fixes():
        print(f"task fix {fixed}", flush=True)
    record_run(jobs, args, {"arch": host, "emulated": host != arch.ARCH})
    # Only proxy agents need it; its log has token counts and errors, never content.
    proxy = Proxy(logs / "proxy.jsonl").start() if any(t.agent.proxy for t in selected) else None
    # A task that measures wall-clock time on the host runs when no other trial runs.
    alone = {t["name"] for t in load_tasks() if t.get("alone")}

    def job(trial: Trial) -> str:
        return run_trial(trial, jobs, logs, args.timeout_multiplier, proxy)

    try:
        with ThreadPoolExecutor(args.parallel) as pool:
            for line in pool.map(job, [t for t in selected if t.task not in alone]):
                print(line, flush=True)
        for trial in selected:
            if trial.task in alone:
                print(job(trial), flush=True)
    except PodmanDown as error:
        raise SystemExit(str(error)) from error
    finally:
        if proxy is not None:
            proxy.stop()


def git_state() -> dict:
    def git(*argv: str) -> str:
        return subprocess.run(
            ["git", *argv], cwd=ROOT, capture_output=True, text=True, check=False
        ).stdout.strip()

    return {"commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain"))}


def pins() -> dict:
    return {
        "python_toolkit": {
            "cpython": f"{toolkit.CPYTHON_VERSION}+{toolkit.CPYTHON_RELEASE}",
            "requirements_sha256": toolkit.requirements_sha256(),
            "setup_note_sha256": hashlib.sha256(toolkit.SETUP_NOTE.encode()).hexdigest(),
            "inventory_schema": 1,
        },
        "kmet": kmet.COMMIT,
        "samizdat": samizdat.COMMIT,
        "jolt": samizdat.JOLT_VERSION,
        "wisp": wisp.COMMIT,
        "harbor": metadata.version("harbor"),
        "node": node.VERSION,
        "harnesses": {
            "codex": AGENTS["codex"].version,
            "opencode": opencode.OPENCODE_VERSION,
            "pi": pi.PI_VERSION,
            "xi": xi.VERSION,
        },
        "models": MODELS,
        "effort": EFFORT,
        "task_fixes": sorted(
            str(p.relative_to(TASK_FIXES)) for p in TASK_FIXES.rglob("*") if p.is_file()
        ),
    }


def record_run(jobs: Path, args: argparse.Namespace, engine: dict | None = None) -> None:
    """Append the harness state of one `run` call to the round; `seal` copies it."""
    path = jobs / "ctb-runs.json"
    record = {
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        **git_state(),
        "pins": pins(),
        "artifacts": {p.name: file_sha256(p) for p in sorted(ARTIFACTS.glob("*.tar.gz"))},
        "agents": args.agents,
        "models": args.models,
        "tasks": args.tasks,
        "parallel": args.parallel,
        "timeout_multiplier": args.timeout_multiplier,
        "engine": engine,
    }
    vis_agents = [name for name in args.agents.split(",") if name in vis.AGENT_PROFILES]
    if vis_agents:
        # The Vis agents run the build and the profiles of profiles.toml.
        record["vis"] = vis.run_record(vis_agents)
    # Several `run` calls can share one round, so read, append and replace under a lock.
    with open(jobs / "ctb-runs.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        runs = json.loads(path.read_text()) if path.is_file() else []
        runs.append(record)
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(runs, indent=2) + "\n")
        os.replace(temp, path)


def rows(jobs: Path) -> list[dict]:
    if not jobs.is_dir():
        return []
    return [
        {
            "agent": trial.agent,
            "model": trial.model,
            "task": trial.task,
            "reward": trial.reward,
            "error": trial.error,
            "input": trial.input_tokens,
            "output": trial.output_tokens,
        }
        for trial in read_trials(jobs)
    ]


def summary(args: argparse.Namespace) -> None:
    table = rows(ROOT / "jobs" / args.round)
    levels = {t["name"]: t["level"] for t in load_tasks()}
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in table:
        groups.setdefault((row["agent"], row["model"]), []).append(row)
    print(
        f"{'agent':15} {'model':28} {'pass':>7} {'easy':>6} {'hard':>6} {'errors':>6} {'in_med':>9}"
    )
    for (agent, model), items in sorted(groups.items()):

        def passed(rows_):
            return sum(1 for r in rows_ if (r["reward"] or 0) >= 1)

        # Harbor names a task with its dataset, for example terminal-bench/<task>.
        easy = [r for r in items if levels.get(r["task"].rpartition("/")[2]) == "easy"]
        hard = [r for r in items if levels.get(r["task"].rpartition("/")[2]) == "hard"]
        inputs = [r["input"] for r in items if isinstance(r["input"], int)]
        median = int(statistics.median(inputs)) if inputs else "-"
        print(
            f"{agent:15} {model:28} {passed(items):>3}/{len(items):<3} "
            f"{passed(easy):>2}/{len(easy):<3} {passed(hard):>2}/{len(hard):<3} "
            f"{sum(1 for r in items if r['error']):>6} {median:>9}"
        )
    if args.json:
        Path(args.json).write_text(json.dumps(table, indent=2))


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def harbor_trial(jobs: Path, trial: Trial) -> HarborTrial | None:
    """Return the first finished trial of a ctb job, or None."""
    for path in sorted((jobs / trial.job).glob("*/result.json")):
        if (found := read_trial(path)) is not None:
            return found
    return None


def evidence_record(root: Path, path: Path) -> dict:
    """Path, size and SHA-256 of one evidence file, or of the target of a symbolic link."""
    name = path.relative_to(root).as_posix()
    if path.is_symlink():
        target = os.readlink(path)
        raw = target.encode()
        digest = hashlib.sha256(raw).hexdigest()
        return {
            "path": name,
            "type": "symlink",
            "target": target,
            "bytes": len(raw),
            "sha256": digest,
        }
    return {"path": name, "bytes": path.stat().st_size, "sha256": file_sha256(path)}


def seal_evidence(root: Path, name: str) -> Path:
    """Write results/<round>-transcripts-seal.json: the hash of each file of the round and its seal.

    `ctb.seal_guard` checks this list and scans the files before a commit.
    """
    result = root / "results" / f"{name}.json"
    files = [p for p in sorted((root / "jobs" / name).rglob("*")) if p.is_symlink() or p.is_file()]
    body = {
        "files": [evidence_record(root, p) for p in (*files, result)],
        "seals": [{"round": name, "digest": json.loads(result.read_text())["digest"]}],
    }
    body["digest"] = seal_guard.digest(body)
    out = result.with_name(f"{result.stem}-transcripts-seal.json")
    out.write_text(json.dumps(body, indent=2) + "\n")
    return out


def seal(args: argparse.Namespace) -> None:
    """Write results/<round>.json once: run records, one row per trial and result hashes."""
    jobs = ROOT / "jobs" / args.round
    out = RESULTS / f"{args.round}.json"
    if out.exists():
        raise SystemExit(f"{out} is already sealed; run a new round")
    runs_path = jobs / "ctb-runs.json"
    runs = json.loads(runs_path.read_text()) if runs_path.is_file() else []
    if not runs or any(r["dirty"] for r in runs):
        raise SystemExit(f"{args.round} has no run record from a clean harness commit")
    expected = trials(
        args.agents.split(","), args.models.split(","), select_tasks(args.tasks, load_tasks())
    )
    found = {t.job: harbor_trial(jobs, t) for t in expected}
    missing = [job for job, trial in found.items() if trial is None]
    if missing:
        raise SystemExit(f"{len(missing)} trials have no result: {', '.join(missing)}")
    body = seal_round(args.round, runs, found.values(), ROOT)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(body, indent=2) + "\n")
    print(f"sealed {len(body['rows'])} trials in {out.relative_to(ROOT)}, digest {body['digest']}")
    path = seal_evidence(ROOT, args.round)
    print(f"evidence of {args.round} in {path.relative_to(ROOT)}")


def metrics(args: argparse.Namespace) -> None:
    """Write results/<round>-metrics.json from a sealed round and print one row per agent."""
    sealed = RESULTS / f"{args.round}.json"
    if not sealed.is_file():
        raise SystemExit(f"{sealed} does not exist; seal the round first")
    body = round_metrics(ROOT, json.loads(sealed.read_text()))
    out = RESULTS / f"{args.round}-metrics.json"
    out.write_text(json.dumps(body, indent=2) + "\n")
    print(
        f"{'agent':15} {'pass':>6} {'agent_min':>9} {'median':>6} {'cost_usd':>8} {'usd/pass':>8} "
        f"{'input':>10} {'output':>8} {'steps':>5} {'tools':>5} {'subagents':>9}"
    )
    for t in body["agents"]:
        cost = "-" if t["cost_usd"] is None else f"{t['cost_usd']:.2f}"
        per_pass = "-" if t["cost_per_pass_usd"] is None else f"{t['cost_per_pass_usd']:.2f}"
        print(
            f"{t['agent']:15} {t['passed']:>2}/{t['trials']:<3} {t['agent_minutes']:>9} "
            f"{t['median_agent_minutes']:>6} {cost:>8} {per_pass:>8} {t['input']:>10} "
            f"{t['output']:>8} {t['steps']:>5} {t['tool_calls']:>5} {t['subagents']:>9}"
        )
    print(
        f"\n{'agent':15} {'sampled':>7} {'rss_min':>8} {'rss_max':>8} {'median':>8} "
        f"{'cpu%':>6} {'box_cpu%':>8} {'package':>8} {'runtime':>8} {'stalled':>8}"
        "   (MiB; % of one core; seconds that the host did not run the container)"
    )
    for t in body["agents"]:
        mib = {
            k: "-" if t[k] is None else f"{t[k] / 2**20:.0f}"
            for k in (
                "agent_rss_min",
                "agent_rss_max",
                "median_agent_rss_max",
                "package_bytes",
                "runtime_bytes",
            )
        }
        pct = {k: "-" if t[k] is None else t[k] for k in ("agent_cpu_pct", "container_cpu_pct")}
        print(
            f"{t['agent']:15} {t['resource_trials']:>2}/{t['trials']:<4} {mib['agent_rss_min']:>8} "
            f"{mib['agent_rss_max']:>8} {mib['median_agent_rss_max']:>8} {pct['agent_cpu_pct']:>6} "
            f"{pct['container_cpu_pct']:>8} {mib['package_bytes']:>8} {mib['runtime_bytes']:>8} "
            f"{t['stalled_s']:>8}"
        )
    print(f"wrote {out.relative_to(ROOT)}")


def stats(args: argparse.Namespace) -> None:
    """Print each agent's totals over repeated sealed rounds as mean ± sample standard deviation."""
    bodies = []
    for name in args.rounds.split(","):
        sealed = RESULTS / f"{name}.json"
        if not sealed.is_file():
            raise SystemExit(f"{sealed} does not exist; seal the round first")
        bodies.append(round_metrics(ROOT, json.loads(sealed.read_text())))
    groups = repeated(bodies)
    if args.json:
        Path(args.json).write_text(json.dumps(groups, indent=2) + "\n")

    def cell(s, digits=1):
        if s is None:
            return "-"
        sd = "-" if s["sd"] is None else f"{s['sd']:.{digits}f}"
        return f"{s['mean']:.{digits}f} ± {sd}"

    print(
        f"{'agent':15} {'rounds':>6} {'pass':>12} {'min–max':>7} {'every':>6} {'any':>6} "
        f"{'cost_usd':>13} "
        f"{'agent_min':>13} {'input_M':>11} {'output_k':>13}"
    )
    for g in groups:
        s = g["spread"]
        passes = f"{s['passed']['min']}–{s['passed']['max']}"
        mega = s["input"] and {
            **s["input"],
            "mean": s["input"]["mean"] / 1e6,
            "sd": None if s["input"]["sd"] is None else s["input"]["sd"] / 1e6,
        }
        kilo = s["output"] and {
            **s["output"],
            "mean": s["output"]["mean"] / 1e3,
            "sd": None if s["output"]["sd"] is None else s["output"]["sd"] / 1e3,
        }
        r = g["reliability"]
        every, some = f"{r['every_round']}/{r['tasks']}", f"{r['any_round']}/{r['tasks']}"
        print(
            f"{g['agent']:15} {len(g['rounds']):>6} {cell(s['passed']):>12} {passes:>7} "
            f"{every:>6} {some:>6} "
            f"{cell(s['cost_usd'], 2):>13} {cell(s['agent_minutes']):>13} {cell(mega, 2):>11} "
            f"{cell(kilo):>13}"
        )
    tasks = sorted({t for g in groups for t in g["tasks"]})
    print(f"\npasses per task\n{'task':32} " + " ".join(f"{g['agent'][:14]:>14}" for g in groups))
    for task in tasks:
        cells = []
        for g in groups:
            t = g["tasks"].get(task)
            cells.append(f"{t['passed']}/{t['trials']}" if t else "-")
        print(f"{task.removeprefix('terminal-bench/'):32} " + " ".join(f"{c:>14}" for c in cells))


def report(args: argparse.Namespace) -> None:
    """Write the HTML report of every trial under --jobs to --out."""
    from ctb.report.render import build

    jobs, out = Path(args.jobs).resolve(), Path(args.out).resolve()
    if not jobs.is_dir():
        raise SystemExit(f"{jobs} does not exist")
    trials = build(jobs, out, args.workers)
    print(f"wrote {len(trials)} trials to {out / 'index.html'}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="ctb", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("fetch", help="get the Python toolkit and every agent for the CPU of ctb.arch")
    run_parser = sub.add_parser("run", help="run the matrix in Harbor")
    run_parser.add_argument(
        "--round", required=True, help="a name, or RUN/rN to put round N in one run of rounds"
    )
    run_parser.add_argument("--agents", default=DEFAULT_AGENTS)
    run_parser.add_argument("--models", default=",".join(MODELS))
    run_parser.add_argument("--tasks", default="all", help="all, easy, hard or names")
    run_parser.add_argument("--parallel", type=int, default=1)
    run_parser.add_argument(
        "--timeout-multiplier", type=float, default=0.25, help="of the 8 h task timeout; 0.25 = 2 h"
    )
    run_parser.add_argument(
        "--allow-emulation",
        action="store_true",
        help="run on a host of another CPU than ctb.arch; the run record marks the round as emulated",
    )
    summary_parser = sub.add_parser("summary", help="PASS table of one round")
    summary_parser.add_argument("--round", required=True)
    summary_parser.add_argument("--json")
    seal_parser = sub.add_parser("seal", help="write results/<round>.json once, with hashes")
    seal_parser.add_argument("--round", required=True)
    seal_parser.add_argument("--agents", default=DEFAULT_AGENTS)
    seal_parser.add_argument("--models", default=",".join(MODELS))
    seal_parser.add_argument("--tasks", default="all", help="all, easy, hard or names")
    metrics_parser = sub.add_parser("metrics", help="cost, time and token table of a sealed round")
    metrics_parser.add_argument("--round", required=True)
    stats_parser = sub.add_parser(
        "stats", help="mean ± sd of each agent over repeated sealed rounds"
    )
    stats_parser.add_argument("--rounds", required=True, help="comma separated sealed rounds")
    stats_parser.add_argument("--json", help="also write the groups to this file")
    report_parser = sub.add_parser("report", help="HTML report of every trial and its transcript")
    report_parser.add_argument("--jobs", default=str(ROOT / "jobs"))
    report_parser.add_argument("--out", default=str(ARTIFACTS / "report"))
    report_parser.add_argument("--workers", type=int, help="processes; the default is up to 8")
    args = parser.parse_args(argv)
    commands = {
        "fetch": lambda _: fetch(),
        "run": run,
        "summary": summary,
        "seal": seal,
        "metrics": metrics,
        "stats": stats,
        "report": report,
    }
    commands[args.command](args)


if __name__ == "__main__":
    main()
