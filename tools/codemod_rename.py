#!/usr/bin/env python3
"""Mechanical rename for phase P2 (EvalRAG -> Litmus): package app -> litmus, identity strings.

What it does (see docs/rebrand/10-implementation-phases.md, P2, and decisions D-07/D-08/D-23):
  1. moves   backend/app/** -> backend/src/litmus/** (no regrouping), scripts/*.py -> tools/,
             eval/regression_thresholds.toml -> config/ (``git mv``, so history is kept);
  2. rewrites import paths, string patch targets, path references and package depth constants;
  3. rewrites the brand token in an explicit list of files only.

What it deliberately does NOT touch (each has an owner phase):
  * the 14 metric names, OTLP names, ``evalrag.log``, Prometheus and Grafana files (P4);
  * prose docs, README, EvalRAG.md, LEARN.md, data/docs/** (P8; the golden datasets read them);
  * frozen history (docs/ARCHITECTURE_AUDIT.md), docs/rebrand/**, LICENSE, package-lock.json
    (the lockfile is regenerated with ``npm install --package-lock-only``, not edited).

Idempotent: every rule matches only the old form, so a second run reports 0 changes.
Usage: python tools/codemod_rename.py --dry-run [--diff] | python tools/codemod_rename.py
"""

from __future__ import annotations

import argparse
import difflib
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
THIS = "tools/codemod_rename.py"

# --- scope ----------------------------------------------------------------------------------
# Never rewritten by any rule (reason in the module docstring).
EXCLUDED_PREFIXES = (
    "docs/", "data/docs/", "data/golden/README.md", "frontend/package-lock.json",
    "frontend/node_modules/", ".git/",
)
EXCLUDED_FILES = {
    "README.md", "EvalRAG.md", "LEARN.md", "SECURITY.md", "backend/SETUP.md", "LICENSE", THIS,
}
# Phase P4 owns the observability names in these files. They still get the import and path
# rules (they import the package); no brand rule is listed for them, so the names stay.
P4_FILES = {
    "backend/src/litmus/monitoring.py", "backend/src/litmus/logging_config.py",
    "backend/tests/test_monitoring.py", "backend/tests/test_request_metrics.py",
    "infra/monitoring/prometheus.yml",
}
P4_PREFIXES = ("infra/monitoring/",)
# Files where the generic brand rule (evalrag -> litmus, EvalRAG -> Litmus) is applied.
BRAND_FILES = {
    ".env.example", ".github/workflows/ci.yml", "backend/Dockerfile", "backend/pyproject.toml",
    "backend/src/litmus/config.py", "backend/src/litmus/main.py",
    "backend/src/litmus/schemas/__init__.py", "backend/src/litmus/tracing/spans.py",
    "backend/src/litmus/rag/timing.py", "backend/tests/conftest.py", "backend/tests/test_oidc.py",
    "data/demo_fr_business/README.md", "data/golden/golden_v3.jsonl", "frontend/index.html",
    "frontend/package.json", "frontend/src/api/client.ts", "frontend/src/api/eval.test.ts",
    "frontend/src/i18n/core.ts", "frontend/src/i18n/en.ts", "frontend/src/i18n/fr.ts",
    "infra/docker-compose.yml", "infra/check-health.sh", "infra/check-health.ps1",
    "infra/postgres-init/01-langfuse-db.sql", "tools/verify-local.sh", "tools/verify-local.ps1",
    "tools/ingest.py", "tools/setup_auth.py",
}
assert not (P4_FILES & BRAND_FILES), "a P4 file must never get the brand rule"
# verify-local.* describe the scripts/ -> tools/ switch in prose; keep that text.
NO_PATH_REWRITE = {"tools/verify-local.sh", "tools/verify-local.ps1"}

TEXT_SUFFIXES = {
    ".py", ".toml", ".yml", ".yaml", ".sh", ".ps1", ".md", ".ts", ".tsx", ".json", ".jsonl",
    ".html", ".sql", ".txt", ".cfg", ".ini", ".js", ".css", ".example", "",
}


# --- moves ----------------------------------------------------------------------------------
def map_path(p: str) -> str:
    if p.startswith("backend/app/"):
        return "backend/src/litmus/" + p[len("backend/app/"):]
    if p.startswith("scripts/") and p.endswith(".py") and p.count("/") == 1:
        return "tools/" + p[len("scripts/"):]
    if p == "eval/regression_thresholds.toml":
        return "config/regression_thresholds.toml"
    return p


# --- rules ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern[str]
    repl: str | Callable[[re.Match[str]], str]
    applies: Callable[[str], bool]


def _is_py(p: str) -> bool:
    return p.endswith(".py")


def _is_backend_or_tools(p: str) -> bool:
    return not p.startswith("frontend/")


def build_rules(names: list[str]) -> list[Rule]:
    alt = "|".join(sorted((re.escape(n) for n in names), key=len, reverse=True))
    rules: list[Rule] = []

    def add(name: str, pat: str, repl: str, applies: Callable[[str], bool],
            flags: int = 0) -> None:
        rules.append(Rule(name, re.compile(pat, flags), repl, applies))

    def only(*paths: str) -> Callable[[str], bool]:
        s = set(paths)
        return lambda p: p in s

    def path_ok(p: str) -> bool:
        return p not in NO_PATH_REWRITE

    # 1. file-specific rules run first, so the generic ones never see their text
    add("pyproject.dist-name", r'^name = "evalrag"$', 'name = "litmus-rag"',
        only("backend/pyproject.toml"), re.M)
    add("pyproject.where", r'^where = \["\."\]$', 'where = ["src"]',
        only("backend/pyproject.toml"), re.M)
    add("pyproject.include", r'^include = \["app\*"\]$', 'include = ["litmus*"]',
        only("backend/pyproject.toml"), re.M)
    add("pyproject.package-data", r'^"app" = \[', '"litmus" = [',
        only("backend/pyproject.toml"), re.M)
    add("pyproject.ruff-src", r'^(target-version = "py311")\n(?!src = )',
        r'\1\nsrc = ["src"]\n', only("backend/pyproject.toml"), re.M)
    add("pyproject.mypy-path", r'^(python_version = "3\.11")\n(?!mypy_path = )',
        r'\1\nmypy_path = "src"\n', only("backend/pyproject.toml"), re.M)
    add("test.package-data-key", r'\["package-data"\]\["app"\]', '["package-data"]["litmus"]',
        only("backend/tests/test_pricing.py"))
    add("exporter.dist-name", r'version\("evalrag"\)', 'version("litmus-rag")',
        only("backend/src/litmus/tracing/langfuse_exporter.py"))
    add("dockerfile.uninstall", r"pip uninstall -y evalrag\b", "pip uninstall -y litmus-rag",
        only("backend/Dockerfile"))
    add("dockerfile.placeholder", r"mkdir -p app && touch app/__init__\.py",
        "mkdir -p src/litmus && touch src/litmus/__init__.py", only("backend/Dockerfile"))
    add("dockerfile.copy", r"^COPY app \./app$", "COPY src ./src", only("backend/Dockerfile"),
        re.M)
    add("dockerfile.c1", r"# app/ is only an empty placeholder",
        "# src/litmus/ is only an empty placeholder", only("backend/Dockerfile"))
    add("dockerfile.c2", r"points at /app/app,", "points at /app/src,", only("backend/Dockerfile"))
    add("dockerfile.c3", r"placeholder app/ into", "placeholder litmus/ into",
        only("backend/Dockerfile"))
    add("dockerfile.app-dir", r'("litmus\.main:app"|"app\.main:app"), "--host"',
        r'"litmus.main:app", "--app-dir", "src", "--host"', only("backend/Dockerfile"))
    add("compose.backend-mount", r"\.\./backend/app:/app/app\b", "../backend/src:/app/src",
        only("infra/docker-compose.yml"))
    add("compose.cli-mount", r"\.\./scripts:/scripts\b", "../tools:/tools",
        only("infra/docker-compose.yml"))
    add("ci.ruff", r"ruff check app tests \.\./scripts", "ruff check src tests ../tools",
        only(".github/workflows/ci.yml"))
    add("ci.mypy", r"\bmypy app\b", "mypy src/litmus", only(".github/workflows/ci.yml"))
    add("ci.mypy-cli", r"MYPYPATH=\. mypy \.\./scripts", "MYPYPATH=src mypy ../tools",
        only(".github/workflows/ci.yml"))
    add("ci.cov", r"--cov=app\b", "--cov=litmus", only(".github/workflows/ci.yml"))
    # package depth: backend/src/litmus/x.py is one level deeper than backend/app/x.py
    add("depth.config", r"(_REPO_ROOT = Path\(__file__\)\.resolve\(\)\.parents\[)2(\])", r"\g<1>3\2",
        only("backend/src/litmus/config.py"))
    add("depth.thresholds",
        r'(Path\(__file__\)\.resolve\(\)\.parents\[)3(\] / )"eval"( / )"regression_thresholds\.toml"',
        r'\g<1>4\2"config"\3"regression_thresholds.toml"',
        only("backend/src/litmus/eval/regression.py"))
    # the CLIs put backend/ on sys.path; the package now lives one level down
    add("cli.syspath", r'(sys\.path\.insert\(0, str\([^\n]*?/ "backend")\)\)',
        r'\1 / "src"))', lambda p: p.startswith("tools/") and _is_py(p))
    add("py.scripts-dir", r'/ "scripts"', '/ "tools"', _is_py)
    add("brand.qdrant-default-py", r'default="evalrag",(\n\s+min_length=1)',
        r'default="litmus_chunks",\1', only("backend/src/litmus/config.py"))
    add("brand.qdrant-env", r"\b(QDRANT_COLLECTION=)evalrag\b(?![_\w])", r"\1litmus_chunks",
        lambda p: p in BRAND_FILES)
    add("brand.qdrant-default-doc", r"\[Default: evalrag\]", "[Default: litmus_chunks]",
        only(".env.example"))
    add("brand.qdrant-default-readme", r"default `evalrag` collection",
        "default `litmus_chunks` collection", only("data/demo_fr_business/README.md"))
    add("brand.frontend-name", r'"name": "evalrag-frontend"', '"name": "litmus-web"',
        only("frontend/package.json"))
    add("brand.demo-collection", r"\bevalrag_fr_business\b", "litmus_fr_business",
        lambda p: p in BRAND_FILES)

    # 2. generic import / path rules (backend, tools, CI, compose; never the frontend)
    def not_frontend(p: str) -> bool:
        return _is_backend_or_tools(p) and path_ok(p)

    add("import.from-app", r"^(\s*)from app(?=[.\s])", r"\1from litmus", not_frontend, re.M)
    add("import.import-app", r"^(\s*)import app(?=[.\s]|$)", r"\1import litmus", not_frontend,
        re.M)
    add("module.dotted", rf"(?<![\w./-])app\.(?=(?:{alt})\b)", "litmus.", not_frontend)
    add("path.backend-app", r"backend/app/", "backend/src/litmus/", not_frontend)
    add("path.app-slash", rf"(?<![\w./-])app/(?=(?:{alt})\b)", "litmus/", not_frontend)
    add("path.scripts", r"(?<![\w./-])scripts/", "tools/", path_ok)
    add("path.thresholds", r"(?<![\w/])eval/regression_thresholds\.toml",
        "config/regression_thresholds.toml", path_ok)

    # 3. generic brand rule, explicit files only; EvalRAG.md is a filename (P8), not the brand
    add("brand.title", r"EvalRAG(?!\.md)", "Litmus", lambda p: p in BRAND_FILES)
    add("brand.lower", r"evalrag(?![\w-]*\.(?:log|json))", "litmus", lambda p: p in BRAND_FILES)
    return rules


# --- driver ---------------------------------------------------------------------------------
def git_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True,
                         capture_output=True).stdout.decode()
    return [f for f in out.split("\0") if f]


def in_scope(new_path: str) -> bool:
    if new_path in EXCLUDED_FILES or new_path.startswith(EXCLUDED_PREFIXES):
        return False
    if new_path.startswith(P4_PREFIXES):
        return False
    return Path(new_path).suffix in TEXT_SUFFIXES


def package_names(files: list[str]) -> list[str]:
    """Top-level names inside the package (modules, sub-packages, data dirs), old or new place."""
    names: set[str] = set()
    for f in files:
        for prefix in ("backend/app/", "backend/src/litmus/"):
            if f.startswith(prefix):
                first = f[len(prefix):].split("/")[0]
                names.add(first[:-3] if first.endswith(".py") else first)
    names.discard("__init__")
    names.discard("__pycache__")
    return sorted(n for n in names if n and not n.startswith("."))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="report only, change nothing")
    ap.add_argument("--diff", action="store_true", help="include a unified diff of every file")
    args = ap.parse_args()

    files = git_files()
    names = package_names(files)
    rules = build_rules(names)
    moves = [(f, map_path(f)) for f in files if map_path(f) != f]
    changes: list[tuple[str, str, str, str, Counter[str]]] = []  # old, new, before, after, rules
    skipped_binary: list[str] = []
    for old in files:
        new = map_path(old)
        if not in_scope(new):
            continue
        try:
            before = (ROOT / old).read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            skipped_binary.append(old)
            continue
        after, used = before, Counter[str]()
        for r in rules:
            if not r.applies(new):
                continue
            after, n = r.pattern.subn(r.repl, after)
            if n:
                used[r.name] += n
        if after != before:
            changes.append((old, new, before, after, used))

    total = Counter[str]()
    for *_, used in changes:
        total.update(used)
    lines = [f"codemod_rename: {'DRY RUN' if args.dry_run else 'APPLY'}",
             f"package names ({len(names)}): {', '.join(names)}",
             f"moves: {len(moves)} files; content changes: {len(changes)} files; "
             f"binary skipped: {len(skipped_binary)}", "", "== rule totals =="]
    lines += [f"{n:6d}  {k}" for k, n in sorted(total.items())]
    lines += ["", f"== moves (first 12 of {len(moves)}) =="]
    lines += [f"{a} -> {b}" for a, b in moves[:12]]
    lines += ["", "== files changed =="]
    for old, new, _, _, used in changes:
        tag = f" (from {old})" if old != new else ""
        lines.append(f"{new}{tag}: {sum(used.values())} [{', '.join(sorted(used))}]")
    lines += ["", "== residual review (after planned changes) =="]
    resid_app, resid_brand = Counter[str](), Counter[str]()
    after_by_new = {new: after for _, new, _, after, _ in changes}
    for old in files:
        new = map_path(old)
        if new.startswith(("docs/", "data/docs/")) or new in EXCLUDED_FILES:
            continue
        if Path(new).suffix not in TEXT_SUFFIXES or new.startswith("frontend/package-lock"):
            continue
        text = after_by_new.get(new)
        if text is None:
            try:
                text = (ROOT / old).read_text(encoding="utf-8")
            except (UnicodeDecodeError, FileNotFoundError):
                continue
        if _is_py(new):
            n = len(re.findall(r"""(?<![\w.])app\.(?!state\b|dependency_overrides\b)\w+""", text))
            if n:
                resid_app[new] = n
        n = len(re.findall(r"(?i)eval[ ._·-]?rag", text))
        if n:
            resid_brand[new] = n
    lines.append(f"python files still containing 'app.<x>' tokens: {len(resid_app)}")
    lines += [f"  {k}: {v}" for k, v in sorted(resid_app.items())[:15]]
    lines.append(f"files still containing the brand token (expected: P4 and P8 owners): "
                 f"{len(resid_brand)}")
    lines += [f"  {k}: {v}" for k, v in sorted(resid_brand.items())]
    if args.diff:
        lines += ["", "== unified diff =="]
        for old, new, before, after, _ in changes:
            lines.extend(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                              f"a/{old}", f"b/{new}", lineterm="", n=0))
    print("\n".join(lines))

    if args.dry_run:
        return 0
    for old, new in moves:
        (ROOT / new).parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "mv", old, new], cwd=ROOT, check=True)
    for _, new, _, after, _ in changes:
        (ROOT / new).write_bytes(after.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
