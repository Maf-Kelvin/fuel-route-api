"""Check that OSM licence metadata exists and attribution is shown where the data is used.

    python3 scripts/verify_osm_licence.py

Exits non-zero if data/osm_source.json is missing or incomplete, or if the attribution
text is absent from the map page or the documentation. Standard library only.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ATTRIBUTION = "OpenStreetMap contributors"
SHOWN_IN = ["templates/routing/map.html", "README.md", "docs/DATA-INTEGRATION.md"]


def main() -> int:
    problems = []
    meta_path = ROOT / "data" / "osm_source.json"
    if not meta_path.is_file():
        problems.append("data/osm_source.json is missing: run scripts/osm_extract.py")
    else:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        for key in ("licence", "licence_url", "attribution", "source_sha256", "extracted_at"):
            if not meta.get(key):
                problems.append(f"osm_source.json lacks {key}")
        if "ODbL" not in meta.get("licence", "") and "Open Database" not in meta.get("licence", ""):
            problems.append("licence is not recorded as ODbL")
        print(f"Source {meta.get('source_file')} extracted {meta.get('extracted_at')} "
              f"(data timestamp: {meta.get('data_timestamp') or 'unknown'})")
        print(f"Licence {meta.get('licence')}; attribution {meta.get('attribution')}")
    for relative in SHOWN_IN:
        path = ROOT / relative
        if not path.is_file() or ATTRIBUTION not in path.read_text(encoding="utf-8"):
            problems.append(f"attribution text missing from {relative}")
    for line in problems:
        print("FAIL:", line)
    print("OK" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
