#!/usr/bin/env python3
"""Create, inspect, and reproduce checksummed Null Run seed codes.

The code format and its validation use only the Python standard library. The
``reproduce`` command additionally imports the NumPy-based level generator.
"""

import argparse
import base64
import binascii
import dataclasses
import hashlib
import hmac
import importlib.util
import json
from pathlib import Path
import sys

FORMAT = "NR1"
PAYLOAD_KEYS = {
    "format", "generator", "generator_sha256", "library_sha256", "seed", "settings"
}
GENERATOR_NAME = "nullrun_cyclic_generator_and_proof.py"
MAX_CODE_LENGTH = 4096
MAX_SEED = 2**63 - 1
_CHECKSUM_DOMAIN = b"null-run-run-code-v1\0"
_CHECKSUM_BYTES = 16
_HERE = Path(__file__).resolve().parent
DEFAULT_GENERATOR = _HERE / GENERATOR_NAME
DEFAULT_LIBRARY = _HERE / "chunks" / "chunk_library.json"


class RunCodeError(ValueError):
    """A run code is malformed, tampered with, or incompatible."""


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _b64encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text, label):
    if not text or not text.isascii():
        raise RunCodeError(f"{label} is not non-empty ASCII base64url")
    try:
        raw = base64.b64decode(
            text + "=" * (-len(text) % 4), altchars=b"-_", validate=True
        )
    except (binascii.Error, ValueError) as exc:
        raise RunCodeError(f"{label} is invalid base64url") from exc
    if _b64encode(raw) != text:
        raise RunCodeError(f"{label} is not canonical base64url")
    return raw


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RunCodeError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _validate_payload(payload):
    if not isinstance(payload, dict) or set(payload) != PAYLOAD_KEYS:
        raise RunCodeError("payload must contain exactly the NR1 fields")
    if payload["format"] != 1:
        raise RunCodeError("unsupported run-code format version")
    if payload["generator"] != GENERATOR_NAME:
        raise RunCodeError("run code names a different generator")
    for key in ("generator_sha256", "library_sha256"):
        value = payload[key]
        if (
            not isinstance(value, str)
            or len(value) != 64
            or any(c not in "0123456789abcdef" for c in value)
        ):
            raise RunCodeError(f"{key} must be a lowercase SHA-256 hex digest")
    seed = payload["seed"]
    if isinstance(seed, bool) or not isinstance(seed, int) or not 1 <= seed <= MAX_SEED:
        raise RunCodeError(f"seed must be an integer from 1 through {MAX_SEED}")
    # The current generator exposes no settings. Reject them rather than silently
    # accepting a code whose requested behavior this version cannot reproduce.
    if payload["settings"] != {}:
        raise RunCodeError("this generator version does not support run settings")
    return payload


def create_run_code(seed, settings=None, generator_path=DEFAULT_GENERATOR,
                    library_path=DEFAULT_LIBRARY):
    """Return a deterministic NR1 code bound to the exact generator and library."""
    if settings is None:
        settings = {}
    payload = {
        "format": 1,
        "generator": GENERATOR_NAME,
        "generator_sha256": _sha256(generator_path),
        "library_sha256": _sha256(library_path),
        "seed": seed,
        "settings": settings,
    }
    _validate_payload(payload)
    raw = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    checksum = hashlib.sha256(_CHECKSUM_DOMAIN + raw).digest()[:_CHECKSUM_BYTES]
    return f"{FORMAT}.{_b64encode(raw)}.{_b64encode(checksum)}"


def decode_run_code(code):
    """Check integrity and strictly validate a code; return its payload dictionary."""
    if not isinstance(code, str) or not code or len(code) > MAX_CODE_LENGTH:
        raise RunCodeError(f"code must be a string of at most {MAX_CODE_LENGTH} characters")
    parts = code.split(".")
    if len(parts) != 3 or parts[0] != FORMAT:
        raise RunCodeError("code must have the form NR1.<payload>.<checksum>")
    raw = _b64decode(parts[1], "payload")
    checksum = _b64decode(parts[2], "checksum")
    if len(checksum) != _CHECKSUM_BYTES:
        raise RunCodeError("checksum has the wrong length")
    expected = hashlib.sha256(_CHECKSUM_DOMAIN + raw).digest()[:_CHECKSUM_BYTES]
    if not hmac.compare_digest(checksum, expected):
        raise RunCodeError("checksum mismatch; the code is corrupt or tampered with")
    try:
        payload = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RunCodeError("payload is not valid UTF-8 JSON") from exc
    return _validate_payload(payload)


def compatibility(payload, generator_path=DEFAULT_GENERATOR,
                  library_path=DEFAULT_LIBRARY):
    """Compare a decoded payload with the exact local reproduction inputs."""
    current = {
        "generator_sha256": _sha256(generator_path),
        "library_sha256": _sha256(library_path),
    }
    mismatches = [
        key for key, value in current.items() if payload[key] != value
    ]
    return {"compatible": not mismatches, "mismatches": mismatches, "current": current}


def _load_generator(path):
    spec = importlib.util.spec_from_file_location("nullrun_run_code_generator", path)
    if spec is None or spec.loader is None:
        raise RunCodeError(f"cannot load generator from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise RunCodeError(f"generator import failed: {exc}") from exc
    return module


def reproduce_run(code, output_path, generator_path=DEFAULT_GENERATOR,
                  library_path=DEFAULT_LIBRARY):
    """Validate compatibility, regenerate, re-prove, and export one level as JSON."""
    payload = decode_run_code(code)
    status = compatibility(payload, generator_path, library_path)
    if not status["compatible"]:
        raise RunCodeError(
            "local inputs do not match the code: " + ", ".join(status["mismatches"])
        )
    generator = _load_generator(generator_path)
    level = generator.generate_level(payload["seed"])
    certificate = generator.prove_completability(level)
    if not certificate.passed:
        raise RunCodeError(f"completability proof failed: {certificate.reason}")
    document = {
        "run_code": payload,
        "compatibility": status,
        "proof": dataclasses.asdict(certificate),
        "level": generator.export_level_json(level),
    }
    destination = Path(output_path)
    destination.write_text(
        json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return document


def _read_code(value):
    if not value.startswith(FORMAT + "."):
        candidate = Path(value)
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8").strip()
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    create = subparsers.add_parser("create", help="create a code for a seed")
    create.add_argument("--seed", type=int, required=True)
    create.add_argument("--output", type=Path, help="also write the code to this file")

    inspect = subparsers.add_parser("inspect", help="validate and inspect a code")
    inspect.add_argument("code", help="NR1 code or a file containing one")

    reproduce = subparsers.add_parser("reproduce", help="regenerate and export a level")
    reproduce.add_argument("code", help="NR1 code or a file containing one")
    reproduce.add_argument("--output", type=Path, required=True)

    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            code = create_run_code(args.seed)
            if args.output:
                args.output.write_text(code + "\n", encoding="utf-8")
            print(code)
        elif args.command == "inspect":
            payload = decode_run_code(_read_code(args.code))
            print(json.dumps({
                "payload": payload,
                "compatibility": compatibility(payload),
            }, indent=2, sort_keys=True))
        else:
            document = reproduce_run(_read_code(args.code), args.output)
            print(json.dumps({
                "output": str(args.output),
                "seed": document["run_code"]["seed"],
                "proof_passed": document["proof"]["passed"],
            }, sort_keys=True))
    except (OSError, RunCodeError) as exc:
        parser.exit(2, f"error: {exc}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
