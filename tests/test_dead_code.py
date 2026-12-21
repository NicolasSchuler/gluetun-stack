"""Stdlib static reachability, CI-sync, and doc-link regression checks.

Catches dead code and drift that single-file linters (ruff, shellcheck) miss:
- Unreferenced `_dispatch` verbs in `lib/stack_helpers.py` and `lib/monitor-files.py`
- Unused public symbols in `lib/gluetun_stack/*.py`
- Uncalled shell functions across root scripts, `lib/*.sh`, and `packaging/*.sh`
- Drift between `justfile` and `.github/workflows/ci.yml` Docker test targets
- Broken relative Markdown links and `#fragment` anchors in operator docs
"""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

from support import REPO

# Production scripts/modules that invoke stack_helpers.py subcommands or shell helpers.
_SHELL_SCRIPTS: tuple[Path, ...] = (
    *sorted(REPO.glob("*.sh")),
    REPO / "gluetun-stack",
    *sorted((REPO / "lib").glob("*.sh")),
    REPO / "qbittorrent/sync-trackers.sh",
    *sorted((REPO / "packaging").glob("*.sh")),
)

# Helper verbs intentionally kept only for direct CLI/unit-test coverage.
_TEST_ONLY_DISPATCH_VERBS: frozenset[str] = frozenset(
    {
        "compose-version",
        "listen-binding",
        "podman-machine-name",
        "runtime-endpoint",
        "runtime-load",
    }
)

# Public policy constants read only by unit tests (keep tiny and explicit).
_PUBLIC_EXPORT_ALLOWLIST: frozenset[str] = frozenset(
    {
        "OPTIONAL_SECRET_FILES",
    }
)

# Historical design/audit logs whose archive links are intentionally frozen.
_ARCHIVE_DOCS: frozenset[str] = frozenset(
    {
        "docs/codebase-audit.md",
        "docs/proposed-features.md",
    }
)


def _extract_dispatch_verbs(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    verbs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_dispatch":
            for child in ast.walk(node):
                if not isinstance(child, ast.Compare):
                    continue
                if not (
                    isinstance(child.left, ast.Name) and child.left.id == "command"
                ):
                    continue
                for op, comp in zip(child.ops, child.comparators, strict=False):
                    if isinstance(op, ast.Eq) and isinstance(comp, ast.Constant):
                        if isinstance(comp.value, str):
                            verbs.add(comp.value)
                    elif isinstance(op, ast.In) and isinstance(
                        comp, (ast.Tuple, ast.List, ast.Set)
                    ):
                        for elt in comp.elts:
                            if isinstance(elt, ast.Constant) and isinstance(
                                elt.value, str
                            ):
                                verbs.add(elt.value)
    return verbs


def _github_heading_slug(heading: str) -> str:
    """Compute GitHub's Markdown anchor slug for a heading line."""
    # Strip inline markdown formatting (links, code ticks, emphasis)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", heading)
    text = text.replace("`", "")
    text = text.strip().lower()
    slug_chars: list[str] = []
    for ch in text:
        if ch.isalnum() or ch in (" ", "-", "_"):
            slug_chars.append(ch)
    return re.sub(r" ", "-", "".join(slug_chars))


def _collect_markdown_anchors(text: str) -> set[str]:
    anchors: set[str] = set()
    slug_counts: dict[str, int] = {}
    in_fence = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for match in re.finditer(r'<a\s+[^>]*id=["\']([^"\']+)["\']', line):
            anchors.add(match.group(1))
        heading_match = re.match(r"^#{1,6}\s+(.+?)\s*#*$", line)
        if heading_match:
            base = _github_heading_slug(heading_match.group(1))
            count = slug_counts.get(base, 0)
            slug_counts[base] = count + 1
            anchors.add(base if count == 0 else f"{base}-{count}")
    return anchors


class DeadCodeAndHygieneTests(unittest.TestCase):
    def test_every_stack_helpers_dispatch_verb_has_a_caller(self) -> None:
        verbs = _extract_dispatch_verbs(REPO / "lib/stack_helpers.py")
        self.assertTrue(verbs, "expected to parse _dispatch verbs")
        corpus = "\n".join(
            p.read_text(encoding="utf-8")
            for p in (*_SHELL_SCRIPTS, *(REPO / "lib").rglob("*.py"))
            if p != REPO / "lib/stack_helpers.py"
        )
        orphans = sorted(
            verb
            for verb in verbs
            if verb not in _TEST_ONLY_DISPATCH_VERBS and verb not in corpus
        )
        self.assertEqual(
            orphans,
            [],
            f"Unreferenced stack_helpers.py _dispatch verbs: {orphans}",
        )

    def test_every_monitor_files_action_has_a_production_caller(self) -> None:
        src = (REPO / "lib/monitor-files.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        actions: set[str] = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Compare)
                and isinstance(node.left, ast.Name)
                and node.left.id == "action"
            ):
                for op, comp in zip(node.ops, node.comparators, strict=False):
                    if isinstance(op, ast.NotIn) and isinstance(comp, ast.Tuple):
                        for elt in comp.elts:
                            if isinstance(elt, ast.Constant) and isinstance(
                                elt.value, str
                            ):
                                actions.add(elt.value)
        self.assertTrue(actions)
        shell_corpus = "\n".join(
            p.read_text(encoding="utf-8") for p in _SHELL_SCRIPTS
        )
        orphans = sorted(act for act in actions if act not in shell_corpus)
        self.assertEqual(
            orphans, [], f"Unreferenced monitor-files.py actions: {orphans}"
        )

    def test_every_gluetun_stack_symbol_is_referenced_in_production(self) -> None:
        pkg_dir = REPO / "lib/gluetun_stack"
        all_py = [
            *(REPO / "lib").rglob("*.py"),
            *(REPO / "gluetun").rglob("*.py"),
            *(REPO / "packaging").rglob("*.py"),
            *(REPO / "e2e").rglob("*.py"),
        ]
        sources = {p: p.read_text(encoding="utf-8") for p in all_py}
        full_corpus = "\n".join(sources.values())
        unused: list[str] = []
        for mod_path in sorted(pkg_dir.glob("*.py")):
            if mod_path.name == "__init__.py":
                continue
            tree = ast.parse(sources[mod_path], filename=str(mod_path))
            for node in tree.body:
                names: list[str] = []
                if isinstance(
                    node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                ):
                    names.append(node.name)
                elif isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name) and target.id.isupper():
                            names.append(target.id)
                elif (
                    isinstance(node, ast.AnnAssign)
                    and isinstance(node.target, ast.Name)
                    and node.target.id.isupper()
                ):
                    names.append(node.target.id)
                for name in names:
                    if name in _PUBLIC_EXPORT_ALLOWLIST:
                        continue
                    # A symbol that appears only once across the entire production
                    # tree exists solely at its own definition line -> dead code.
                    refs = len(re.findall(rf"\b{re.escape(name)}\b", full_corpus))
                    if refs <= 1:
                        unused.append(f"{mod_path.name}:{name}")
        self.assertEqual(
            unused,
            [],
            f"Unreferenced lib/gluetun_stack symbols: {unused}",
        )

    def test_every_shell_function_has_a_call_site(self) -> None:
        func_def_re = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(\)\s*\{")
        contents = {p: p.read_text(encoding="utf-8") for p in _SHELL_SCRIPTS}
        # Strip comment lines and function definition headers when counting uses.
        stripped_bodies: list[str] = []
        definitions: list[tuple[Path, str]] = []
        for path, text in contents.items():
            for line in text.splitlines():
                if line.lstrip().startswith("#"):
                    continue
                match = func_def_re.match(line)
                if match:
                    definitions.append((path, match.group(1)))
                    continue
                stripped_bodies.append(line)
        call_corpus = "\n".join(stripped_bodies)
        orphans = [
            f"{path.relative_to(REPO)}:{name}"
            for path, name in definitions
            if not re.search(
                rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])",
                call_corpus,
            )
        ]
        self.assertEqual(
            orphans, [], f"Shell functions with zero call sites: {orphans}"
        )

    def test_justfile_and_ci_docker_test_lists_match(self) -> None:
        just_text = (REPO / "justfile").read_text(encoding="utf-8")
        ci_text = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        just_match = re.search(
            r"test-docker:\n((?:  .*\n)+)", just_text
        )
        ci_match = re.search(
            r"- name: Docker safety regressions.*?run:\s*>-\n((?:          .*\n)+)",
            ci_text,
            re.DOTALL,
        )
        self.assertIsNotNone(just_match)
        self.assertIsNotNone(ci_match)
        assert just_match is not None and ci_match is not None
        mod_re = re.compile(r"\btest_[a-z0-9_]+(?:\.[A-Za-z0-9_]+)?\b")
        just_mods = sorted(mod_re.findall(just_match.group(1)))
        ci_mods = sorted(mod_re.findall(ci_match.group(1)))
        self.assertEqual(
            just_mods,
            ci_mods,
            "justfile test-docker modules drifted from .github/workflows/ci.yml",
        )

    def test_operator_markdown_links_and_anchors_resolve(self) -> None:
        doc_paths = [
            REPO / "README.md",
            REPO / "CONTRIBUTING.md",
            REPO / "SECURITY.md",
            REPO / "AGENTS.md",
            *sorted((REPO / "docs").glob("*.md")),
        ]
        anchor_cache: dict[Path, set[str]] = {}
        link_re = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
        broken: list[str] = []
        for doc in doc_paths:
            rel = doc.relative_to(REPO).as_posix()
            if rel in _ARCHIVE_DOCS:
                continue
            text = doc.read_text(encoding="utf-8")
            in_fence = False
            for lineno, line in enumerate(text.splitlines(), start=1):
                if line.strip().startswith("```"):
                    in_fence = not in_fence
                    continue
                if in_fence:
                    continue
                for match in link_re.finditer(line):
                    raw_target = match.group(1).strip().split()[0]
                    if raw_target.startswith(
                        ("http://", "https://", "mailto:", "file://")
                    ):
                        continue
                    path_part, _, frag = raw_target.partition("#")
                    target = (doc.parent / path_part).resolve() if path_part else doc
                    if not target.exists():
                        broken.append(f"{rel}:{lineno} -> missing {raw_target}")
                        continue
                    if frag and target.suffix == ".md":
                        anchors = anchor_cache.setdefault(
                            target,
                            _collect_markdown_anchors(
                                target.read_text(encoding="utf-8")
                            ),
                        )
                        if frag not in anchors:
                            rel_target = target.relative_to(REPO)
                            broken.append(
                                f"{rel}:{lineno} -> missing #{frag} in {rel_target}"
                            )
        self.assertEqual(
            broken, [], "Broken operator doc links:\n" + "\n".join(broken)
        )


if __name__ == "__main__":
    unittest.main()
