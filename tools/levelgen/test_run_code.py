#!/usr/bin/env python3
"""Standard-library tests for Null Run's shareable run codes."""

import base64
import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import run_code


class RunCodeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.generator = self.root / run_code.GENERATOR_NAME
        self.generator.write_text("# test generator\n", encoding="utf-8")
        self.library = self.root / "chunk_library.json"
        self.library.write_text('{"templates": []}\n', encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def create(self, seed=42, settings=None):
        return run_code.create_run_code(
            seed, settings, self.generator, self.library
        )

    def test_round_trip_is_deterministic_and_bound_to_inputs(self):
        first = self.create()
        second = self.create()
        self.assertEqual(first, second)
        self.assertTrue(first.startswith("NR1."))
        payload = run_code.decode_run_code(first)
        self.assertEqual(payload["seed"], 42)
        self.assertEqual(payload["settings"], {})
        self.assertEqual(
            payload["generator_sha256"],
            hashlib.sha256(self.generator.read_bytes()).hexdigest(),
        )
        self.assertEqual(
            payload["library_sha256"],
            hashlib.sha256(self.library.read_bytes()).hexdigest(),
        )

    def test_compatibility_detects_generator_and_library_changes(self):
        payload = run_code.decode_run_code(self.create())
        self.assertTrue(run_code.compatibility(
            payload, self.generator, self.library
        )["compatible"])
        self.generator.write_text("# changed\n", encoding="utf-8")
        self.library.write_text('{"templates": [1]}\n', encoding="utf-8")
        status = run_code.compatibility(payload, self.generator, self.library)
        self.assertFalse(status["compatible"])
        self.assertEqual(status["mismatches"], [
            "generator_sha256", "library_sha256"
        ])

    def test_payload_tampering_is_rejected(self):
        code = self.create()
        prefix, encoded, checksum = code.split(".")
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        payload = json.loads(raw)
        payload["seed"] = 43
        changed = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        encoded_changed = base64.urlsafe_b64encode(changed).rstrip(b"=").decode()
        with self.assertRaisesRegex(run_code.RunCodeError, "checksum mismatch"):
            run_code.decode_run_code(f"{prefix}.{encoded_changed}.{checksum}")

    def test_checksum_tampering_is_rejected(self):
        prefix, payload, checksum = self.create().split(".")
        replacement = ("A" if checksum[0] != "A" else "B") + checksum[1:]
        with self.assertRaisesRegex(run_code.RunCodeError, "checksum|canonical"):
            run_code.decode_run_code(f"{prefix}.{payload}.{replacement}")

    def test_malformed_codes_are_rejected(self):
        bad_codes = [
            "", "NR2.a.a", "NR1.only-two", "NR1...", "NR1.***.***",
            "NR1." + "A" * 5000 + ".AA",
        ]
        for code in bad_codes:
            with self.subTest(code=code[:40]), self.assertRaises(run_code.RunCodeError):
                run_code.decode_run_code(code)

    def _code_for_raw_payload(self, raw):
        encoded = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
        checksum = hashlib.sha256(run_code._CHECKSUM_DOMAIN + raw).digest()[:16]
        checked = base64.urlsafe_b64encode(checksum).rstrip(b"=").decode()
        return f"NR1.{encoded}.{checked}"

    def test_duplicate_json_keys_are_rejected_even_with_valid_checksum(self):
        payload = run_code.decode_run_code(self.create())
        pairs = list(payload.items())
        raw = ("{" + ",".join(
            json.dumps(k) + ":" + json.dumps(v) for k, v in pairs
        ) + ',"seed":42}').encode()
        with self.assertRaisesRegex(run_code.RunCodeError, "duplicate JSON key"):
            run_code.decode_run_code(self._code_for_raw_payload(raw))

    def test_invalid_seeds_and_settings_are_rejected_at_creation(self):
        for seed in (True, 0, -1, 1.5, run_code.MAX_SEED + 1):
            with self.subTest(seed=seed), self.assertRaises(run_code.RunCodeError):
                self.create(seed=seed)
        with self.assertRaisesRegex(run_code.RunCodeError, "does not support"):
            self.create(settings={"difficulty": "hard"})

    def test_unknown_or_missing_payload_fields_are_rejected(self):
        payload = run_code.decode_run_code(self.create())
        for mutate in (
            lambda p: p.pop("seed"),
            lambda p: p.update(extra=True),
            lambda p: p.update(format=2),
            lambda p: p.update(generator_sha256="XYZ"),
        ):
            changed = dict(payload)
            mutate(changed)
            raw = json.dumps(changed, sort_keys=True, separators=(",", ":")).encode()
            with self.subTest(changed=changed), self.assertRaises(run_code.RunCodeError):
                run_code.decode_run_code(self._code_for_raw_payload(raw))

    def test_cli_create_and_inspect(self):
        code = self.create(seed=7)
        output = io.StringIO()
        with mock.patch.object(run_code, "create_run_code", return_value=code) as create:
            with contextlib.redirect_stdout(output):
                result = run_code.main(["create", "--seed", "7"])
        self.assertEqual(result, 0)
        self.assertEqual(output.getvalue().strip(), code)
        create.assert_called_once_with(7)

        output = io.StringIO()
        with mock.patch.object(run_code, "compatibility", return_value={"compatible": True}):
            with contextlib.redirect_stdout(output):
                result = run_code.main(["inspect", code])
        self.assertEqual(result, 0)
        self.assertEqual(json.loads(output.getvalue())["payload"]["seed"], 7)

    def test_reproduce_regenerates_reproves_and_exports(self):
        self.generator.write_text(
            "from dataclasses import dataclass\n"
            "@dataclass\n"
            "class Certificate:\n"
            "    passed: bool\n"
            "    reason: str\n"
            "def generate_level(seed):\n"
            "    return {'seed': seed}\n"
            "def prove_completability(level):\n"
            "    return Certificate(level['seed'] == 42, 'test failure')\n"
            "def export_level_json(level):\n"
            "    return {'rooms': [], 'seed': level['seed']}\n",
            encoding="utf-8",
        )
        code = self.create(seed=42)
        output = self.root / "level.json"
        document = run_code.reproduce_run(
            code, output, self.generator, self.library
        )
        self.assertTrue(document["proof"]["passed"])
        self.assertEqual(document["level"]["seed"], 42)
        self.assertEqual(json.loads(output.read_text()), document)

    def test_reproduce_fails_closed_on_incompatible_inputs(self):
        code = self.create()
        self.library.write_text("{}\n", encoding="utf-8")
        with self.assertRaisesRegex(run_code.RunCodeError, "do not match"):
            run_code.reproduce_run(
                code, self.root / "level.json", self.generator, self.library
            )


if __name__ == "__main__":
    unittest.main()
