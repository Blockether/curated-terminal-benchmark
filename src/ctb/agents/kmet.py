"""kmet (github.com/kmetia/kmet-agent) in one-shot print mode."""

import shlex
from collections.abc import Mapping

from edn_format import Keyword, loads
from harbor.models.agent.context import AgentContext

from ctb import arch, credentials
from ctb.agents.base import EFFORT, CuratedAgent, min_token_seconds
from ctb.lines import lines
from ctb.paths import ARTIFACTS
from ctb.resources import files_footprint

KMET = "/installed-agent/kmet"
STREAM = "kmet.edn"
# The pinned master commit of github.com/kmetia/kmet-agent.
COMMIT = "bded17fbf3deaaed907abba358eebfdc9c92f2e2"
ARCHIVE_NAME = f"kmet-{COMMIT[:8]}-{arch.KMET}.tar.gz"
# The Codex catalog of kmet has no gpt-6.2-sol yet. This models.edn adds it with the values of
# the gpt-6.1-sol entry: 6.2 Sol has the same efforts, rates and limits.
MODELS_EDN = """{:providers
 {:openai-codex
  {:models
   [{:id "gpt-6.2-sol"
     :name "GPT-6.2 Sol"
     :api :openai-codex-responses
     :base-url "https://chatgpt.com/backend-api"
     :reasoning true
     :thinking-level-map {:high "high" :low "low" :max "max" :medium "medium"
                          :minimal "low" :off nil :xhigh "xhigh"}
     :input [:text :image]
     :cost {:input 2 :output 10 :cache-read 0.1 :cache-write 2.5}
     :context-window 500000
     :max-tokens 128000
     :compat {:supports-openai-grammar-tools true
              :supports-tool-search true
              :supports-additional-tools true
              :supports-mid-convo-system-messages true}}]}}}
"""


class Kmet(CuratedAgent):
    ARCHIVE = ARTIFACTS / ARCHIVE_NAME
    FOOTPRINT = files_footprint(package=(KMET,))
    #: Session tool selection passed as `--tools`; empty keeps kmet's defaults.
    TOOLS = ""

    @staticmethod
    def name() -> str:
        return "kmet"

    def get_version_command(self) -> str:
        return f"{KMET} --version"

    def secret_files(self) -> dict[str, str]:
        access = credentials.codex_vis(min_token_seconds())
        return {
            ".kmet/agent/auth.edn": credentials.kmet_auth_edn("openai-codex", access),
            ".kmet/agent/models.edn": MODELS_EDN,
        }

    def command(self, instruction: str) -> str:
        model = f"openai-codex/{self.model}"
        tools = f"--tools {self.TOOLS} " if self.TOOLS else ""
        # A native Babashka binary takes user.home from passwd, not from $HOME.
        return (
            "export KMET_CODING_AGENT_DIR=$HOME/.kmet/agent; "
            f"{KMET} --mode edn --session-dir /logs/agent/kmet-sessions {tools}"
            f"--model {model} --thinking {EFFORT} {shlex.quote(instruction)} "
            f"> /logs/agent/{STREAM} 2> /logs/agent/kmet-stderr.log"
        )

    def populate_context_post_run(self, context: AgentContext) -> None:
        path = self.logs_dir / STREAM
        if not path.is_file():
            return
        totals = {key: 0 for key in ("input", "output", "cache-read")}
        found = False
        for line in lines(path, prefix="{:type :message-end"):
            # Parallel tool writes can interleave; only finalized messages carry usage.
            if not line.startswith("{:type :message-end,") and not line.startswith(
                "{:type :message-end "
            ):
                continue
            event = loads(line)
            if not isinstance(event, Mapping) or event.get(Keyword("type")) != Keyword(
                "message-end"
            ):
                continue
            message = event.get(Keyword("message")) or {}
            if message.get(Keyword("role")) != Keyword("assistant"):
                continue
            usage = message.get(Keyword("usage"))
            if usage:
                found = True
                totals["input"] += usage.get(Keyword("input_tokens"), 0) or 0
                totals["output"] += usage.get(Keyword("output_tokens"), 0) or 0
                details = usage.get(Keyword("input_tokens_details")) or {}
                totals["cache-read"] += details.get(Keyword("cached_tokens"), 0) or 0
        if found:
            context.n_input_tokens = totals["input"]
            context.n_cache_tokens = totals["cache-read"]
            context.n_output_tokens = totals["output"]


class KmetEvalOnly(Kmet):
    """kmet with only the eval tool selected (`--tools eval`), everything else as kmet."""

    TOOLS = "eval"

    @staticmethod
    def name() -> str:
        return "kmet-eval-only"
