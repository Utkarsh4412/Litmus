#!/usr/bin/env python3
"""Mechanical regrouping for phase P3 (backend modules), driven by 04-path-mapping.csv.

Single source of truth: the ``backend/app/**`` rows of docs/rebrand/04-path-mapping.csv whose
``new_path`` is under ``backend/src/litmus/`` (P2 already moved ``backend/app`` to
``backend/src/litmus`` without regrouping, so a row's current location is
``backend/src/litmus/<old path minus backend/app/>``).

What it does:
  1. ``git mv`` of every move/rename row whose current location still exists;
  2. ``git rm`` of delete rows (only when the file is empty; anything else is reported);
  3. creates an empty-docstring ``__init__.py`` for every new package directory (setuptools
     ``find`` without namespace support needs it for the wheel);
  4. rewrites module paths in tracked text files (never docs/, data/, frontend/, prose):
     * ``from litmus.x import y`` (AST based; a submodule that moved to another package is
       split into its own statement and keeps its local name via ``as`` so that code and
       ``patch("...")`` strings that use the old attribute name stay valid),
     * ``import litmus.x.y``, string module paths (patch/monkeypatch/importlib/uvicorn/logger
       names), ``__all__`` and docstring references, written as ``litmus.a.b``;
     * path-style references ``litmus/a/b.py`` (pyproject, Dockerfile, CI, comments);
     * two path-bound literals of the price table (``"data/model_pricing.toml"``).
  5. reports anything that still names a module that no longer exists (UNRESOLVED) and exits 1.

Relative imports: none exist (checked by the codemod, which fails if it meets one).
Idempotent: every rule matches only an old form; a second run reports ``TOTAL CHANGES: 0``.
Usage: python tools/codemod_modules.py --dry-run | python tools/codemod_modules.py
"""

from __future__ import annotations

import argparse
import ast
import csv
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAPPING = ROOT / "docs/rebrand/04-path-mapping.csv"
OLD_PREFIX = "backend/app/"
P2_PREFIX = "backend/src/litmus/"
PKG = "litmus"
LINE_LIMIT = 88

EXCLUDED_PREFIXES = ("docs/", "data/", "frontend/", ".git/", "tools/codemod_")
TEXT_SUFFIXES = {".py", ".toml", ".yml", ".yaml", ".sh", ".ps1", ".cfg", ".ini", ".txt"}
EXTRA_LITERALS = {
    "backend/pyproject.toml": ('"data/model_pricing.toml"', '"observability/data/model_pricing.toml"'),
    "backend/tests/test_pricing.py": ('"data/model_pricing.toml"', '"observability/data/model_pricing.toml"'),
}
DOT_RE = re.compile(r"(?<![\w.])litmus(?:\.\w+)+")
SLASH_RE = re.compile(r"litmus/[\w./-]*\w")

Row = dict[str, str]
Note = tuple[int, str, str]


def dotted(rel: str) -> str:
    parts = rel[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join([PKG, *parts])


class Maps:
    def __init__(self, rows: list[Row]) -> None:
        self.mod: dict[str, str] = {}
        self.slash: dict[str, str] = {}
        self.kept_tops: set[str] = set()
        for r in rows:
            if r["action"] not in ("move", "rename"):
                continue
            old, new = r["old_path"][len(OLD_PREFIX):], r["new_path"][len(P2_PREFIX):]
            if old == new:
                self.kept_tops.add(old.split("/")[0])
                continue
            self.slash[f"{PKG}/{old}"] = f"{PKG}/{new}"
            if not old.endswith(".py"):
                continue
            self.mod[dotted(old)] = dotted(new)
            if old.endswith("/__init__.py"):
                self.slash[f"{PKG}/{old[:-12]}"] = f"{PKG}/{new[:-12]}"
            else:
                self.slash[f"{PKG}/{old[:-3]}"] = f"{PKG}/{new[:-3]}"
        self.keys = sorted(self.slash, key=len, reverse=True)
        new_tops = {v.split(".")[1] for v in self.mod.values() if "." in v}
        old_tops = {k.split(".")[1] for k in self.mod}
        self.ceased = old_tops - new_tops - self.kept_tops

    def dot(self, s: str) -> str:
        parts = s.split(".")
        for i in range(len(parts), 1, -1):
            cand = ".".join(parts[:i])
            if cand in self.mod:
                rest = parts[i:]
                return self.mod[cand] + ("." + ".".join(rest) if rest else "")
        return s

    def path(self, s: str) -> str:
        for k in self.keys:
            if s == k or s.startswith((k + "/", k + ".")):
                return self.slash[k] + s[len(k):]
        return s


def load_rows() -> list[Row]:
    with MAPPING.open(newline="", encoding="utf-8") as f:
        return [
            r for r in csv.DictReader(f)
            if r["old_path"].startswith(OLD_PREFIX)
            and (r["new_path"].startswith(P2_PREFIX) or r["action"] == "delete")
        ]


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def in_scope(path: str) -> bool:
    if path.startswith(EXCLUDED_PREFIXES):
        return False
    p = Path(path)
    return p.suffix in TEXT_SUFFIXES or p.name.startswith(("Dockerfile", "Makefile"))


def stmt_lines(indent: str, target: str, items: list[tuple[str, str | None]], tail: str) -> list[str]:
    names = [f"{n} as {a}" if a else n for n, a in items]
    one = f"{indent}from {target} import {', '.join(names)}" + (f"  {tail}" if tail else "")
    if len(one) <= LINE_LIMIT:
        return [one]
    head = f"{indent}from {target} import (" + (f"  {tail}" if tail else "")
    return [head, *[f"{indent}    {n}," for n in names], f"{indent})"]


def rewrite_imports(path: str, text: str, nl: str, maps: Maps, notes: list[Note], warns: list[str]) -> str:
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        warns.append(f"{path}: not parsed ({exc.msg}); only text rules applied")
        return text
    lines = text.split(nl)
    nodes = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    for n in nodes:
        if n.level and n.level > 0:
            raise SystemExit(f"{path}:{n.lineno}: relative import found; the codemod does not handle it")
    hits = [
        n for n in nodes
        if n.module and (n.module == PKG or n.module.startswith(PKG + "."))
    ]
    for node in sorted(hits, key=lambda n: n.lineno, reverse=True):
        mod = node.module or PKG
        groups: dict[str, list[tuple[str, str | None]]] = {}
        for a in node.names:
            full = f"{mod}.{a.name}"
            if a.name != "*" and full in maps.mod:
                parent, leaf = maps.mod[full].rsplit(".", 1)
                alias = a.asname or (a.name if leaf != a.name else None)
                groups.setdefault(parent, []).append((leaf, None if alias == leaf else alias))
            else:
                groups.setdefault(maps.dot(mod), []).append((a.name, a.asname))
        orig = [(a.name, a.asname) for a in node.names]
        if len(groups) == 1 and next(iter(groups)) == mod and next(iter(groups.values())) == orig:
            continue
        first, end = node.lineno - 1, node.end_lineno or node.lineno
        head = lines[first].encode()[: node.col_offset].decode()
        if head.strip():
            warns.append(f"{path}:{node.lineno}: import shares a line with other code; not rewritten")
            continue
        seg = lines[first:end]
        tail = seg[-1].encode()[node.end_col_offset or 0:].decode().strip()
        body = nl.join(seg)
        cut = body[: len(body) - len(tail)] if tail else body
        comments = [c.strip() for c in re.findall(r"#[^\n]*", cut)]
        old_one = " ".join(cut.split())
        new_lines = [f"{head}{c}" for c in comments]
        for target, items in groups.items():
            new_lines += stmt_lines(head, target, items, tail)
        notes.append((node.lineno, "from-import", f"{old_one} => {new_lines[len(comments)].strip()}"))
        lines[first:end] = new_lines
    return nl.join(lines)


def rewrite_line(line: str, lineno: int, maps: Maps, notes: list[Note]) -> str:
    def sub_dot(m: re.Match[str]) -> str:
        new = maps.dot(m.group(0))
        if new != m.group(0):
            kind = "import" if line.lstrip().startswith("import ") else "ref"
            notes.append((lineno, kind, f"{m.group(0)} => {new}"))
        return new

    def sub_path(m: re.Match[str]) -> str:
        new = maps.path(m.group(0))
        if new != m.group(0):
            notes.append((lineno, "path", f"{m.group(0)} => {new}"))
        return new

    return SLASH_RE.sub(sub_path, DOT_RE.sub(sub_dot, line))


def rewrite(path: str, text: str, maps: Maps) -> tuple[str, list[Note], list[str]]:
    notes: list[Note] = []
    warns: list[str] = []
    nl = "\r\n" if "\r\n" in text else "\n"
    if path.endswith(".py"):
        text = rewrite_imports(path, text, nl, maps, notes, warns)
    lines = text.split(nl)
    for i, line in enumerate(lines):
        lines[i] = rewrite_line(line, i + 1, maps, notes)
    text = nl.join(lines)
    if path in EXTRA_LITERALS:
        old, new = EXTRA_LITERALS[path]
        if old in text:
            notes.append((0, "literal", f"{old} => {new}"))
            text = text.replace(old, new)
    for tok in DOT_RE.findall(text):
        parts = tok.split(".")
        if parts[1] in maps.ceased and maps.dot(tok) == tok:
            warns.append(f"UNRESOLVED {path}: {tok}")
    return text, notes, warns


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="report only, change nothing")
    apply = not ap.parse_args().dry_run
    rows = load_rows()
    maps = Maps(rows)
    out: list[str] = [f"P3 codemod ({'APPLY' if apply else 'DRY RUN'}); csv rows used: {len(rows)}; "
                      f"module renames: {len(maps.mod)}; path keys: {len(maps.slash)}"]
    problems: list[str] = []
    moves: list[tuple[str, str]] = []
    deletes: list[str] = []
    for r in rows:
        cur = P2_PREFIX + r["old_path"][len(OLD_PREFIX):]
        exists = (ROOT / cur).exists()
        if r["action"] in ("move", "rename"):
            if cur != r["new_path"] and exists:
                moves.append((cur, r["new_path"]))
            elif not exists and not (ROOT / r["new_path"]).exists():
                problems.append(f"MISSING {cur} (and {r['new_path']})")
        elif r["action"] == "delete" and exists:
            if (ROOT / cur).read_text(encoding="utf-8").strip():
                problems.append(f"NOT EMPTY, not deleted: {cur}")
            else:
                deletes.append(cur)
    planned = {n for _, n in moves} | {
        r["new_path"] for r in rows if r["action"] in ("move", "rename")}
    pkg_dirs: set[str] = set()
    for p in planned:
        if p.endswith(".py"):
            d = str(Path(p).parent)
            while d != P2_PREFIX.rstrip("/") and d.startswith(P2_PREFIX):
                pkg_dirs.add(d)
                d = str(Path(d).parent)
    inits = sorted(d for d in pkg_dirs
                   if f"{d}/__init__.py" not in planned and not (ROOT / d / "__init__.py").exists())
    out += [f"moves pending: {len(moves)}", *[f"  git mv {a} {b}" for a, b in moves],
            f"deletes pending: {len(deletes)}", *[f"  git rm {d}" for d in deletes],
            f"new __init__.py: {len(inits)}", *[f"  {d}/__init__.py" for d in inits]]
    total = len(moves) + len(deletes) + len(inits)
    if apply:
        for cur, new in moves:
            (ROOT / new).parent.mkdir(parents=True, exist_ok=True)
            git("mv", cur, new)
        for d in deletes:
            git("rm", "-q", d)
        for d in inits:
            f = ROOT / d / "__init__.py"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(f'"""Litmus {Path(d).name} package."""\n', encoding="utf-8")
            git("add", str(f.relative_to(ROOT)))
        olds = {str(Path(c).parent) for c, _ in moves} | {str(Path(d).parent) for d in deletes}
        for d in sorted(olds, key=lambda s: s.count("/"), reverse=True):
            old_dir = ROOT / d
            if old_dir.is_dir() and not any(x.is_file() and "__pycache__" not in x.parts for x in old_dir.rglob("*")):
                shutil.rmtree(old_dir)
                out.append(f"pruned empty dir {d}")
    counts: dict[str, int] = {}
    files_changed = 0
    detail: list[str] = []
    for path in git("ls-files").splitlines():
        if not in_scope(path) or not (ROOT / path).is_file():
            continue
        try:
            text = (ROOT / path).read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue
        new, notes, warns = rewrite(path, text, maps)
        problems += warns
        if new == text:
            continue
        files_changed += 1
        for ln, kind, what in notes:
            counts[kind] = counts.get(kind, 0) + 1
            if kind != "from-import":
                detail.append(f"{path}:{ln} [{kind}] {what}")
        total += len(notes)
        if apply:
            (ROOT / path).write_bytes(new.encode("utf-8"))
    out += [f"files rewritten: {files_changed}; edits by kind: {dict(sorted(counts.items()))}",
            "non-import edits (line numbers are after the from-import rewrite):", *detail,
            f"problems: {len(problems)}", *problems, f"TOTAL CHANGES: {total}"]
    print("\n".join(out))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
