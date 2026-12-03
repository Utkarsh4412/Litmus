"""Check docs/rebrand/04-path-mapping.csv against the git tree (S-12).

Per row: DONE = new_path is tracked; PENDING = old_path (or its P2 location
backend/src/litmus/...) is tracked, so a later phase moves it; GONE = a delete
row whose file is no longer tracked; MISSING = none of these, which is an error.
Also an error: two rows with the same new_path. Tracked files that are in no
row were added after the baseline and are only counted.
The CSV has no phase column, so "the P2 rows" are the rows already DONE.
"""

from __future__ import annotations

import csv
import subprocess
import sys
from collections import Counter
from pathlib import Path

OLD_PKG = "backend/app/"
NEW_PKG = "backend/src/litmus/"


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    with (root / "docs/rebrand/04-path-mapping.csv").open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    listing = subprocess.run(
        ["git", "ls-files"], cwd=root, check=True, capture_output=True, text=True
    )
    tracked = set(listing.stdout.splitlines())
    state: Counter[str] = Counter()
    targets: Counter[str] = Counter()
    mapped: set[str] = set()
    errors: list[str] = []
    for row in rows:
        old, new, action = row["old_path"], row["new_path"], row["action"]
        mapped.update((old, new))
        if new and action != "delete":
            targets[new] += 1
        in_p2 = NEW_PKG + old[len(OLD_PKG) :] if old.startswith(OLD_PKG) else old
        if new and new in tracked:
            state["DONE"] += 1
        elif old in tracked or in_p2 in tracked:
            state["PENDING"] += 1
        elif action == "delete":
            state["GONE"] += 1
        else:
            state["MISSING"] += 1
            errors.append(f"MISSING {old} -> {new} ({action})")
    errors += [f"DUPLICATE target {p}" for p, n in targets.items() if n > 1]
    added = len(tracked - mapped)
    print(f"rows={len(rows)} {dict(state)} added-since-baseline={added} errors={len(errors)}")
    for line in errors[:10]:
        print(line)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
