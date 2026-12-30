import re
import unittest
from pathlib import Path
from unittest import mock

from ctb import public_report as report
from ctb import public_transcripts as pub


class TranscriptTests(unittest.TestCase):
    def payload(self, text="A harmless tool result"):
        return {
            "schema": 3,
            "result_sha256": "a" * 64,
            "events": [
                {
                    "kind": "tool",
                    "name": "exec",
                    "text": text,
                    "input": None,
                    "output": None,
                    "commands": [{"name": "shell", "input": "ls", "output": "a.txt"}],
                }
            ],
            "verification": [
                {
                    "kind": "suite",
                    "name": "Test run",
                    "status": "failed",
                    "ms": 900,
                    "text": "2 tests",
                },
                {
                    "kind": "test",
                    "name": "test_a",
                    "status": "failed",
                    "ms": 12,
                    "text": "assert 1",
                },
                {
                    "kind": "log",
                    "name": "Verifier output",
                    "status": None,
                    "ms": None,
                    "text": "ok",
                },
            ],
        }

    def test_scrub_known_and_encoded_credentials(self):
        values = pub.secret_variants(["synthetic-private-value-123456"])
        for value in values:
            clean = pub.scrub("before " + value + " after", values)
            self.assertNotIn(value, clean)
            self.assertIn(pub.REDACTED, clean)
            self.assertEqual(clean, pub.scrub(clean, values))

    def test_patterns_and_paths_are_removed(self):
        for text in (
            "password='sample-password'",
            "Authorization: Bearer abcdefghijklmnop",
            "sk-" + "Z" * 40,
            "ghp_" + "A" * 40,
            "eyJabcdef.abcdefghi.signature",
            "/Users/example/task",
            # The Podman VM mounts /Users, so its mount table shows a path without that part.
            "1373 1382 0:41 /example/curated-terminal-benchmark/artifacts/jobs /logs rw",
            "-----BEGIN " + "PRIVATE KEY-----\nexample\n-----END PRIVATE KEY-----",
            '"encrypted_content": "opaque-data"',
        ):
            clean = pub.scrub(text)
            self.assertNotEqual(clean, text)
            self.assertEqual(clean, pub.scrub(clean))
            with self.assertRaises(ValueError):
                pub.validate_payload(self.payload(text), "a" * 64)

    def test_generic_credentials_and_all_cookies_are_removed(self):
        for text in (
            "AWS_SECRET_ACCESS_KEY=" + "Q" * 40,
            "GITHUB_TOKEN=" + "Q" * 40,
            "NPM_TOKEN=" + "Q" * 40,
            "Cookie: session=firstprivatevalue; other=secondprivatevalue",
        ):
            clean = pub.scrub(text)
            self.assertNotIn("Q" * 40, clean)
            self.assertNotIn("secondprivatevalue", clean)
            self.assertEqual(clean, pub.scrub(clean))
            with self.assertRaises(ValueError):
                pub.validate_payload(self.payload(text), "a" * 64)

    def test_roundtrip_nonempty_and_unicode(self):
        data = self.payload("Zażółć 日本語 <script>alert(1)</script>")
        raw = report.encoded(data)
        self.assertEqual(pub.unpack(pub.pack(raw)), raw)
        self.assertEqual(pub.validate_payload(pub.decode(raw), "a" * 64), data)

    def test_nested_commands_are_scanned_and_have_a_closed_shape(self):
        for change in (
            {"output": "GITHUB_TOKEN=" + "Q" * 40},
            {"input": "/Users/example/task"},
            {"secret": "x"},
            {"name": 1},
        ):
            data = self.payload()
            data["events"][0]["commands"][0].update(change)
            with self.assertRaises(ValueError):
                pub.validate_payload(data, "a" * 64)
        for commands in (None, "bad", [None], [{}]):
            data = self.payload()
            data["events"][0]["commands"] = commands
            with self.assertRaises(ValueError):
                pub.validate_payload(data, "a" * 64)

    def test_extra_fields_and_wrong_types_fail(self):
        for key, value in (("kind", "unknown"), ("name", {}), ("text", 1), ("secret", "x")):
            data = self.payload()
            data["events"][0][key] = value
            with self.assertRaises(ValueError):
                pub.validate_payload(data, "a" * 64)
        for events in ([], None, "bad", [{}] * 20_001):
            data = self.payload()
            data["events"] = events
            with self.assertRaises(ValueError):
                pub.validate_payload(data, "a" * 64)

    def test_verification_entries_have_a_closed_shape(self):
        for index, key, value in (
            (0, "kind", "stdout"),
            (1, "status", "broken"),
            (1, "status", None),
            (2, "status", "passed"),
            (1, "ms", -1),
            (1, "ms", 1.5),
            (1, "name", ""),
            (2, "text", "token=" + "Q" * 40),
            (1, "secret", "x"),
        ):
            data = self.payload()
            data["verification"][index][key] = value
            with self.assertRaises(ValueError):
                pub.validate_payload(data, "a" * 64)
        data = self.payload()
        del data["verification"]
        with self.assertRaises(ValueError):
            pub.validate_payload(data, "a" * 64)

    def test_gzip_trailing_data_extra_members_and_bomb_fail(self):
        raw = pub.pack(report.encoded(self.payload()))
        for value in (
            raw + b"hidden",
            raw + raw,
            raw[:10],
            b"",
            pub.pack(b"x" * (pub.MAX_EXPANDED + 1)),
        ):
            with self.assertRaises((ValueError, pub.zlib.error)):
                pub.unpack(value)
        damaged = bytearray(raw)
        damaged[3] = 8  # A filename field could hide data outside the JSON payload.
        with self.assertRaises(ValueError):
            pub.unpack(bytes(damaged))

    def test_duplicate_keys_rejected(self):
        with self.assertRaises(ValueError):
            pub.decode('{"schema":1,"schema":1}')

    def test_the_viewer_accepts_the_published_manifest(self):
        # Report: at 300 trials the manifest passed the 64 KiB limit of the viewer, and no
        # transcript opened. Each other check had passed.
        root = Path(__file__).resolve().parents[1]
        viewer = (pub.STATIC / "viewer.js").read_text()
        [limit] = re.findall(r"const MAX_MANIFEST = (\d+);", viewer)
        self.assertEqual(int(limit), pub.MAX_MANIFEST)
        size = len((root / "public/transcript-hashes.json").read_bytes())
        self.assertLess(size, pub.MAX_MANIFEST)

    def test_a_manifest_over_the_limit_of_the_viewer_is_refused(self):
        row = {"sha256": "a" * 64, "bytes": 1, "expanded_bytes": 1, "events": 1, "checks": 1}
        hashes = [f"{n:064x}" for n in range(3)]
        comparison = {"rows": [{"result_sha256": h} for h in hashes]}
        manifest = {"schema": pub.SCHEMA, "transcripts": dict.fromkeys(hashes, row)}
        pub.manifest_check(manifest, comparison)
        size = len(report.encoded(manifest))
        with mock.patch.object(pub, "MAX_MANIFEST", size - 1), self.assertRaises(ValueError):
            pub.manifest_check(manifest, comparison)

    def test_the_viewer_tells_why_a_transcript_does_not_open(self):
        viewer = (pub.STATIC / "viewer.js").read_text()
        self.assertNotIn("catch (_)", viewer)
        self.assertIn("error.message", viewer)
