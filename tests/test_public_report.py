import copy
import json
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from ctb import public_report as p


class PublicReportTests(unittest.TestCase):
    def setUp(self):
        self.data = self.comparison()

        root = Path(__file__).resolve().parents[1]
        first = next(iter(p.read(root / "public/report-metrics.json").values()))
        self.metrics = {"c" * 64: {**first, "reward": 1}}

    def comparison(self):
        return {
            "schema": 3,
            "sources": {
                a: [
                    {
                        "round": r,
                        "seal_sha256": "a" * 64,
                        "harness_commits": ["b" * 40],
                        "agent_version": "1.0.0",
                        "emulated": True,
                        "replaced": [],
                    }
                    for r in rounds
                ]
                for a, rounds in p.SELECTION.items()
            },
            "rows": [
                {
                    "agent": a,
                    "run": n,
                    "task": t,
                    "passed": True,
                    "error": None,
                    "result_sha256": "c" * 64,
                    "regraded": None,
                }
                for a, n, _ in p.selected()
                for t in p.TASKS
            ],
        }

    def test_sealed_agent_versions_are_published_and_checked(self):
        root = Path(__file__).resolve().parents[1]
        sources = p.from_seals(root)["sources"]
        seal = p.read(root / "results" / (p.SELECTION["codex"][0] + ".json"))
        self.assertEqual(
            sources["codex"][0]["agent_version"], seal["runs"][0]["pins"]["harnesses"]["codex"]
        )
        self.data["sources"]["codex"][0]["agent_version"] = "<b>1</b>"
        with self.assertRaises(ValueError):
            p.validate(self.data)

    def test_an_interrupted_trial_is_replaced_by_its_repeat(self):
        root = Path(__file__).resolve().parents[1]
        name = p.SELECTION["codex"][0]
        seal = p.read(root / "results" / (name + ".json"))
        [row] = [r for r in seal["rows"] if r["agent"] == "codex"][:1]
        task = row["task"].removeprefix("terminal-bench/")
        repeat = {**copy.deepcopy(seal), "round": "repeat"}
        repeat["rows"] = [{**row, "result_sha256": "e" * 64}]
        # The environment stopped the trial before the agent was installed.
        row.update(error="RuntimeError", agent_version="unknown")
        with tempfile.TemporaryDirectory() as tmp:
            # The temporary folder of macOS is behind a symbolic link, which `read` refuses.
            out = Path(tmp).resolve()
            (out / "public").mkdir()
            (out / p.REGRADES).write_text('{"schema": 1, "rows": []}')
            for body in (seal, repeat):
                body["digest"] = p.digest(body)
                path = out / "results" / (body["round"] + ".json")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(body))
            # Only the first round is in the folder; the real repeats are not.
            with (
                mock.patch.dict(p.SELECTION, {"codex": (name,)}, clear=True),
                mock.patch.dict(p.REPLACED, {("codex", name, task): "repeat"}, clear=True),
            ):
                data = p.from_seals(out)
        [new] = [r for r in data["rows"] if (r["agent"], r["run"], r["task"]) == ("codex", 1, task)]
        self.assertEqual(new["result_sha256"], "e" * 64)
        self.assertEqual(
            data["sources"]["codex"][0]["replaced"],
            [{"task": task, "round": "repeat", "seal_sha256": repeat["digest"]}],
        )
        self.assertEqual(
            data["sources"]["codex"][0]["agent_version"], repeat["rows"][0]["agent_version"]
        )

    def test_a_corrected_grade_is_a_pass_and_the_seal_keeps_the_first_grade(self):
        root = Path(__file__).resolve().parents[1]
        regrades = p.regrades(root)
        rows = {r["result_sha256"]: r for r in p.from_seals(root)["rows"] if r["regraded"]}
        self.assertEqual(set(rows), set(regrades))
        sealed = {
            row["result_sha256"]: row["reward"]
            for agent, _, name in p.selected()
            for _, row in p.round_trials(root, agent, name)[1]
        }
        for key, row in rows.items():
            self.assertTrue(row["passed"])
            self.assertEqual(sealed[key], 0)
            self.assertEqual(row["regraded"]["test"], regrades[key]["test"])

    def test_a_repeat_on_a_later_commit_needs_the_same_agent_side(self):
        root = Path(__file__).resolve().parents[1]
        [(old, new)] = p.VERIFIER_CHANGES
        first = p.sealed(root, "kmet-856fa47/r1")["runs"][0]
        again = p.sealed(root, "kmet-retry-856fa47/r1")["runs"][0]
        self.assertEqual((first["commit"], again["commit"]), (old, new))
        self.assertEqual(p.repeat_setup(first, first), p.repeat_setup(first, again))
        self.assertIsNotNone(p.repeat_setup(first, again))
        # Only the listed pair of commits, and only the verifier files can differ.
        self.assertIsNone(p.repeat_setup(again, first))
        self.assertIsNone(p.repeat_setup(first, {**again, "commit": "0" * 40}))
        self.assertIsNone(p.repeat_setup(first, {**again, "timeout_multiplier": 1.0}))
        pins = {**again["pins"], "effort": "high"}
        self.assertIsNone(p.repeat_setup(first, {**again, "pins": pins}))

    def test_a_corrected_grade_needs_its_evidence(self):
        test = "test_release.py::test_wrong"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()

            def trial(name, reward, statuses):
                folder = root / "jobs" / name / "t"
                (folder / "verifier").mkdir(parents=True, exist_ok=True)
                tests = [{"name": n, "status": s} for n, s in statuses.items()]
                (folder / "verifier/ctrf.json").write_text(json.dumps({"results": {"tests": tests}}))
                result = {
                    "task_name": "terminal-bench/x",
                    "exception_info": None,
                    "verifier_result": {"rewards": {"reward": reward}},
                }
                raw = json.dumps(result).encode()
                (folder / "result.json").write_bytes(raw)
                return f"jobs/{name}/t/result.json", p.hashlib.sha256(raw).hexdigest()

            first, _ = trial("r", 0, {test: "failed", "other": "passed"})
            again, evidence = trial("regrade", 1, {test: "passed", "other": "passed"})
            row = {"task": "terminal-bench/x", "error": None, "reward": 0, "result": first}
            regrade = {"test": test, "evidence": again, "evidence_sha256": evidence}
            p.check_regrade(root, row, regrade)
            for wrong in ({"test": "other"}, {"evidence_sha256": "0" * 64}):
                with self.assertRaises(ValueError):
                    p.check_regrade(root, row, {**regrade, **wrong})
            with self.assertRaises(ValueError):
                p.check_regrade(root, {**row, "error": "RuntimeError"}, regrade)
            # A second failed test is a real failure.
            trial("r", 0, {test: "failed", "other": "failed"})
            with self.assertRaises(ValueError):
                p.check_regrade(root, row, regrade)
            trial("r", 0, {test: "failed", "other": "passed"})
            _, evidence = trial("regrade", 0, {test: "passed", "other": "failed"})
            with self.assertRaises(ValueError):
                p.check_regrade(root, row, {**regrade, "evidence_sha256": evidence})

    def test_only_an_error_or_unrecorded_usage_counts_as_interrupted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = root / "jobs" / "r" / "t" / "result.json"
            result.parent.mkdir(parents=True)
            result.write_bytes(b"{}")
            row = {
                "error": None,
                "result": "jobs/r/t/result.json",
                "result_sha256": p.hashlib.sha256(b"{}").hexdigest(),
            }
            self.assertTrue(p.interrupted(root, {**row, "error": "RuntimeError"}))
            # CI has no packages for ctb.report.trials; a stub gives the loader.
            stub = types.SimpleNamespace(load=lambda *_: {})
            with mock.patch.dict(sys.modules, {"ctb.report.trials": stub}):
                with mock.patch.object(p.layout, "usage", return_value=(10, 0, 5)):
                    self.assertFalse(p.interrupted(root, row))
                with mock.patch.object(p.layout, "usage", return_value=(None, None, None)):
                    self.assertTrue(p.interrupted(root, row))
            with self.assertRaises(ValueError):
                p.interrupted(root, {**row, "result_sha256": "0" * 64})

    def test_render_has_real_results_and_no_external_requests(self):
        text = p.render(self.data, self.metrics).decode()
        self.assertIn(f"{p.trial_count()} trials", text)
        self.assertIn("100.0%", text)
        self.assertIn("photonic-waveguide-routing", text)
        # A canonical link names the page address; the browser does not load it.
        loads = re.findall(
            r'<(?:link(?![^>]*rel="canonical")|script|img|iframe)\b[^>]*\b(?:src|href)="([^"]*)"',
            text,
        )
        self.assertTrue(loads)
        self.assertFalse([u for u in loads if "//" in u or ":" in u])
        self.assertIn('src="report.js?v=', text)

    def test_repeated_rounds_keep_all_attempts_for_the_range(self):
        rounds = ("gpt-bench-b2a4d4a", "second-round")
        single = {a: r[:1] for a, r in p.SELECTION.items()}
        with mock.patch.dict(p.SELECTION, {**single, "codex": rounds}):
            data = self.comparison()
            # Round 2 of Codex passes only the first half of the tasks.
            half = len(p.TASKS) // 2
            for row in data["rows"]:
                if (
                    row["agent"] == "codex"
                    and row["run"] == 2
                    and p.TASKS.index(row["task"]) >= half
                ):
                    row.update(passed=False, result_sha256="d" * 64)
            self.metrics["d" * 64] = {**self.metrics["c" * 64], "reward": 0}
            text = p.render(data, self.metrics).decode()
        rows = self.records(text)["rows"]
        codex = [r for r in rows if r["agent"] == "codex"]
        self.assertEqual(len(codex), 2 * len(p.TASKS))
        self.assertEqual(sum(r["passed"] for r in codex), len(p.TASKS) + half)
        self.assertEqual(sum(r["passed"] for r in codex if r["run"] == 2), half)
        self.assertNotIn('data-view-block', text)

    def records(self, text):
        return json.loads(text.split('id="records">')[1].split('</script>')[0])

    def test_dashboard_only_compares_execution_time(self):
        text = p.render(self.data, self.metrics, transcripts=True).decode()
        for label in (
            "Per round", "Per success", "Show range", "Pareto frontier",
            "Economics", "Resources",
        ):
            self.assertIn(label, text)
        payload = self.records(text)
        self.assertTrue(payload["transcripts"])
        self.assertEqual(len(payload["rows"]), p.trial_count())
        for row in payload["rows"]:
            self.assertEqual(row["agent_ms"], self.metrics[row["result_sha256"]]["agent_ms"])
            self.assertNotIn("run_ms", row)
        self.assertNotIn("<dialog", text)
        self.assertNotIn('data-view="interactions"', text)
        self.assertNotIn("Agent results", text)
        self.assertNotIn("Download CSV", text)
        self.assertNotIn("run_ms", p.assets()["dashboard.js"].decode())

    def test_one_round_for_each_agent_has_no_round_tabs(self):
        with mock.patch.dict(p.SELECTION, {a: r[:1] for a, r in p.SELECTION.items()}):
            text = p.render(self.comparison(), self.metrics).decode()
        self.assertNotIn('data-param="view"', text)

    def test_head_marks_the_agents_with_an_emulated_round(self):
        for agent, sources in self.data["sources"].items():
            for source in sources:
                source["emulated"] = agent == "codex"
        text = p.render(self.data, self.metrics).decode()
        self.assertIn(f"{p.NATIVE} {p.RERUN}", text)
        self.assertIn(">Codex</a>*", text)
        self.assertNotIn("Rosetta", text)

    def test_metrics_reject_unknown_text_and_invalid_numbers(self):
        root = Path(__file__).resolve().parents[1]
        data = p.read(root / "public/comparison.json")
        metrics = p.read(root / "public/report-metrics.json")
        p.validate_metrics(metrics, data)
        key = next(iter(metrics))
        for field, value in (
            ("run_ms", -1),
            ("cost", float("nan")),
            ("tool_calls", True),
            ("secret", "private"),
        ):
            bad = copy.deepcopy(metrics)
            bad[key][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                p.validate_metrics(bad, data)
        with self.assertRaises(ValueError):
            p.validate_metrics({}, data)

    def test_metrics_refuse_a_trial_without_a_compared_value(self):
        row = self.data["rows"][0]
        bad = copy.deepcopy(self.metrics)
        bad[row["result_sha256"]]["cost"] = None
        with self.assertRaisesRegex(
            p.MissingMetrics, rf"{row['agent']} round 1 {row['task']}: cost"
        ):
            p.render(self.data, bad)

    def test_agent_tables_show_the_peak_ram_and_cpu_of_each_agent(self):
        self.metrics["c" * 64].update(
            agent_rss_max=3 * 2**30, agent_cpu_s=90.0, seconds_sampled=600.0
        )
        records = self.records(p.render(self.data, self.metrics).decode())
        for row in records["rows"]:
            self.assertEqual(row["agent_rss_max"], 3 * 2**30)
            self.assertEqual(row["agent_cpu_s"], 90.0)
        bad = copy.deepcopy(self.metrics)
        bad["c" * 64]["agent_rss_max"] = None
        with self.assertRaisesRegex(p.MissingMetrics, "agent_rss_max"):
            p.render(self.data, bad)

    def test_unknown_or_secret_values_fail(self):
        changes = [
            ("agent", "SECRET-canary"),
            ("task", "SECRET-canary"),
            ("error", "SECRET-canary"),
            ("result_sha256", "SECRET-canary"),
            ("passed", "SECRET-canary"),
            ("transcript", "SECRET-canary"),
        ]
        for key, value in changes:
            with self.subTest(key=key):
                data = copy.deepcopy(self.data)
                data["rows"][0][key] = value
                with self.assertRaises(ValueError):
                    p.render(data, self.metrics)
        for key in ("logs", "token", "prompt"):
            data = copy.deepcopy(self.data)
            data[key] = "SECRET-canary"
            with self.assertRaises(ValueError):
                p.validate(data)

    def test_empty_duplicate_and_boundary_inputs_fail(self):
        for rows in (
            [],
            self.data["rows"][:-1],
            self.data["rows"] + self.data["rows"][:1],
            self.data["rows"][:-1] + self.data["rows"][:1],
        ):
            data = {**self.data, "rows": rows}
            with self.assertRaises(ValueError):
                p.validate(data)
        for value in (0, 1, None, float("nan")):
            data = copy.deepcopy(self.data)
            data["rows"][0]["passed"] = value
            with self.assertRaises(ValueError):
                p.validate(data)

    def test_output_extra_hidden_symlink_or_tampered_file_fails(self):
        for kind in ("extra", "hidden", "nested", "symlink", "tamper"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp).resolve()
                for name, raw in p.expected(self.data, self.metrics).items():
                    (out / name).write_bytes(raw)
                p.check_output(out, self.data, self.metrics)
                if kind == "extra":
                    (out / "transcript.txt").write_text("SECRET-canary")
                elif kind == "hidden":
                    (out / ".env").write_text("SECRET-canary")
                elif kind == "nested":
                    (out / "nested").mkdir()
                elif kind == "symlink":
                    (out / "index.html").unlink()
                    (out / "index.html").symlink_to(out / "comparison.json")
                else:
                    (out / "index.html").write_text("SECRET-canary")
                with self.assertRaises(ValueError):
                    p.check_output(out, self.data, self.metrics)

    def test_duplicate_json_keys_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "data.json"
            path.write_text('{"schema":1,"schema":1}')
            with self.assertRaises(ValueError):
                p.read(path)


class AssetRevisionTests(unittest.TestCase):
    def test_changed_asset_changes_browser_url_and_nested_css_urls(self):
        from unittest.mock import patch

        raw = p.source_assets()
        first = p.public_page('<meta charset="utf-8"><script src="report.js"></script>')
        with patch.object(
            p, "source_assets", return_value={**raw, "report.js": raw["report.js"] + b"\n// next"}
        ):
            second = p.public_page('<meta charset="utf-8"><script src="report.js"></script>')
            self.assertNotEqual(first, second)
            revision = p.asset_revision()
            self.assertIn("report.js?v=" + revision, second)
            linked = p.public_page(
                '<meta charset="utf-8"><link rel="stylesheet" href="tokens.css">'
            )
            self.assertIn("tokens.css?v=" + revision, linked)
            self.assertIn(("inter-latin.woff2?v=" + revision).encode(), p.assets()["fonts.css"])
            nested = p.version_assets('<script src="../viewer.js"></script>')
            self.assertIn("../viewer.js?v=" + revision, nested)
            self.assertEqual(p.version_assets(nested), nested)


if __name__ == "__main__":
    unittest.main()
