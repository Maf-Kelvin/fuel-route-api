"""Dataset version: one hash over every input that can change station data."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

IMPORT_LOGIC_VERSION = "5"  # bump when cleaning or matching rules change


def file_sha256(path: Path | None) -> str:
    """Hash a file's bytes. An absent optional file hashes as an empty file."""
    content = Path(path).read_bytes() if path and Path(path).exists() else b""
    return hashlib.sha256(content).hexdigest()


def dataset_version(
    *, file_hash: str, gazetteer_hash: str, overrides_hash: str,
    boundary_hash: str, logic_version: str = IMPORT_LOGIC_VERSION,
    osm_hash: str = "", geocoder_config: str = "",
) -> str:
    """SHA-256 of the canonical JSON of the version inputs.

    `osm_hash` covers the OSM extracts and `geocoder_config` the matching rules and
    thresholds, so changing either produces a new dataset version.
    """
    payload = {
        "csv": file_hash,
        "gazetteer": gazetteer_hash,
        "overrides": overrides_hash,
        "boundary": boundary_hash,
        "logic": logic_version,
        "osm": osm_hash,
        "geocoder": geocoder_config,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
