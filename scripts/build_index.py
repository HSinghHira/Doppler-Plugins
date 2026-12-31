#!/usr/bin/env python3
"""Rebuild or check index.json, the catalogue Doppler reads.

Manifests are validated with the parser from a Doppler checkout, so a plugin
that passes here is one the bot accepts. That single file is loaded on its own;
the bot's dependencies are not needed.

    python scripts/build_index.py --bot .bot            # rebuild
    python scripts/build_index.py --bot .bot --check    # change nothing, fail on problems
"""

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CATALOGUE_NAME = "Hira's Doppler plugins"
CATALOGUE_DESCRIPTION = "Plugins for Doppler: tickets, verification and automatic roles."
MANIFEST = "plugin.json"

# Folders that never hold an installable plugin.
SKIPPED_FOLDERS = {"template", "tests", "scripts", "node_modules"}


class CatalogueError(Exception):
    """A problem that stops the catalogue from being built."""


def load_manifest_module(bot: Path):
    """Import the checkout's manifest.py by itself."""
    source = bot / "dopplerbot" / "plugins" / "manifest.py"
    if not source.is_file():
        raise CatalogueError(
            f"No Doppler checkout at {bot} (looked for {source}).\n"
            "Create one with:\n"
            "  git clone https://github.com/omka-1337/doppler .bot\n"
            '  git -C .bot checkout "$(cat .doppler-commit)"'
        )
    name = "_doppler_manifest"
    spec = importlib.util.spec_from_file_location(name, source)
    module = importlib.util.module_from_spec(spec)
    # Dataclasses look their own module up while the class is being built.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _is_skipped(relative: Path) -> bool:
    return any(part in SKIPPED_FOLDERS or part.startswith(".") for part in relative.parts)


def plugin_folders(root: Path) -> list[Path]:
    """Every folder at the repository root that has a manifest."""
    return sorted(
        entry for entry in root.iterdir()
        if entry.is_dir() and not _is_skipped(entry.relative_to(root)) and (entry / MANIFEST).is_file()
    )


def layout_problems(root: Path) -> list[str]:
    """Manifests in the wrong place, and ids used more than once."""
    problems = []
    seen: dict[str, str] = {}
    for manifest in sorted(root.rglob(MANIFEST)):
        relative = manifest.relative_to(root)
        if _is_skipped(relative.parent):
            continue
        if len(relative.parts) != 2:
            problems.append(f"{relative}: plugin folders must be at the repository root.")
        try:
            plugin_id = json.loads(manifest.read_text(encoding="utf-8")).get("id")
        except (OSError, ValueError, AttributeError):
            continue  # The manifest parser reports this one properly.
        if isinstance(plugin_id, str):
            if plugin_id in seen:
                problems.append(f"{relative}: id {plugin_id!r} is already used by {seen[plugin_id]}.")
            seen.setdefault(plugin_id, str(relative))
    return problems


def build_catalogue(root: Path, bot: Path) -> dict:
    module = load_manifest_module(bot)
    problems = layout_problems(root)
    entries = []
    for folder in plugin_folders(root):
        try:
            manifest = module.load_manifest(folder)
        except module.PluginManifestError as error:
            problems.append(f"{folder.name}: {error}")
            continue
        entries.append({
            "id": manifest.id,
            "name": manifest.name,
            "version": manifest.version,
            "api_version": manifest.api_version,
            "description": manifest.description,
            "author": manifest.author,
            "icon": manifest.icon,
            "requirements": list(manifest.requirements),
            "path": folder.name,
            "services": [service.name for service in manifest.services],
        })
    if problems:
        raise CatalogueError("\n".join(problems))
    entries.sort(key=lambda entry: entry["id"])
    return {"name": CATALOGUE_NAME, "description": CATALOGUE_DESCRIPTION, "plugins": entries}


def render(catalogue: dict) -> str:
    return json.dumps(catalogue, indent=2, ensure_ascii=False) + "\n"


def write_index(root: Path, bot: Path) -> dict:
    catalogue = build_catalogue(root, bot)
    (root / "index.json").write_text(render(catalogue), encoding="utf-8")
    return catalogue


def compile_problems(root: Path) -> list[str]:
    """Python files that do not compile. Nothing is written to disk."""
    problems = []
    for file in sorted(root.rglob("*.py")):
        relative = file.relative_to(root)
        if any(part.startswith(".") for part in relative.parts):
            continue
        try:
            compile(file.read_text(encoding="utf-8"), str(relative), "exec")
        except (SyntaxError, ValueError) as error:
            problems.append(f"{relative}: does not compile: {error}")
    return problems


def committed_bytecode(root: Path) -> list[str]:
    try:
        listing = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, text=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        return [f"Could not list committed files with git: {error}"]
    return [
        f"{name}: compiled files must not be committed."
        for name in listing.split("\0")
        if name.endswith((".pyc", ".pyo")) or "__pycache__" in name.split("/")
    ]


def check(root: Path, bot: Path) -> list[str]:
    problems = compile_problems(root) + committed_bytecode(root)
    try:
        expected = render(build_catalogue(root, bot))
    except CatalogueError as error:
        return problems + str(error).splitlines()
    index = root / "index.json"
    if not index.is_file():
        problems.append("index.json is missing. Run scripts/build_index.py.")
    elif index.read_text(encoding="utf-8") != expected:
        problems.append("index.json is out of date. Run scripts/build_index.py.")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rebuild or check index.json.")
    parser.add_argument("--bot", type=Path, default=REPO_ROOT / ".bot", help="path to a Doppler checkout")
    parser.add_argument("--check", action="store_true", help="change nothing and fail if anything is wrong")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.check:
        problems = check(args.root, args.bot)
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        if not problems:
            print("index.json is up to date and every plugin is valid.")
        return 1 if problems else 0

    try:
        catalogue = write_index(args.root, args.bot)
    except CatalogueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Wrote index.json with {len(catalogue['plugins'])} plugin(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
