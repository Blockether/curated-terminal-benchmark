# Public comparison and sanitized transcripts

`main` holds source code, result seals, evidence manifests and public transcript hashes.
`gh-pages` holds only the Pages workflow and `site/`: the original report layout, a text viewer, manifests,
and one `.json.gz` transcript for each selected trial. Never upload `jobs/`, `runs/`, raw logs, task
artifacts, or the local HTML report. The public export is a different directory.

## Data boundary

`public_report.py` projects a closed set of agents, tasks, errors, outcomes and hashes.
`public/report-metrics.json` holds reviewed numeric measurements, phase times and known tool
labels for the same result hashes. Unknown fields and tool names are refused. Rewards and
start times must match the seals. The Pages checker does not read source logs.
The public pages use `ctb.report.render` and the original report assets. Fonts are local,
with their Open Font License. Trial HTML has metadata only; transcript text stays in gzip.
Each public page has a canonical address, link preview tags and schema.org data that names
Blockether. `sitemap.xml` lists the index and the trial pages. The transcript viewer page is not indexed.
`public_transcripts.py export` reads the selected local transcripts. It removes current known
credential values and their common encodings, credential-like patterns, opaque credential
fields and local user paths before compression. It does not clip text before the scan.
Each event has a fixed schema with text fields only. This normalized view is not a full raw log.
A trial that failed before its agent started has an explicit status event, not a made-up trace.
A tool call holds the commands that it ran, for example the shell commands of a Codex exec script.
The page shows them inside the row of that tool call, not as separate rows.
Reasoning summaries with no other event between them are one reasoning event.
Each transcript (schema 3) also holds what the verifier ran: CTRF test runs, the verifier output
and the logs of task services from the artifact manifest. Repeat runs list only failed tests.
The trial page shows these entries in a Verification tab next to the Implementation tab.

The export records gzip hashes in `public/transcript-hashes.json` on main. The CI checker
uses that approved manifest, not one supplied by the publication branch. Changed hashes,
unknown fields, missing or duplicate trials, extra files, hidden files, symlinks, invalid gzip
headers, trailing data and oversized expansion stop publication. The checker scans the decoded
text again. It never needs benchmark credentials or access to raw local evidence.

The browser downloads the manifest and the selected gzip file. The viewer and the exporter have the
same limit for the manifest (`MAX_MANIFEST`), so a manifest that no browser accepts is not published.
It checks the hash and size of the gzip file before it expands it with `DecompressionStream`. All event content uses `textContent`, never HTML.
There are no external assets or analytics. A current browser with gzip streaming support is required.

The workflow uses SHA-pinned actions and no persisted checkout credentials. Its check job has
read-only access. A separate deployment job can write Pages and request an identity token.
It uploads only the checked `publication/site` directory. Pushes to `gh-pages` trigger the workflow.
The checker source comes from `main`; publication files come from the triggering commit.

These controls reduce disclosure risk. They do not prove that secrets can never leak from
arbitrary text. Protect both branches, review changes to the exporter and workflow, and
restrict who can modify Actions settings. Repository writers can change these controls.

## Seals

`public_report.SELECTION` lists the sealed rounds of each agent in order. Each round has each task
once, and each row of `public/comparison.json` names its round number (`run`). When an agent has
more than one round, the page shows a Mean tab first: the mean ± the sample standard deviation of
the values per round, and the passes per task. Then it shows one tab for each round. The URL keeps
the selected tab (`view=round-2`) and the General or Normalized tab (`tab=normalized`).

All published trials use `openai/gpt-6.2-sol` with medium reasoning (`public_report.MODEL`).
The publication refuses a trial of another model. The comparison selects 11 tasks for each agent
from its own run `<agent>-<harness commit>` (`public_report.RUNS`), natively on arm64. Codex,
OpenCode and Pi ran on `46f9b5b` (for example `codex-46f9b5b/r1` to `r5`). Samizdat runs on
`856fa47`, after the fixes for its eval tool, its memory and its resource measurement. A Samizdat
trial gets at least 6 GiB of memory; the other agents get the memory of the task.
The agents ran one after the other: Codex, OpenCode, Pi, Samizdat, Kmet eval-only, then Kmet. Add an
agent or a round to `public_report.ROUNDS` only after it is sealed. The results of the earlier model
(gpt-6.1-sol) are removed from `results/` and from the page. Git history keeps them.

A source lists each harness commit of its agent. Each trial gets the setup of the last run record of
its agent that started before the trial. Each published trial must have each compared value: cost,
tokens, calls, tool calls, tool errors, times, and the peak RAM and CPU time of the agent processes.
The publication refuses a trial without one of them and names it. `public_report.REPLACED` names a
trial that infrastructure interrupted and its repeat round. The report accepts a repeat only for a
trial with an error, or for a trial where a lost provider response left the usage of a call
unrecorded (`public_report.interrupted`). The repeat must have the same task checksum, agent
version and setup. A trial that stopped before its agent was installed has no agent version; for it,
the task checksum and the setup must match. Other trials are not substituted.
The repeats of Kmet ran on `19f407e`, a later commit than its first rounds. `public_report.VERIFIER_CHANGES`
permits this pair of commits, because the agent side is equal: three verifiers only show the reason of a
failed test, and `wal-recovery-ordering` accepts each LSN order of concurrent writers.

`public/regrades.json` lists the corrected grades. A trial is in it only when all of this is true:

- It failed exactly one test, and that test contradicted the instruction of the task.
- `task-fixes/` has the corrected test.
- `harbor trials regrade` ran the corrected tests on the saved files of the trial, and all passed.

Each row has the hash of the first result, the name of the failed test, and the path and hash of the
regrade result. `collect_metrics` checks this evidence. The seals and `public/report-metrics.json` keep the
first reward. `public/comparison.json` counts the trial as a pass and names the test in `regraded`. The page
marks it with a check icon. When a test is corrected, regrade every saved solution of that task, not only
the failed ones. A trial that had passed and fails with the corrected test is a failure.

A sealed round can hold a task that is no longer in `public_report.TASKS`, for example
`interleaved-vigenere`. The page and the totals skip it for each agent.

A seal proves that recorded hashes did not change, not fairness or correctness. The rounds run in
a Podman VM on an Apple Silicon Mac: a MacBook Pro with Apple M4 Max (14 cores, 36 GB) and a VM
with 12 CPUs and 12 GiB. A run record without an engine counts as emulated. The page marks an
agent with an emulated round with `*`. New rounds on a host of another CPU need `--allow-emulation`.

`results/*-transcripts-seal.json` contains local evidence paths and hashes, not file contents.
Each round is audited and committed separately within the same expansion budget. No evidence
is omitted. The local hook checks evidence coverage and scans supported archives. Missing agent
evidence is valid only for a documented failure before the agent starts. Configuration, trial
log and exception evidence are still required, hashed and scanned. Incomplete audits block commits.

## Publish an update

1. Finish and audit trials. Seal the original results without changing their outcomes.
2. Update the explicit selection and `public/comparison.json` from `from_seals`.
   Use `public_report.collect_metrics(root)` to collect the matching metrics from local evidence.
   Validate and review them before writing `public/report-metrics.json`. This operation checks
   each source result hash and does not change evidence.
3. Export into a new directory, for example:

   ```sh
   PYTHONPATH=src .venv/bin/python -m ctb.public_transcripts export --out artifacts/public-new
   PYTHONPATH=src .venv/bin/python -m ctb.public_transcripts check --out artifacts/public-new
   ```

4. Run tests and the independent credential scan. Inspect the sanitized output locally.
5. Commit the source, seals, reviewed metrics and hash-only public manifests on `main`. Keep evidence local.
6. Put only the exported site and `.github/workflows/pages.yml` on `gh-pages`. Do not merge main
   into that branch or put source evidence there. Check the exact site again before its commit.
7. Push `main`, then `gh-pages`. The workflow checks and deploys the public branch automatically.
8. Watch the deployment and verify the live page and a transcript. A failed check blocks deployment.

The workflow supports a manual run too. It does not automatically select new benchmark data.

## Public comparison

The cost/time chart always uses agent execution time, excluding setup and verification.
Per round divides totals by rounds; per success divides the same totals (including
failures) by passes. Whiskers span the minimum and maximum of the individual round
values. A round with no successes has no cost or time per success. Pareto membership
uses the displayed basis and overall pass rate, before rounding. Resource usage and
individual trials are available inline. The raw evidence retains all phases.

Equal task content does not make different harnesses, packages or limits equivalent. It also
does not prove equal host load or provider conditions.

New trials use the same pinned Python archive and package inventory. Each agent receives
the same note about `ctb-python` and `ctb-pytest`. Task `python3` stays first on PATH so the
harness does not replace task-specific runtimes. The setup checks package versions before
the agent runs and records `toolkit-inventory.json` and `python-resolution.txt` locally.
These records are evidence, not public transcript payloads. Historical runs are not changed.
Every new trial uses one verifier. It installs the same toolkit before the task tests and
runs them with the same `PATH` as the agent commands.

## Asset updates

All public styles, scripts, font files and nested CSS imports use one content-derived URL
revision. The revision changes when any approved UI asset changes. This prevents a cached
script or stylesheet from a previous deployment from controlling newer HTML. Transcript
payloads keep their existing content hashes and are not changed by a layout update.

## Metric coverage

Missing values never become zero. Provider time and tool time are not inferred from total
agent time. Interrupted runs can lack a final usage record. Full trial time includes
environment setup and verification; agent time is separate. A failed attempt can consume
less without being better, so General resource totals must be read with the pass rate.

Derived report totals use complete run records before partial call records. OpenCode session
exports include visible output and reasoning output in the API list-price equivalent. Invalid
exports have no full-run token or cost total. Samizdat run totals include its side calls.
These reader corrections do not change source results or seals. Re-export and audit normalized
transcripts after reader changes, then approve the new hashes on main. Per-call timings that
were never recorded remain unavailable. API-equivalent cost is not a subscription charge.
