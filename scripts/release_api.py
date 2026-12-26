"""Compare public Python declarations without importing or executing the old wheel."""

import ast
import re
import tempfile
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from zipfile import ZipFile

from scripts.release_core import previous

type Contract = dict[str, str]


def declarations(source: bytes, module: str) -> Contract:
    contract: Contract = {}

    def add(name: str, signature: str, owner: str) -> None:
        if name.startswith("_") and name not in {
            "__init__",
            "__call__",
            "__enter__",
            "__exit__",
            "__aenter__",
            "__aexit__",
        }:
            return
        key = f"{owner}.{name}"
        contract[key] = contract.get(key, "") + signature + "\n"

    def visit(body: list[ast.stmt], owner: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                if node.name.startswith("_"):
                    continue
                visit(node.body, f"{owner}.{node.name}")
                # Preserve positional field order and flag newly required model
                # fields, even where a library generates the constructor.
                fields: list[ast.stmt] = [
                    entry
                    for entry in node.body
                    if isinstance(entry, ast.AnnAssign)
                    and isinstance(entry.target, ast.Name)
                    and not entry.target.id.startswith("_")
                    and (entry.value is None or isinstance(entry.value, ast.Call))
                ]
                node.body = fields or [ast.Pass()]
                add(node.name, ast.unparse(node), owner)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                node.body = [ast.Pass()]
                add(node.name, ast.unparse(node), owner)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                add(node.target.id, ast.unparse(node), owner)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        add(target.id, ast.unparse(node), owner)
            elif isinstance(node, ast.TypeAlias):
                add(node.name.id, ast.unparse(node), owner)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.asname == alias.name:
                        add(
                            alias.name,
                            f"from {'.' * node.level}{node.module or ''} import {alias.name}",
                            owner,
                        )

    visit(ast.parse(source).body, module)
    return contract


def snapshot(path: Path) -> Contract:
    result = {}

    def collect(filename: str, contents: bytes) -> None:
        module = Path(filename).stem
        if module == "__init__" or not module.startswith("_"):
            owner = "turnspan" if module == "__init__" else f"turnspan.{module}"
            result.update(declarations(contents, owner))

    if path.is_dir():
        for file in sorted((path / "turnspan").glob("*.py")):
            collect(file.name, file.read_bytes())
    else:
        with ZipFile(path) as wheel:
            for name in wheel.namelist():
                if re.fullmatch(r"turnspan/[^/]+\.py", name):
                    collect(name, wheel.read(name))
    if "turnspan.Server" not in result:
        raise ValueError("Missing public turnspan.Server export.")
    return result


@dataclass(frozen=True)
class Changes:
    added: set[str]
    removed: set[str]
    changed: set[str]

    def check(self, *, bump: str, migration: str, notes: str) -> None:
        breaking = self.removed | self.changed
        if breaking and bump != "major":
            raise ValueError("Changed or removed declarations require a major release.")
        if self.added and bump == "patch":
            raise ValueError("Public additions require at least a minor release.")
        for names, document, title in (
            (breaking, migration, "migration guide"),
            (self.added, notes + "\n" + migration, "release notes"),
        ):
            missing = []
            for name in sorted(names):
                # A documented new or removed class covers its own members.
                parent = name.rsplit(".", 1)[0]
                if parent in names:
                    continue
                short = name.removeprefix("turnspan.").split(".", 1)[-1]
                if not re.search(rf"(?<!\w){re.escape(short)}(?!\w)", document):
                    missing.append(name)
            if missing:
                raise ValueError(f"Document {', '.join(missing)} in the {title}.")


def compare(old: Contract, new: Contract) -> Changes:
    changes = Changes(
        new.keys() - old.keys(),
        old.keys() - new.keys(),
        {key for key in old.keys() & new.keys() if old[key] != new[key]},
    )
    print(
        f"Public API ({len(old)} → {len(new)} declarations). "
        f"{len(changes.added)} added, {len(changes.removed)} removed, {len(changes.changed)} changed."
    )
    for category, items in (
        ("added", changes.added),
        ("removed", changes.removed),
        ("changed", changes.changed),
    ):
        for key in sorted(items):
            print(category, key)
            if key in changes.changed:
                print("-", old[key].strip(), "\n+", new[key].strip())
    return changes


if __name__ == "__main__":
    release = import_module("scripts.check-release")
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as scratch:
        baseline = release.migration_wheel(Path(scratch), previous(root))
        compare(snapshot(baseline), snapshot(root))
