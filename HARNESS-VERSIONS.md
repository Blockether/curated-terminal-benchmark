# Harness version audit

Checked on 28 December 2026 against official npm metadata and GitHub releases.
Codex, OpenCode, Pi, Kmet and Samizdat moved to their newest versions, and the published rounds use these pins since 30 December 2026. The published rounds before them used the pins of 1 December 2026: Codex 0.172.0, OpenCode 2.4.3, Pi 1.7.0, Kmet `ab7340a7` and Samizdat `b9a0ca0e` with Jolt v0.8.32.

| Harness | Current pin | Latest stable | Result |
| --- | --- | --- | --- |
| Codex | 0.180.0 | 0.180.0 | Pinned on 28 December 2026. 0.166.0 does not know `gpt-6.2-sol`. |
| OpenCode | `@opencode/cli` 2.6.7 | 2.6.7 | Pinned on 28 December 2026. 2.2.5 does not know `gpt-6.2-sol`. The GitHub latest-release endpoint can return the old 1.19.5 release; npm is the source. The `cli-rs` releases on GitHub are previews of a rewrite. |
| Pi | `@earendil-works/pi-coding-agent` 1.12.0 | 1.12.0 | Pinned on 28 December 2026. 1.5.0 does not know `gpt-6.2-sol`. Requires Node 22.19 or later. The experiment arm `pi-shell-only` selects only bash with `--tools bash` (from pull request 3). |
| Kmet | `80db59d80c231e481277801ef84f54281abe27e3` | 0.6.4 | Pinned to the master HEAD on 28 December 2026. It is 59 commits after release 0.6.4 and has the fixes for two errors that ended trials of the earlier rounds: the TLS alert `bad_record_mac` ([issue 33](https://github.com/kmetia/kmet-agent/issues/33)) and a provider error with an empty code ([issue 34](https://github.com/kmetia/kmet-agent/issues/34)). The build needs Babashka 1.13.232 or later. The Codex catalog of the pinned `kmet/ai` still has no `gpt-6.2-sol`, so the harness gives kmet a `models.edn` with that entry. The arm `kmet-eval-only` selects only the eval tool with `--tools`; the codemode and bash-only arms are removed. No local patch: upstream reads an unused `tail` 0 of the read tool as no tail, and this replaces the old `kmet-read-tail-zero` patch. |
| Xi | `xi-agent` 0.6.0 | 0.6.0 | Paused on 1 December 2026, because Xi does not use prompt caching yet. Added from pull request 5 on 22 November 2026, with the npm tarball and its SHA-256. Runs on Bun 1.4.4, pinned with checksums. Three local patches. `xi-codex-settings`: Xi sends no reasoning effort to its Codex provider, so GPT got the provider default low with text verbosity medium; the patch lets the run set effort medium, verbosity low and summary auto, as for every agent. `xi-trace`: Xi keeps the token usage and the times only in memory; the patch writes each model request (start, milliseconds, usage) and each tool call (start, milliseconds, error) to a file. The report reads the calls and tool times from it. `xi-python-claim`: the base prompt says that Python is not available, and in a test run Xi refused a Python task for this reason; the patch removes only that sentence. |
| Wisp | `e6e20f05b2e4fb20f3defd93d62d6da89fbdd418` | none | Development HEAD of `xificurC/wisp` on 19 November 2026; it replaced the history of the old pin `9cddabc`. The repository has no release tags. It is one Python script and runs on the toolkit Python. The local `wisp-missing-git` patch lets it start in task images without git; it is moved to the new line numbers of the script. |
| Samizdat | `6242a8f6052f8639ca55cd1baf0387230b1a1f9e` | 0.3.3 | Development HEAD of `samizdat-code/samizdat` on 28 December 2026. It is built with Jolt v0.8.37, the latest release. It speaks the OpenAI Responses wire through the host proxy. The fetch builds Samizdat from source with the Jolt release archive for the CPU; Jolt has an arm64 archive now. The archive also carries that Jolt and the Git dependencies of the project image, the `jolt nrepl-server` process of the eval tool. With harness commit `46f9b5b` and earlier the task had no Jolt, and each eval call failed. After harness commit `026bb53`, the containers of a Samizdat trial (agent and verifier) have at least 6 GiB of memory, also when the task asks for 4 GiB. The other agents get the memory of the task. The Samizdat server takes 2 GiB, and in a 4 GiB task the server and the agent's own program ran out of memory together. With harness commit `b08afe7` and earlier, Samizdat declared no install paths, so its trials have no agent RAM, CPU or install size. |
| Vis | 0.5.12, `55d9a4e6a7e532b0d9667442e8e914a4180d4345` | 0.5.30 | Pinned on 11 November 2026 with the Linux arm64 release archive, its checksum and `vis-lang-python` 1.16.10. |

## Not added

- Dirge: removed on 22 November 2026. No sealed or published round has a Dirge trial.
- Nodecode (pull request 4): Linux releases up to 0.1.16 are x86_64 only. The benchmark runs natively on arm64, and an emulated arm is not comparable.

## Upgrade policy

Do not change a running or frozen round. Use a new round for updated pins.
Kmet uses Babashka in this benchmark; its separate Jolt build constraints do not apply here.
Samizdat's upstream repository moved to `samizdat-code/samizdat`.

## Sources

- [Codex 0.166.0](https://github.com/openai/codex/releases/tag/rust-v0.166.0)
- [OpenCode 2.2.5](https://github.com/anomalyco/opencode/releases/tag/v2.2.5)
- [Pi 1.5.0](https://github.com/earendil-works/pi/releases/tag/v1.5.0)
- [Pi 1.6.0](https://www.npmjs.com/package/@earendil-works/pi-coding-agent/v/1.6.0)
- [Codex 0.171.0](https://github.com/openai/codex/releases/tag/rust-v0.171.0)
- [Codex 0.180.0](https://github.com/openai/codex/releases/tag/rust-v0.180.0)
- [OpenCode 2.6.7](https://github.com/anomalyco/opencode/releases/tag/v2.6.7)
- [Pi 1.12.0](https://github.com/earendil-works/pi/releases/tag/v1.12.0)
- [Kmet 0.6.4](https://github.com/kmetia/kmet-agent/releases/tag/v0.6.4)
- [Jolt 0.8.37](https://github.com/jolt-lang/jolt/releases/tag/v0.8.37)
- [Nodecode releases](https://github.com/nodecode-ai/nodecode/releases)
- [Kmet 0.2.0](https://github.com/kmetia/kmet-agent/releases/tag/v0.2.0)
- [Kmet changes](https://github.com/kmetia/kmet-agent/compare/b141b2bdf9ee26f6366552b94259ab8a4a40195b...1e4e76aa2d95abedc8ee82258a6feae982ab2e58)
- [Xi 0.6.0](https://github.com/floscr/xi/tree/v0.6.0)
- [xi-agent 0.6.0](https://www.npmjs.com/package/xi-agent/v/0.6.0)
- [Samizdat 0.1.0](https://github.com/samizdat-code/samizdat/releases/tag/v0.1.0)
- [Vis 0.5.4](https://github.com/Blockether/vis/releases/tag/v0.5.4)
