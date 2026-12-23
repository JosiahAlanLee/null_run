# Shareable seeded run codes

`run_code.py` creates a portable `NR1` code for a CISTERN generator seed. The
code binds that seed to the exact SHA-256 hashes of the generator and chunk
library, so a recipient can check compatibility before spending time on a run.

## Create, inspect, and reproduce

From the repository root:

```sh
# Create a code and optionally save it for sharing.
python3 tools/levelgen/run_code.py create --seed 42 --output run.nr1

# Validate its structure, checksum, fields, and local compatibility.
python3 tools/levelgen/run_code.py inspect run.nr1

# Regenerate, re-run the completability proof, and export JSON.
# This command requires NumPy, as does the generator itself.
python3 tools/levelgen/run_code.py reproduce run.nr1 --output reproduced-level.json
```

`create` and `inspect` use only the Python standard library. `reproduce` imports
`nullrun_cyclic_generator_and_proof.py`, calls `generate_level(seed)`, calls
`prove_completability(level)` again, refuses a failed certificate, and writes the
run payload, compatibility result, proof certificate, and exported level to one
JSON document.

The generator now resolves `chunks/chunk_library.json` relative to its own file
instead of using a developer-specific absolute path.

## Format and fail-closed behavior

An NR1 code has three dot-separated parts: the format marker, canonical
base64url-encoded JSON, and a truncated SHA-256 checksum. The payload contains:

- format version `1`;
- the generator filename and its SHA-256 hash;
- the chunk library's SHA-256 hash;
- an integer seed from 1 through 2^63 - 1;
- a settings object.

The current generator has no configurable run settings, so the settings object
must be empty. Non-empty settings are rejected rather than silently ignored.
Decoding also rejects non-canonical base64url, invalid checksums, duplicate JSON
keys, missing or unknown fields, unsupported versions, and invalid hashes or
seeds. Reproduction refuses generator or library hash mismatches.

The checksum detects accidental corruption and casual edits; it is **not a
cryptographic signature**. Anyone can recompute an unkeyed checksum. Share codes
through a trusted channel when provenance matters.

Exact source hashes intentionally make compatibility conservative: even a
non-behavioral generator edit requires creating a fresh code. This is preferable
to claiming that different code reproduced the same run.

## Tests

```sh
cd tools/levelgen
python3 -m unittest -v test_run_code.py
```

The suite covers deterministic round trips, input hashes, compatibility
mismatches, corruption, malformed input, duplicate keys, strict field and seed
validation, CLI wiring, and the reproduce/export flow using a small fake
generator. It does not replace the generator's NumPy verification suite.
