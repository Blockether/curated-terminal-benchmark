"""Harbor's Codex agent with the Python toolkit of every curated agent."""

from harbor.agents.installed.codex import Codex as HarborCodex
from harbor.environments.base import BaseEnvironment

from ctb import node
from ctb.resources import npm_footprint
from ctb.toolkit import Toolkit

CODEX_PACKAGE = "@openai/codex"


class Codex(Toolkit, HarborCodex):
    """Harbor's Codex, unchanged except for the toolkit and a local package. Its name stays `codex`."""

    FOOTPRINT = npm_footprint(f"{CODEX_PACKAGE}*")

    def package(self) -> node.Package:
        return node.Package(CODEX_PACKAGE, self._version, "codex")

    async def install(self, environment: BaseEnvironment) -> None:
        # No link in /usr/local/bin: it would hide the Node of a task. Each command reads nvm.sh.
        await self.ensure_system_dependencies(environment, ("curl", "bash", "ripgrep"))
        await node.install(self, environment, self.package())
