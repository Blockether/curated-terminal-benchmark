"""Node and one npm agent in one local archive, so that a trial downloads neither of them.

Harbor gets nvm, Node and the package from the network in each trial, and one failed download
ends the trial before its model starts. `ctb fetch` builds the archive once with a pinned Node.
The files go to the folder that nvm uses. Harbor reads ~/.nvm/nvm.sh before each command of
these agents; here that file only puts this Node first on PATH.
"""

import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from harbor.environments.base import BaseEnvironment

from ctb import arch
from ctb.paths import ARTIFACTS

VERSION = "22.24.0"
_CPU = {"arm64": "arm64", "amd64": "x64"}[arch.ARCH]
ASSET = f"node-v{VERSION}-linux-{_CPU}.tar.gz"
URL = f"https://nodejs.org/dist/v{VERSION}/{ASSET}"
SHA256 = {
    "arm64": "c43161714546e5d65752727747aa2cec49248b03429bc26d406a8c1b097cee85",
    "x64": "041b90ba23e6cdf953295aa9eb437e4eba1e161eb492d52b63c1860ae428a463",
}[_CPU]
VERSIONS = "$HOME/.nvm/versions/node"
UPLOAD = "/tmp/ctb-node.tar.gz"
BUILD = """set -euo pipefail
mkdir -p "/n/v$VERSION"
tar -xzf "/x/$NODE" -C "/n/v$VERSION" --strip-components=1
export PATH="/n/v$VERSION/bin:$PATH"
npm install -g --no-audit --no-fund $FLAGS "$PACKAGE"
"$COMMAND" --version
tar -czf "/x/$OUT" -C /n "v$VERSION"
"""


@dataclass(frozen=True)
class Package:
    """An npm package with the command that it installs."""

    name: str
    version: str
    command: str
    flags: str = ""

    def archive(self) -> Path:
        """The local archive. Its name changes with the version of the agent, of Node and ARCH."""
        return ARTIFACTS / f"{self.command}-{self.version}-node-{VERSION}-{arch.ARCH}.tar.gz"


def build(node: Path, package: Package) -> Path:
    """Install the package into the Node archive in an arch.PLATFORM container."""
    target = package.archive()
    partial = target.with_name(target.name + ".partial")
    partial.unlink(missing_ok=True)
    values = {
        "VERSION": VERSION,
        "NODE": node.name,
        "OUT": partial.name,
        "PACKAGE": f"{package.name}@{package.version}",
        "COMMAND": package.command,
        "FLAGS": package.flags,
    }
    subprocess.run(
        ["podman", "run", "--rm", "--platform", arch.PLATFORM, "-v", f"{target.parent}:/x"]
        + [part for name, value in values.items() for part in ("-e", f"{name}={value}")]
        + ["docker.io/library/debian:bookworm-slim", "bash", "-c", BUILD],
        check=True,
    )
    # A running round uploads the archive for each trial, so replace it in one step.
    partial.replace(target)
    return target


def install_command(command: str) -> str:
    """Unpack the uploaded archive for the agent user, and check that the agent starts."""
    path = f'export PATH="{VERSIONS}/v{VERSION}/bin:$PATH"'
    return (
        f'set -e; mkdir -p "{VERSIONS}"; rm -rf "{VERSIONS}/v{VERSION}"; '
        f'tar -xzf {UPLOAD} --no-same-owner -C "{VERSIONS}"; '
        f"printf '%s\\n' {shlex.quote(path)} > ~/.nvm/nvm.sh; . ~/.nvm/nvm.sh; "
        f"node --version; {command} --version"
    )


async def install(agent, environment: BaseEnvironment, package: Package) -> None:
    """Give the agent user Node and the package. This needs no network."""
    archive = package.archive()
    if not archive.is_file():
        raise FileNotFoundError(f"Missing agent archive: {archive}; run `uv run ctb fetch`.")
    await environment.upload_file(archive, UPLOAD)
    await agent.exec_as_root(environment, command=f"chmod 644 {UPLOAD}")
    await agent.exec_as_agent(environment, command=install_command(package.command))
    await agent.exec_as_root(environment, command=f"rm -f {UPLOAD}")
