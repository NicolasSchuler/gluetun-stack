"""Stdlib static reachability, CI-sync, and doc-link regression checks.

Catches dead code and drift that single-file linters (ruff, shellcheck) miss:
- Helper verbs in `gluetun_stack.helper_verbs.VERBS` and `lib/monitor-files.py`
  actions that nothing calls, and table entries naming a missing handler
- Drift between the `gluetun-stack` launcher and `gluetun_stack.cli.COMMANDS`
- Unused public symbols in `lib/gluetun_stack/` (including `cli/`)
- Uncalled shell functions across root scripts, `lib/*.sh`, and `packaging/*.sh`
- Drift between `justfile` and `.github/workflows/ci.yml` Docker test targets
- Broken relative Markdown links and `#fragment` anchors in operator docs
- Settings, VPN modes and reserved ports that the shell scripts, the Python
  package and the macOS app each spell out, and a size budget per module
"""

from __future__ import annotations

import ast
import re
import unittest
from collections import Counter
from pathlib import Path

from support import REPO

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
from gluetun_stack.cli import COMMANDS
from gluetun_stack.config_schema import SETTING_SPECS
from gluetun_stack.constants import RESERVED_INTERNAL_PORTS, VPN_MODE_SWITCH_MAP
from gluetun_stack.helper_verbs import VERBS

# Production scripts/modules that invoke stack_helpers.py subcommands or shell helpers.
_SHELL_SCRIPTS: tuple[Path, ...] = (
    *sorted(REPO.glob("*.sh")),
    REPO / "gluetun-stack",
    *sorted((REPO / "lib").glob("*.sh")),
    REPO / "qbittorrent/sync-trackers.sh",
    *sorted((REPO / "packaging").glob("*.sh")),
)

# Public policy constants read only by unit tests (keep tiny and explicit).
_PUBLIC_EXPORT_ALLOWLIST: frozenset[str] = frozenset(
    {
        "OPTIONAL_SECRET_FILES",
    }
)


def _python_string_literals(path: Path) -> str:
    """String constants a module could pass as a verb, without its docstrings.

    Handler docstrings name their own verb, so counting them would hide a verb
    that no script or module actually calls.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
    return "\n".join(
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    )


def _module_top_level_functions(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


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
    def test_every_helper_verb_has_a_caller(self) -> None:
        self.assertTrue(VERBS, "expected helper verbs")
        table = REPO / "lib/gluetun_stack/helper_verbs.py"
        corpus = "\n".join(
            [
                *(p.read_text(encoding="utf-8") for p in _SHELL_SCRIPTS),
                *(
                    _python_string_literals(p)
                    for p in (REPO / "lib").rglob("*.py")
                    if p != table
                ),
            ]
        )
        orphans = sorted(
            verb
            for verb in VERBS
            if not re.search(rf"(?<![\w-]){re.escape(verb)}(?![\w-])", corpus)
        )
        self.assertEqual(orphans, [], f"Unreferenced helper verbs: {orphans}")

    def test_every_verb_and_command_names_an_existing_handler(self) -> None:
        pkg_dir = REPO / "lib/gluetun_stack"
        missing = [
            f"{verb} -> {module}.{handler}"
            for verb, (module, handler) in VERBS.items()
            if handler not in _module_top_level_functions(pkg_dir / f"{module}.py")
        ]
        missing += [
            f"{command} -> cli.{module}.{function}"
            for command, (module, function, _) in COMMANDS.items()
            if function
            not in _module_top_level_functions(pkg_dir / "cli" / f"{module}.py")
        ]
        self.assertEqual(missing, [], f"Table entries without a handler: {missing}")

    def test_launcher_python_commands_match_the_cli_table(self) -> None:
        launcher = (REPO / "gluetun-stack").read_text(encoding="utf-8")
        routed = re.search(
            r"^  ((?:[a-z-]+\|)+[a-z-]+)\)\n    stack_require_python",
            launcher,
            re.MULTILINE,
        )
        self.assertIsNotNone(routed, "launcher Python command case not found")
        assert routed is not None
        # Completion needs no state directory, so it has a case of its own.
        self.assertIn("lib/cli_main.py\" completion -- ", launcher)
        self.assertEqual(
            sorted([*routed.group(1).split("|"), "completion"]), sorted(COMMANDS)
        )
        # The launcher passes the leading positionals; the table must expect the
        # same ones or every argument shifts by one.
        shapes = {
            "init|launchd": ("code_dir", "state_dir", "python"),
            "countries|wireguard-key|alerts|images|prune-images": ("state_dir",),
        }
        for pattern, positionals in shapes.items():
            self.assertIn(f"      {pattern})", launcher)
            for command in pattern.split("|"):
                self.assertEqual(COMMANDS[command][2], positionals, command)
        for command, (_, _, positionals) in COMMANDS.items():
            if command != "completion" and not any(
                command in pattern.split("|") for pattern in shapes
            ):
                self.assertEqual(positionals, ("code_dir", "state_dir"), command)

    def test_only_the_app_looks_for_updates(self) -> None:
        # The docs promise that the scripts never contact GitHub on their own.
        contacts = [
            path.relative_to(REPO).as_posix()
            for path in (
                *_SHELL_SCRIPTS,
                *(REPO / "lib").rglob("*.py"),
                *(REPO / "gluetun").rglob("*.py"),
                *(REPO / "macos-app/Sources").rglob("*.swift"),
            )
            if "api.github.com" in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(
            contacts, ["macos-app/Sources/GluetunStackCore/UpdateChecker.swift"]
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
        caller_corpus = "\n".join(
            [
                *(p.read_text(encoding="utf-8") for p in _SHELL_SCRIPTS),
                *(
                    _python_string_literals(p)
                    for p in (REPO / "lib/gluetun_stack").rglob("*.py")
                ),
            ]
        )
        orphans = sorted(act for act in actions if act not in caller_corpus)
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
        token_counts = Counter(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", full_corpus))
        unused: list[str] = []
        for mod_path in sorted(pkg_dir.rglob("*.py")):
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
                    refs = token_counts[name]
                    if refs <= 1:
                        unused.append(f"{mod_path.relative_to(pkg_dir)}:{name}")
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
        shell_library_exports = {
            "lib/monitor-lock.sh:monitor_stop",
            "lib/vpn-mode.sh:vpn_mode_from_flags",
            "lib/vpn-mode.sh:vpn_flags_from_mode",
        }
        orphans = [
            f"{path.relative_to(REPO)}:{name}"
            for path, name in definitions
            if f"{path.relative_to(REPO)}:{name}" not in shell_library_exports
            and not re.search(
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
            REPO / "dev/README.md",
            *sorted((REPO / "docs").glob("*.md")),
        ]
        anchor_cache: dict[Path, set[str]] = {}
        link_re = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
        broken: list[str] = []
        for doc in doc_paths:
            rel = doc.relative_to(REPO).as_posix()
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


# A module past this size gets split along its domains rather than grown.
_MODULE_LINE_BUDGET = 1600
# Mounted alone into the vpn-proxy container, so it cannot import shared code.
_MODULE_LINE_BUDGET_EXCEPTIONS: dict[str, int] = {"gluetun/proxy-guard.py": 1700}


def _vpn_mode_triples(rows: list[tuple[str, str, str, str]]) -> dict[str, tuple]:
    return {mode: (pf, pf_only, sc_only) for mode, pf, pf_only, sc_only in rows}


class DriftTests(unittest.TestCase):
    def test_shell_dotenv_defaults_match_the_setting_schema(self) -> None:
        specs = {spec.key: spec.default for spec in SETTING_SPECS}
        call = re.compile(r"stack_dotenv_default ([A-Za-z0-9_]+) ('[^']*'|[^\s)]+)")
        seen: list[str] = []
        for path in _SHELL_SCRIPTS:
            for key, raw_default in call.findall(path.read_text(encoding="utf-8")):
                where = f"{path.relative_to(REPO)}: {key}"
                seen.append(where)
                self.assertIn(key, specs, f"{where} is not in SETTING_SPECS")
                default = raw_default.strip("'")
                # An empty default means the caller handles an unset key itself.
                if default:
                    self.assertEqual(default, specs[key], where)
        self.assertGreaterEqual(len(seen), 10, seen)

    def test_vpn_mode_tables_match_the_python_switch_map(self) -> None:
        shell = (REPO / "lib/vpn-mode.sh").read_text(encoding="utf-8")
        names = re.search(r"^VPN_MODE_NAMES='([^']*)'$", shell, re.MULTILINE)
        assert names is not None
        self.assertEqual(
            sorted(names.group(1).split(", ")), sorted(VPN_MODE_SWITCH_MAP)
        )
        documented = re.findall(
            r"^# \| ([a-z-]+) +\| (on|off) +\| (on|off) +\| (on|off) +\|$",
            shell,
            re.MULTILINE,
        )
        from_flags = re.findall(
            r"^    (on|off):(on|off):(on|off)\) printf '([a-z-]+)\\n' ;;$",
            shell,
            re.MULTILINE,
        )
        to_flags = re.findall(
            r"^    ([a-z-]+)\)\n      vpn_port_forwarding=(on|off)\n"
            r"      port_forward_only=(on|off)\n      secure_core_only=(on|off)$",
            shell,
            re.MULTILINE,
        )
        self.assertEqual(_vpn_mode_triples(documented), VPN_MODE_SWITCH_MAP)
        self.assertEqual(
            {mode: (pf, pfo, sc) for pf, pfo, sc, mode in from_flags},
            VPN_MODE_SWITCH_MAP,
        )
        self.assertEqual(_vpn_mode_triples(to_flags), VPN_MODE_SWITCH_MAP)

        selector = ast.parse((REPO / "lib/select-countries.py").read_text("utf-8"))
        labels = next(
            node.value
            for node in selector.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "MODE_LABELS"
                for target in node.targets
            )
        )
        assert isinstance(labels, ast.Dict)
        self.assertEqual(
            sorted(ast.literal_eval(key) for key in labels.keys if key is not None),
            sorted(VPN_MODE_SWITCH_MAP),
        )
        swift = (
            REPO / "macos-app/Sources/GluetunStackCore/ConfigModels.swift"
        ).read_text(encoding="utf-8")
        options = re.search(r"enum VpnModeOption\b[^{]*\{(.*?)\n\}", swift, re.DOTALL)
        assert options is not None
        self.assertEqual(
            sorted(re.findall(r'^    case \w+ = "([a-z-]+)"$', options.group(1), re.M)),
            sorted(VPN_MODE_SWITCH_MAP),
        )

    def test_shell_reserved_ports_match_the_python_constant(self) -> None:
        reserved = sorted(RESERVED_INTERNAL_PORTS)
        listed = ", ".join(map(str, RESERVED_INTERNAL_PORTS))
        patterns = 0
        for path in _SHELL_SCRIPTS:
            text = path.read_text(encoding="utf-8")
            # Any shell script listing reserved ports must match the single
            # Python source of truth rather than drifting.
            case_patterns = re.findall(
                r"^\s*((?:[^\s|()]+\|)*8080(?:\|[^\s|()]+)*)\)", text, re.MULTILINE
            )
            for pattern in case_patterns:
                ports = sorted(
                    int(part)
                    for part in pattern.split("|")
                    if re.fullmatch(r"[1-9][0-9]{3,4}", part)
                )
                patterns += 1
                self.assertEqual(ports, reserved, f"{path.name}: {pattern}")
            for message in re.findall(r"reserved internal ports \(([^)]*)\)", text):
                self.assertEqual(message, listed, path.name)
        self.assertEqual(patterns, 0)
        py_refs = sum(
            "RESERVED_INTERNAL_PORTS" in p.read_text(encoding="utf-8")
            for p in (REPO / "lib/gluetun_stack").glob("*.py")
        )
        self.assertGreaterEqual(py_refs, 3)

    def test_app_config_keys_use_the_cli_flags_of_the_setting_schema(self) -> None:
        swift = (
            REPO / "macos-app/Sources/GluetunStackCore/ConfigModels.swift"
        ).read_text(encoding="utf-8")
        enum = re.search(r"enum StackConfigKey\b[^{]*\{(.*?)\n\}", swift, re.DOTALL)
        assert enum is not None
        body = enum.group(1)
        keys = dict(re.findall(r'^    case (\w+) = "([A-Z0-9_]+)"$', body, re.M))
        flags = dict(
            re.findall(r'^        case \.(\w+): return "(--[a-z0-9-]+)"$', body, re.M)
        )
        self.assertTrue(keys)
        self.assertEqual(sorted(flags), sorted(keys), "every key needs a cliFlag")
        specs = {spec.key: spec.cli_flag for spec in SETTING_SPECS}
        drift = [
            f"{key}: app {flags[case]}, CLI {specs.get(key)}"
            for case, key in sorted(keys.items())
            if specs.get(key) != flags[case]
        ]
        self.assertEqual(drift, [], "StackConfigKey drifted from SETTING_SPECS")

    def test_production_python_modules_stay_within_the_size_budget(self) -> None:
        sources = [
            *(REPO / "lib").rglob("*.py"),
            *(REPO / "gluetun").rglob("*.py"),
            *(REPO / "packaging").rglob("*.py"),
        ]
        over = []
        for path in sorted(sources):
            rel = path.relative_to(REPO).as_posix()
            budget = _MODULE_LINE_BUDGET_EXCEPTIONS.get(rel, _MODULE_LINE_BUDGET)
            lines = len(path.read_text(encoding="utf-8").splitlines())
            if lines > budget:
                over.append(f"{rel}: {lines} lines (budget {budget})")
        self.assertEqual(over, [], "Split these modules by domain")


if __name__ == "__main__":
    unittest.main()
