"""Vis with and without Council subagents, on one pinned build and named profiles."""

import hashlib
import json
import os
import shlex
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path
from typing import ClassVar

from harbor.agents.installed.base import BaseInstalledAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from ctb import arch, credentials, toolkit
from ctb.agents.base import (
    AGENT_HOME,
    EFFORT,
    FAMILIES,
    VERBOSITY,
    CuratedAgent,
    min_token_seconds,
    split_model,
)
from ctb.lines import lines
from ctb.paths import ARTIFACTS, ROOT
from ctb.resources import files_footprint

#: Vis providers of the benchmark families. They use the subscription token files.
PROVIDERS = {"openai": "openai-codex"}
#: Other Vis providers read an API key from this host variable.
API_KEYS = {"zai-coding-plan": "ZAI_CODING_API_KEY"}
SETTINGS = ROOT / "profiles.toml"
VIS = "/installed-agent/vis-agent"
LOGS = "/logs/agent"
TRACE = f"{LOGS}/vis-trace.jsonl"
TRAJECTORY = f"{LOGS}/trajectory.json"
STAMP = "vis-agent-native.build"
#: The extensions of every profile, from the Extension Center. Each build gets its own archive.
EXTENSIONS = {"Blockether/vis-lang-python": "1.20.0"}
#: The extensions archive. Setup unpacks it into the agent home, outside the timed agent run.
EXTRAS = "/installed-agent/extras"
EXTENSIONS_UPLOAD = f"{EXTRAS}/vis-extensions.tar.gz"
#: VIS_RUNTIME_DIR: worker sockets and temporary files of Vis, apart from the task's /tmp.
#: It is in the agent home, so clean() removes it before the verifier runs.
RUNTIME = "$HOME/.vis-runtime"
# Install the extensions with the pinned build, then start Vis once to prepare their environments.
EXTENSION_BUILD = """set -euo pipefail
apt-get update -qq >/dev/null && apt-get install -y -qq ca-certificates git >/dev/null 2>&1
mkdir -p /installed-agent && tar -xzf "/x/$BUNDLE" -C /installed-agent
export HOME=/tmp/ctb-home VIS_HOME=/tmp/ctb-home/.vis
mkdir -p "$VIS_HOME"
for spec in $EXTENSIONS; do
  /installed-agent/vis-agent extension install "${spec%@*}" --version "${spec#*@}" --global --trust
done
prepare() { timeout 300 /installed-agent/vis-agent --db :memory -p -- x >/dev/null 2>&1 || true; }
prepare
# The stamp of each environment digests the site-packages mtime in milliseconds, but a tar member
# keeps whole seconds. Round the mtime down and prepare again, so the unpacked stamp still matches.
for site in "$VIS_HOME"/extensions/*/*/.venv-*/lib/python*/site-packages; do
  touch -m -d "@$(stat -c %Y "$site")" "$site"
done
prepare
rm -rf "$VIS_HOME/logs"
prepare
grep -h 'loaded Python extension' "$VIS_HOME"/logs/*/*.log
# Fail the build if a start after the unpack would prepare an environment again.
grep -h -A1 '::reload-phases' "$VIS_HOME"/logs/*/*.log \
  | grep -o '{:phase :environment, :ms [0-9]*' | awk '{ print } $NF + 0 > 1000 { bad = 1 } END { exit bad }'
tar -czf "/x/$OUT" -C "$VIS_HOME" extensions python/pycache
"""
#: Unpack the extensions and their bytecode into the Vis home. The marker comes after a complete
#: unpack, so a repeat skips the work and an interrupted unpack runs again.
UNPACKED = "$HOME/.vis/.ctb-extensions"
UNPACK = (
    f"{{ [ -f {UNPACKED} ] || {{ mkdir -p $HOME/.vis && "
    f"tar -xzf {EXTENSIONS_UPLOAD} -C $HOME/.vis && touch {UNPACKED}; }}; }}"
)
#: Vis 1.10 needs this glibc. An older task image gets the C library of GLIBC_IMAGE, for Vis only.
GLIBC = "2.39"
GLIBC_IMAGE = (
    "docker.io/library/debian@"
    "sha256:ce37a7687975666b0c8a9df65d81d466f03c8bc7296f4e1d36ecc5e4a592e0e7"
)
GLIBC_DIR = "/installed-agent/glibc"
# Pack the C library and the two Vis programs that load it. The programs keep their code: only the
# loader path and the library path in their headers change, so no child process sees the library.
GLIBC_BUILD = """set -euo pipefail
apt-get update -qq >/dev/null && apt-get install -y -qq patchelf libstdc++6 libgcc-s1 >/dev/null 2>&1
mkdir -p /w/glibc /w/bundle && cd /w && tar -xzf "/x/$BUNDLE" -C bundle
loader=$(basename "$(patchelf --print-interpreter bundle/vis-agent-native)")
for lib in "$loader" libc.so.6 libm.so.6 libstdc++.so.6 libgcc_s.so.1 libdl.so.2 libpthread.so.0 \
    librt.so.1 libresolv.so.2; do
  cp -L "$(dirname "$(find /usr/lib -name libc.so.6 | head -n 1)")/$lib" glibc/
done
cd bundle
programs=$(ls vis-agent-native runtimes/micropython/*/micropython)
for program in $programs; do
  patchelf --set-interpreter "$DIR/$loader" --set-rpath "$DIR" "$program"
done
tar -czf "/x/$OUT" $programs -C /w glibc
"""
#: Unpack that archive over the bundle, but only on an image with an older glibc.
GLIBC_UNPACK = (
    "have=$(getconf GNU_LIBC_VERSION | cut -d' ' -f2); "
    f'if [ "$(printf \'%s\\n\' {GLIBC} "$have" | sort -V | head -n 1)" != {GLIBC} ]; then '
    "tar -xzf /tmp/ctb-glibc.tar.gz -C /installed-agent && chmod -R a+rX /installed-agent; fi; "
    "rm /tmp/ctb-glibc.tar.gz"
)
CHUNK = 1 << 20


def settings() -> dict:
    """The build pin and the profiles of profiles.toml."""
    return tomllib.loads(SETTINGS.read_text(encoding="utf-8"))


def archive(build: dict) -> Path:
    """The local copy of the pinned bundle. `fetch` puts it there."""
    return ARTIFACTS / "vis-builds" / str(build["run_id"]) / build["asset"]


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def stamp(path: Path) -> list[str]:
    """The build stamp of a bundle: version, commit, track and build data."""
    with tarfile.open(path) as bundle:
        for member in bundle:
            if Path(member.name).name == STAMP and member.isfile():
                handle = bundle.extractfile(member)
                if handle is not None:
                    return handle.read().decode("utf-8").split()
    raise ValueError(f"{path} has no {STAMP}")


def check(path: Path, build: dict) -> None:
    """Refuse a bundle that is not the pinned build."""
    if not path.is_file():
        raise FileNotFoundError(f"Missing Vis build {path}; run `uv run ctb fetch`.")
    digest = file_sha256(path)
    if digest != build["sha256"]:
        raise ValueError(f"{path} has sha256 {digest}, not the pinned {build['sha256']}")


def extensions_archive(build: dict) -> Path:
    """The local extensions archive of one build, its bundle and EXTENSIONS. `fetch` makes it next to the bundle.

    The name digests EXTENSIONS, so a new extension pin builds a new archive.
    """
    pins = hashlib.sha256(json.dumps(EXTENSIONS, sort_keys=True).encode()).hexdigest()[:12]
    return archive(build).with_name(
        build["asset"].replace("vis-agent", f"vis-extensions-{pins}", 1)
    )


def build_extensions(build: dict) -> Path:
    """Install EXTENSIONS with the pinned bundle in an arch.PLATFORM container and pack them."""
    bundle, target = archive(build), extensions_archive(build)
    partial = target.with_name(target.name + ".partial")
    partial.unlink(missing_ok=True)
    specs = " ".join(f"{name}@{version}" for name, version in EXTENSIONS.items())
    subprocess.run(
        ["podman", "run", "--rm", "--platform", arch.PLATFORM, "-v", f"{bundle.parent}:/x"]
        + ["-e", f"BUNDLE={bundle.name}", "-e", f"EXTENSIONS={specs}", "-e", f"OUT={partial.name}"]
        + ["docker.io/library/debian:bookworm-slim", "bash", "-c", EXTENSION_BUILD],
        check=True,
    )
    partial.replace(target)
    return target


def glibc_archive(build: dict) -> Path:
    """The local archive that lets this build run on an image with an older glibc."""
    return archive(build).with_name(build["asset"].replace("vis-", "vis-glibc-", 1))


def build_glibc(build: dict) -> Path:
    """Pack the C library of GLIBC_IMAGE and the programs of the pinned bundle that load it."""
    bundle, target = archive(build), glibc_archive(build)
    partial = target.with_name(target.name + ".partial")
    partial.unlink(missing_ok=True)
    subprocess.run(
        ["podman", "run", "--rm", "--platform", arch.PLATFORM, "-v", f"{bundle.parent}:/x"]
        + ["-e", f"BUNDLE={bundle.name}", "-e", f"DIR={GLIBC_DIR}", "-e", f"OUT={partial.name}"]
        + [GLIBC_IMAGE, "bash", "-c", GLIBC_BUILD],
        check=True,
    )
    partial.replace(target)
    return target


def fetch(build: dict | None = None) -> Path:
    """Download the pinned release or workflow artifact, then check its commit and sha256.

    GitHub keeps a dry-run artifact for 7 days. After that, only the local copy is left.
    """
    build = build or settings()["build"]
    target = archive(build)
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ctb-vis-", dir=target.parent) as work:
            if build.get("release"):
                command = ["gh", "release", "download", build["release"], "-p", build["asset"]]
            else:
                name = build.get("artifact", build["asset"])
                command = ["gh", "run", "download", str(build["run_id"]), "-n", name]
            subprocess.run(command + ["-R", build["repo"], "-D", work], check=True)
            download = Path(work) / build["asset"]
            commit = stamp(download)[1]
            if commit != build["commit"]:
                raise ValueError(
                    f"Run {build['run_id']} built {commit}, not the pinned {build['commit']}"
                )
            check(download, build)
            download.replace(target)
    check(target, build)
    if "artifact" in build:
        if not glibc_archive(build).is_file():
            build_glibc(build)
    elif not extensions_archive(build).is_file():
        build_extensions(build)
    return target


def provider_model(model_name: str | None) -> tuple[str, str]:
    """A benchmark model, or `provider/model` for a Vis provider with an API key."""
    family, _, model = (model_name or "").partition("/")
    if family in API_KEYS and model:
        return family, model
    if family not in FAMILIES:
        allowed = [f"{f}/{m}" for f, m in FAMILIES.items()] + [f"{p}/<model>" for p in API_KEYS]
        raise ValueError(f"Use --model {', '.join(allowed)}; got {model_name!r}")
    return split_model(model_name)


def toggle_list(toggles: dict) -> str:
    """The `--toggles` value: `name=value` pairs, with booleans in lower case."""
    return ",".join(
        f"{name}={str(value).lower() if isinstance(value, bool) else value}"
        for name, value in toggles.items()
    )


def overlay(base: dict, extra: dict) -> dict:
    """Merge `extra` into `base`; nested tables merge, other values replace."""
    merged = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = overlay(merged[key], value)
        else:
            merged[key] = value
    return merged


def result_frame(path: Path) -> dict | None:
    """Read the last `result` frame of a full-trace JSON stream."""
    if not path.is_file():
        return None
    result = None
    for line in lines(path, errors="replace"):
        try:
            frame = json.loads(line)
        except json.JSONDecodeError:
            continue
        if frame.get("event") == "result" and isinstance(frame.get("payload"), dict):
            result = frame["payload"]
    return result


def count(value: object) -> int | None:
    """A token count, or None for a value that is not a whole number."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if value < 0 or int(value) != value:
        return None
    return int(value)


class VisSolo(CuratedAgent):
    """One Vis agent: Council and subagents off.

    The Harbor kwarg `profile` selects another profile of profiles.toml.
    """

    PROFILE = "solo"
    # The launcher and the engine binary, without a web app; its embedded Python is the runtime.
    FOOTPRINT = files_footprint(
        package=(VIS, f"{VIS}-native"),
        runtime=(f"{VIS}-python",),
        extensions=(f"{AGENT_HOME}/.vis/extensions",),
    )

    def __init__(self, *args, profile: str | None = None, **kwargs) -> None:
        # CuratedAgent.__init__ accepts only the two benchmark models. Vis also runs
        # providers with an API key (ctb.suite), so this class checks the model.
        BaseInstalledAgent.__init__(self, *args, **kwargs)
        self.family, self.model = provider_model(self.model_name)
        found = settings()
        self.profile_name = profile or self.PROFILE
        if self.profile_name not in found["profiles"]:
            names = ", ".join(sorted(found["profiles"]))
            raise ValueError(f"Unknown Vis profile {self.profile_name!r}; use one of {names}")
        self.profile = found["profiles"][self.profile_name]
        # A profile can pin its own build over [build], so one arm can run a newer build.
        self.build = {**found["build"], **self.profile.get("build", {})}
        self.ARCHIVE = archive(self.build)

    @staticmethod
    def name() -> str:
        return "vis-solo"

    def get_version_command(self) -> str:
        return f"{VIS} --version"

    async def install(self, environment: BaseEnvironment) -> None:
        check(self.ARCHIVE, self.build)
        extensions = extensions_archive(self.build)
        if not extensions.is_file():
            raise FileNotFoundError(f"Missing Vis extensions {extensions}; run `uv run ctb fetch`.")
        await super().install(environment)
        await environment.upload_file(extensions, "/tmp/ctb-extensions.tar.gz")
        await self.exec_as_root(
            environment,
            command=f"mkdir -p {EXTRAS} && "
            f"mv /tmp/ctb-extensions.tar.gz {EXTENSIONS_UPLOAD} && chmod a+r {EXTENSIONS_UPLOAD}",
        )
        # Unpack as the agent user now, so the timed run does not pay for it. clean() removes the
        # agent home before the verifier, so the agent command unpacks it again when it is missing.
        await self.exec_as_agent(environment, command=UNPACK.replace("$HOME", AGENT_HOME))

    def secret_files(self) -> dict[str, str]:
        if self.family == "openai":
            access = credentials.codex_vis(min_token_seconds())
            return {".vis/openai-codex-auth.json": credentials.vis_codex_file(access)}
        return {}

    def secret_env(self) -> dict[str, str]:
        name = API_KEYS.get(self.family)
        if name is None:
            return {}
        key = os.environ.get(name)
        if not key:
            raise RuntimeError(f"{name} is required on the Harbor host")
        return {name: key}

    def task_text(self, instruction: str) -> str:
        """The task instruction with the `instruction_note` of the profile, if it has one."""
        note = self.profile.get("instruction_note")
        return f"{instruction}\n\n{note}" if note else instruction

    def command(self, instruction: str) -> str:
        provider = PROVIDERS.get(self.family, self.family)
        config = overlay(
            {
                "providers": [{"id": provider}],
                "default_provider": provider,
                "default_model": self.model,
            },
            self.profile.get("config", {}),
        )
        flags = [f"--name {shlex.quote(self.profile_name)}"]
        flags.append("--persist" if self.profile.get("persist") else "--db :memory")
        # Vis sends `verbosity` only to models that take it, so it is safe for every family.
        toggles = {"verbosity": VERBOSITY, **self.profile.get("toggles", {})}
        flags.append(f"--toggles {shlex.quote(toggle_list(toggles))}")
        if "extensions" in self.profile:
            names = ",".join(self.profile["extensions"]) or "none"
            flags.append(f"--extensions {shlex.quote(names)}")
        effort = self.profile.get("effort", EFFORT)
        setup = (
            f"{UNPACK} && "
            f"mkdir -m 700 -p {RUNTIME} && mkdir -m 700 -p {RUNTIME}/tmp && "
            f"export VIS_RUNTIME_DIR={RUNTIME} TMPDIR={RUNTIME}/tmp "
            f"VIS_PYTHON_PACKAGES={toolkit.PACKAGES} && "
        )
        setup += "".join(
            f"export {name}={shlex.quote(str(value))} && "
            for name, value in self.profile.get("env", {}).items()
        )
        if self.profile.get("path"):
            # Extensions find `vis-agent` on PATH, for example for `vis-agent python --shared`.
            prefix = ":".join(shlex.quote(directory) for directory in self.profile["path"])
            setup += f'export PATH={prefix}:"$PATH" && '

        # JSON is valid YAML, so the overlay needs no YAML writer.
        return (
            f"mkdir -p $HOME/.vis && printf %s {shlex.quote(json.dumps(config))} "
            f"> $HOME/.vis/config.yml && export VIS_HOME=$HOME/.vis && {setup}"
            f"{VIS} {' '.join(flags)} --model {provider}/{self.model} "
            f"--reasoning-effort {shlex.quote(effort)} --trajectory {TRAJECTORY} "
            # Vis runs a one-shot prompt only after -p: a bare prompt is an unknown command.
            f"--full-trace-json-stream -p -- {shlex.quote(self.task_text(instruction))} "
            f"> {TRACE} 2> {LOGS}/vis-stderr.log; status=$?; "
            # clean() removes the Vis home, so keep its logs and stall reports for diagnosis.
            f"cp -R $HOME/.vis/logs {LOGS}/vis-logs 2>/dev/null; exit $status"
        )

    def populate_context_post_run(self, context: AgentContext) -> None:
        result = result_frame(self.logs_dir / "vis-trace.jsonl")
        if result is None:
            return
        tokens = result.get("tokens") or {}
        context.n_input_tokens = count(tokens.get("input"))
        context.n_cache_tokens = count(tokens.get("cached"))
        context.n_output_tokens = count(tokens.get("output"))
        estimate = (result.get("cost") or {}).get("total_cost")
        if isinstance(estimate, bool) or not isinstance(estimate, int | float):
            estimate = None
        # A subscription bills no price for each trial, so context.cost_usd stays None.
        context.metadata = {
            "vis": {
                "model": self.model_name,
                "profile": self.profile_name,
                "instruction_note": self.profile.get("instruction_note"),
                "build": {key: self.build[key] for key in ("run_id", "commit", "sha256")},
                "extensions": EXTENSIONS,
                "error_count": sum(
                    isinstance(block, dict) and block.get("type") == "error"
                    for block in result.get("content") or []
                ),
                "duration_ms": result.get("duration-ms", result.get("duration_ms")),
                "iteration_count": result.get("iteration-count", result.get("iteration_count")),
                "estimated_metered_api_cost_usd": estimate,
                "eval": result.get("eval"),
            }
        }


class VisTeam(VisSolo):
    """Vis with Council on: the leader can run subagents with council.run."""

    PROFILE = "team"

    @staticmethod
    def name() -> str:
        return "vis-team"


class Vis(VisSolo):
    """Vis 1.10 or later: one engine binary with the language tools and the runtimes in the bundle.

    Its one-shot command has no --reasoning-effort and no JSON trace. The configuration sets the
    effort, --json gives the totals of the run and --trajectory keeps its steps. The build pin of
    the profile names the workflow `artifact` that holds the bundle.
    """

    PROFILE = "prompt-short"
    ENGINE = "/installed-agent/vis-agent-native"
    RESULT = f"{LOGS}/vis-result.json"
    FOOTPRINT = files_footprint(package=(ENGINE,), runtime=("/installed-agent/runtimes",))
    #: The thinking level of Vis that sends this effort to GPT.
    LEVELS: ClassVar[dict[str, str]] = {"medium": "balanced"}

    @staticmethod
    def name() -> str:
        return "vis"

    def get_version_command(self) -> str:
        return f"{self.ENGINE} --version"

    async def install(self, environment: BaseEnvironment) -> None:
        check(self.ARCHIVE, self.build)
        glibc = glibc_archive(self.build)
        if not glibc.is_file():
            raise FileNotFoundError(f"Missing Vis C library {glibc}; run `uv run ctb fetch`.")
        await CuratedAgent.install(self, environment)
        await environment.upload_file(glibc, "/tmp/ctb-glibc.tar.gz")
        await self.exec_as_root(environment, command=GLIBC_UNPACK)

    def command(self, instruction: str) -> str:
        provider = PROVIDERS.get(self.family, self.family)
        level = self.LEVELS[self.profile.get("effort", EFFORT)]
        config = overlay(
            {
                "providers": [{"id": provider, "reasoning_level": level}],
                "default_provider": provider,
                "default_model": self.model,
            },
            self.profile.get("config", {}),
        )
        return (
            f"mkdir -p $HOME/.vis && printf %s {shlex.quote(json.dumps(config))} "
            f"> $HOME/.vis/config.yml && export VIS_HOME=$HOME/.vis && "
            f"mkdir -m 700 -p {RUNTIME} && export VIS_RUNTIME_DIR={RUNTIME} && "
            f"{self.ENGINE} -p --json --name {shlex.quote(self.profile_name)} "
            f"--model {provider}/{self.model} --trajectory {TRAJECTORY} "
            f"-- {shlex.quote(self.task_text(instruction))} "
            f"> {self.RESULT} 2> {LOGS}/vis-stderr.log; status=$?; "
            # The gateway outlives the command. Stop it, so it does not run beside the verifier.
            f"{self.ENGINE} gateway stop > {LOGS}/vis-stop.log 2>&1; "
            f"cp -R $HOME/.vis/logs {LOGS}/vis-logs 2>/dev/null; exit $status"
        )

    def populate_context_post_run(self, context: AgentContext) -> None:
        path = self.logs_dir / "vis-result.json"
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        tokens, cost = result.get("tokens") or {}, result.get("cost") or {}
        context.n_input_tokens = count(tokens.get("input"))
        context.n_cache_tokens = count(tokens.get("cached"))
        context.n_output_tokens = count(tokens.get("output"))
        # A subscription bills no price for each trial, so context.cost_usd stays None.
        context.metadata = {
            "vis": {
                "model": self.model_name,
                "profile": self.profile_name,
                "build": {key: self.build[key] for key in ("run_id", "commit", "sha256")},
                "status": result.get("status"),
                "duration_ms": result.get("duration_ms"),
                "iteration_count": result.get("iteration_count"),
                "tokens": tokens,
                "estimated_metered_api_cost_usd": cost.get("total_cost"),
            }
        }


class VisPromptFull(Vis):
    """The same Vis just before the short prompt."""

    PROFILE = "prompt-full"

    @staticmethod
    def name() -> str:
        return "vis-prompt-full"


class VisPromptCheck(VisPromptFull):
    """The full prompt with one more sentence: check the real path, not a mock."""

    PROFILE = "prompt-check"

    @staticmethod
    def name() -> str:
        return "vis-prompt-check"


#: The default profile of each Vis agent of the matrix.
AGENT_PROFILES = {
    cls.name(): cls.PROFILE for cls in (VisSolo, VisTeam, Vis, VisPromptFull, VisPromptCheck)
}


def builds() -> list[dict]:
    """The [build] pin, then each other build that a profile pins over it."""
    found = settings()
    pins = [found["build"]]
    for profile in found["profiles"].values():
        build = {**found["build"], **profile.get("build", {})}
        if build not in pins:
            pins.append(build)
    return pins


def run_record(agents: list[str]) -> dict:
    """The build pin and the profile of each Vis agent in one `ctb run` call."""
    found = settings()
    build = found["build"]
    return {
        "build": {key: build[key] for key in ("repo", "run_id", "commit", "sha256")},
        "extensions": EXTENSIONS,
        # `fetch` builds each extensions archive locally, so the record keeps its digest.
        "extensions_sha256": {
            str(pin["run_id"]): file_sha256(extensions_archive(pin))
            for pin in builds()
            if extensions_archive(pin).is_file()
        },
        "glibc_sha256": {
            str(pin["run_id"]): file_sha256(glibc_archive(pin))
            for pin in builds()
            if "artifact" in pin and glibc_archive(pin).is_file()
        },
        "profiles": {
            agent: {"name": AGENT_PROFILES[agent], **found["profiles"][AGENT_PROFILES[agent]]}
            for agent in agents
            if agent in AGENT_PROFILES
        },
    }


def run_build(run_id: int, repo: str = "Blockether/vis") -> dict:
    """The build pin of one successful native-release.yml run on any branch.

    The commit is the head commit of the run. The bundle stamp must name that commit.
    The sha256 comes from the downloaded bundle, which stays in artifacts/vis-builds/<run_id>/.
    """
    view = subprocess.run(
        ["gh", "run", "view", str(run_id), "-R", repo, "--json", "headSha,conclusion"],
        check=True,
        capture_output=True,
        text=True,
    )
    info = json.loads(view.stdout)
    if info.get("conclusion") != "success":
        raise ValueError(f"Run {run_id} has conclusion {info.get('conclusion')!r}, not success")
    build = {**settings()["build"], "repo": repo, "run_id": run_id, "commit": info["headSha"]}
    build.pop("release", None)
    target = archive(build)
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ctb-vis-", dir=target.parent) as work:
            subprocess.run(
                ["gh", "run", "download", str(run_id), "-R", repo]
                + ["-n", build["asset"], "-D", work],
                check=True,
            )
            (Path(work) / build["asset"]).replace(target)
    commit = stamp(target)[1]
    if commit != build["commit"]:
        target.unlink()
        raise ValueError(f"Run {run_id} built {commit}, not its head commit {build['commit']}")
    build["sha256"] = file_sha256(target)
    return build


def write_pin(build: dict, path: Path | None = None) -> None:
    """Replace the run_id, commit and sha256 of the [build] table of profiles.toml."""
    path = path or SETTINGS
    text = path.read_text(encoding="utf-8")
    head, sep, rest = text.partition("[build]\n")
    if not sep:
        raise ValueError(f"{path} has no [build] table")
    lines = rest.split("\n")
    for index, line in enumerate(lines):
        if line.startswith("["):
            break
        key = line.partition("=")[0].strip()
        if key == "release":
            lines[index] = ""
        if key in ("repo", "run_id", "commit", "sha256"):
            lines[index] = f"{key} = {json.dumps(build[key])}"
    path.write_text(head + sep + "\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1:] == ["fetch"]:
        paths = [fetch(build) for build in builds()]
    elif len(sys.argv) == 3 and sys.argv[1] == "pin":
        pinned = run_build(int(sys.argv[2]))
        write_pin(pinned)
        print(f"pinned run {pinned['run_id']}: commit {pinned['commit']}")
        paths = [archive(pinned)]
    else:
        raise SystemExit("usage: python -m ctb.agents.vis fetch | pin <native-release.yml run id>")
    for path in paths:
        print(f"{path.relative_to(ROOT)}: {path.stat().st_size} B")
