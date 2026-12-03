"""P3 gates: `paths` (CSV backend rows exist, old paths gone) and `cycles` (no new import cycles).

paths:  every non-delete backend row's new_path is tracked; no old_path remains on disk
        (unless another row reuses it as its new_path); backend/app is gone.
cycles: import graph of the working tree versus the same graph at a baseline tag. Baseline
        modules are renamed through the CSV; each current cycle (SCC) must lie inside one
        baseline cycle. The graph counts every import, also inside functions (conservative).
"""

from __future__ import annotations

import argparse
import ast
import csv
import io
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSV_PATH = ROOT / "docs/rebrand/04-path-mapping.csv"
OLD_PKG = "backend/app/"
NEW_PKG = "backend/src/litmus/"


def backend_rows() -> list[dict[str, str]]:
    with CSV_PATH.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return [r for r in rows if r["old_path"].startswith("backend/") or r["new_path"].startswith("backend/")]


def tracked_files() -> set[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, check=True, capture_output=True, text=True)
    return set(out.stdout.splitlines())


def check_paths() -> int:
    all_rows = backend_rows()
    tracked = tracked_files()
    # P3 scope: the code regrouping backend/app -> backend/src/litmus. Other backend rows
    # (docs moves such as backend/SETUP.md in P8) belong to later phases: listed, not failed.
    rows = [r for r in all_rows if r["old_path"].startswith(OLD_PKG) or r["new_path"].startswith(NEW_PKG)]
    later = [r for r in all_rows if r not in rows and r["old_path"] != r["new_path"]]
    new_paths = {r["new_path"] for r in rows if r["new_path"]}
    missing: list[str] = []
    stale: list[str] = []
    for r in rows:
        old, new = r["old_path"], r["new_path"]
        absent = new not in tracked and not any(t.startswith(new + "/") for t in tracked)
        if r["action"] != "delete" and new and absent:
            missing.append(new)
        if old and old != new and old not in new_paths and (ROOT / old).exists():
            stale.append(old)
    if (ROOT / "backend/app").exists():
        stale.append("backend/app")
    print(f"backend rows: {len(all_rows)}; P3 scope: {len(rows)}; later phases: {len(later)}")
    print(f"missing new_path: {len(missing)}; old path remains: {len(stale)}")
    for r in later:
        print(f"  LATER   {r['old_path']} -> {r['new_path']}")
    for p in missing[:20]:
        print(f"  MISSING {p}")
    for p in stale[:20]:
        print(f"  STALE   {p}")
    return 1 if missing or stale else 0


def module_name(path: str, prefix: str, top: str) -> str:
    parts = path[len(prefix) :].removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join([top, *parts])


def module_graph(src_root: Path, top: str) -> dict[str, set[str]]:
    mods: dict[str, Path] = {}
    for p in sorted((src_root / top).rglob("*.py")):
        parts = list(p.relative_to(src_root).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        mods[".".join(parts)] = p
    graph: dict[str, set[str]] = {m: set() for m in mods}
    for m, p in mods.items():
        pkg = m if p.name == "__init__.py" else m.rpartition(".")[0]
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            targets: list[str] = []
            if isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    anchor = pkg.split(".")
                    anchor = anchor[: len(anchor) - (node.level - 1)]
                    base = ".".join(anchor + ([node.module] if node.module else []))
                if base == top or base.startswith(top + "."):
                    targets = [base] + [f"{base}.{a.name}" for a in node.names]
            elif isinstance(node, ast.Import):
                targets = [a.name for a in node.names if a.name == top or a.name.startswith(top + ".")]
            for t in targets:
                if t in mods and t != m:
                    graph[m].add(t)
    return graph


def sccs(graph: dict[str, set[str]]) -> list[frozenset[str]]:
    sys.setrecursionlimit(10000)
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    found: list[frozenset[str]] = []

    def visit(v: str) -> None:
        index[v] = low[v] = len(index)
        stack.append(v)
        on_stack.add(v)
        for w in graph.get(v, ()):
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                found.append(frozenset(comp))

    for v in graph:
        if v not in index:
            visit(v)
    return found


def check_cycles(tag: str) -> int:
    rename: dict[str, str] = {}
    for r in backend_rows():
        old, new = r["old_path"], r["new_path"]
        if old.startswith(OLD_PKG) and new.startswith(NEW_PKG) and old.endswith(".py") and new.endswith(".py"):
            rename[module_name(old, OLD_PKG, "app")] = module_name(new, NEW_PKG, "litmus")
    data = subprocess.run(
        ["git", "archive", "--format=tar", tag, "backend/app"], cwd=ROOT, check=True, capture_output=True
    ).stdout
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            tf.extractall(tmp, filter="data")
        base = sccs(module_graph(Path(tmp) / "backend", "app"))
    translated = [frozenset(rename[m] for m in c if m in rename) for c in base]
    current = sccs(module_graph(ROOT / "backend/src", "litmus"))
    print(f"baseline {tag}: {len(base)} cycles, sizes {sorted(len(c) for c in base)}")
    print(f"current: {len(current)} cycles, sizes {sorted(len(c) for c in current)}")
    new_cycles = [c for c in current if not any(c <= t for t in translated)]
    for c in new_cycles:
        print("  NEW CYCLE:", sorted(c))
    print(f"new cycles: {len(new_cycles)}")
    return 1 if new_cycles else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("paths")
    cyc = sub.add_parser("cycles")
    cyc.add_argument("--baseline", nargs="?", const="baseline", default="baseline", metavar="TAG")
    args = ap.parse_args()
    return check_paths() if args.cmd == "paths" else check_cycles(args.baseline)


if __name__ == "__main__":
    sys.exit(main())
