"""Samizdat built from a pinned commit, through its HTTP API, with full transcript export."""

import json
import shlex
from pathlib import Path
from typing import ClassVar

from harbor.agents.installed.base import PackageSpec
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from ctb import arch
from ctb.agents.base import EFFORT, VERBOSITY, CuratedAgent, proxy_env
from ctb.paths import ARTIFACTS
from ctb.resources import files_footprint

# The newest main commit on 30 November 2026; release v0.3.3 is older.
COMMIT = "b9a0ca0e9850e30b542614d89bab551423e4f7c3"
VERSION = COMMIT[:8]
# The latest jolt release, which samizdat CI also builds with; samizdat needs 0.8.32 or later. Jolt has no arm64 Linux release,
# so `ctb fetch` builds this tag from source on arm64.
JOLT_VERSION = "v0.8.32"
ARCHIVE_NAME = f"samizdat-{VERSION}-{arch.GNU}-linux.tar.gz"
SAMIZDAT = f"/installed-agent/samizdat-{VERSION}-{arch.GNU}-linux/samizdat"
# The eval tool evaluates in a `jolt nrepl-server` child (samizdat.repl.image), so the task needs jolt
# on PATH and the git deps of that child: the archive carries both. Without them every eval answered
# "image-down" (jolt: not found) in round samizdat-46f9b5b/r1.
JOLT = f"/installed-agent/samizdat-{VERSION}-{arch.GNU}-linux/jolt"
#: The Samizdat server and the jolt process of its eval tool run from here.
HOME = str(Path(SAMIZDAT).parent)
RUN_LOG = "samizdat-run.json"


class Samizdat(CuratedAgent):
    ARCHIVE = ARTIFACTS / ARCHIVE_NAME
    # samizdat_drive.py is harness code that only sends the task to the server: it is not counted.
    FOOTPRINT = files_footprint(package=(HOME,))
    SYSTEM_PACKAGES: ClassVar[dict[str, PackageSpec]] = {
        **CuratedAgent.SYSTEM_PACKAGES,
        "samizdat_libraries": PackageSpec(
            commands=(),
            packages={
                # jolt loads ncurses and libuuid.
                "apt-get": ("libsqlite3-0", "libssl3", "libncurses6", "libuuid1"),
                "dnf": ("sqlite-libs", "openssl-libs", "ncurses-libs", "libuuid"),
                "yum": ("sqlite-libs", "openssl-libs", "ncurses-libs", "libuuid"),
                "apk": ("sqlite-libs", "libssl3", "ncurses-libs", "libuuid"),
            },
            always_install=True,
        ),
    }

    @staticmethod
    def name() -> str:
        return "samizdat"

    def get_version_command(self) -> str:
        return f"printf %s {VERSION}"

    async def install(self, environment: BaseEnvironment) -> None:
        await super().install(environment)
        await self.ensure_system_dependencies(environment, ("python3", "samizdat_libraries"))
        await environment.upload_file(
            Path(__file__).with_name("samizdat_drive.py"), "/installed-agent/samizdat_drive.py"
        )

    def config(self) -> str:
        url, _ = proxy_env()
        # The Responses preset of samizdat for GPT-5 and later sets the features and windows; it
        # asks for the reasoning summary itself. The proxy relays /v1/responses with the login.
        return (
            "{:providers {:ctb {:type :openai-responses\n"
            f'                    :base-url "{url}/v1"\n'
            '                    :api-key-env "CTB_PROXY_KEY"\n'
            f'                    :model "{self.model}"\n'
            f'                    :reasoning-effort "{EFFORT}"\n'
            f'                    :text-verbosity "{VERBOSITY}"}}}}\n'
            " :roles {:default :ctb}\n"
            " :approval {:mode :yolo}}\n"
        )

    def secret_files(self) -> dict[str, str]:
        return {"samizdat.edn": self.config()}

    def secret_env(self) -> dict[str, str]:
        return {"CTB_PROXY_KEY": proxy_env()[1]}

    def command(self, instruction: str) -> str:
        return (
            "root=$PWD; "
            f"printf %s {shlex.quote(instruction)} > $HOME/problem.txt; "
            # jolt caps its heap at 25% of the container: 1 GiB in a 4 GB task ran out of memory
            # in round samizdat-5f7010e/r1; 2 GiB, the cap of the 8 GB tasks, did not.
            f'export PATH="$PATH:{JOLT}/bin" JOLT_GITLIBS_DIR={JOLT}/gitlibs; '
            "export JOLT_MAX_HEAP=2g SAMIZDAT_CONFIG_FILE=$HOME/samizdat.edn HARNESS_ROOT=$root "
            "HARNESS_DB=/logs/agent/samizdat.sqlite3 CTB_PROBLEM_FILE=$HOME/problem.txt; "
            f"{SAMIZDAT} --headless > /logs/agent/samizdat-server.log 2>&1 & server=$!; "
            "python3 /installed-agent/samizdat_drive.py > /logs/agent/samizdat-drive.log 2>&1; code=$?; "
            'kill $server 2>/dev/null; rm -rf "$root/.samizdat"; exit $code'
        )

    def populate_context_post_run(self, context: AgentContext) -> None:
        path = self.logs_dir / RUN_LOG
        if not path.is_file():
            return
        run = json.loads(path.read_text()).get("run") or {}
        usage = run.get("usage") or {}
        context.n_input_tokens = usage.get("prompt-tokens")
        context.n_cache_tokens = usage.get("cache-hit-tokens")
        context.n_output_tokens = usage.get("completion-tokens")
        context.metadata = {"samizdat": {"status": run.get("status"), "turns": usage.get("turns")}}
