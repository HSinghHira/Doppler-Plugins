#!/usr/bin/env python3
"""Create a new plugin from template/.

    python scripts/new_plugin.py my_plugin --name "My Plugin" --icon 🧩 [--no-page]
"""

import argparse
import html
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_index  # noqa: E402

REPO_ROOT = build_index.REPO_ROOT
ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,31}$")

# The generated plugin has a slash command named after its id, and Doppler
# keeps one folder per id, so names already taken elsewhere cannot be used.
RESERVED = {
    # official plugin ids
    "ai", "embed", "moderation", "music", "serverprotect", "translator", "voice",
    # commands of the bot, the official plugins and this repository
    "kick", "ban", "unban", "mute", "unmute", "warn", "play", "ticket",
    # folders of this repository
    "scripts", "template", "tests", "node_modules",
}
PAGE_FILES = {"fixture.json.tmpl", "page.html.tmpl", "endpoints.py.tmpl", "settings_form.py.tmpl"}
PAGE_BLOCK = re.compile(r"^[ \t]*# <page>\n(.*?)^[ \t]*# </page>\n", re.DOTALL | re.MULTILINE)


class ScaffoldError(Exception):
    """The plugin cannot be created as asked."""


def class_name(plugin_id: str) -> str:
    return "".join(part.capitalize() for part in plugin_id.split("_"))


def _json_text(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)[1:-1]


def render(text: str, plugin_id: str, name: str, icon: str, page: bool) -> str:
    text = PAGE_BLOCK.sub(lambda match: match.group(1) if page else "", text)
    for token, value in {
        "__PLUGIN_ID__": plugin_id,
        "__PLUGIN_CLASS__": class_name(plugin_id),
        "__PLUGIN_NAME_JSON__": _json_text(name),
        "__PLUGIN_ICON_JSON__": _json_text(icon),
        "__PLUGIN_NAME_HTML__": html.escape(name),
    }.items():
        text = text.replace(token, value)
    return text


def create(root: Path, bot: Path, plugin_id: str, name: str, icon: str, page: bool = True) -> Path:
    if not ID_PATTERN.match(plugin_id):
        raise ScaffoldError(
            f"{plugin_id!r} is not a valid id: use 2-32 lowercase letters, digits and underscores, "
            "starting with a letter."
        )
    if plugin_id in RESERVED:
        raise ScaffoldError(f"{plugin_id!r} is taken by Doppler, an official plugin or this repository.")
    name, icon = name.strip(), icon.strip()
    if not name or not name.isprintable():
        raise ScaffoldError("The name must be one line of text.")
    if not icon or not icon.isprintable() and "\u200d" not in icon:
        raise ScaffoldError("The icon must be an emoji.")

    target = root / plugin_id
    fixture = root / "tests" / "fixtures" / f"{plugin_id}.json"
    if target.exists():
        raise ScaffoldError(f"{target} already exists. Nothing was changed.")
    if page and fixture.exists():
        raise ScaffoldError(f"{fixture} already exists. Nothing was changed.")

    # Fails before anything is written if the checkout or another plugin is broken.
    build_index.build_catalogue(root, bot)

    try:
        target.mkdir()
        for source in sorted((REPO_ROOT / "template").glob("*.tmpl")):
            if source.name == "fixture.json.tmpl":
                destination = fixture
            else:
                destination = target / source.name.removesuffix(".tmpl")
            if not page and source.name in PAGE_FILES:
                continue
            text = render(source.read_text(encoding="utf-8"), plugin_id, name, icon, page)
            if destination.name == build_index.MANIFEST and not page:
                manifest = json.loads(text)
                del manifest["page"]
                text = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(text, encoding="utf-8")
        build_index.write_index(root, bot)
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        if page:
            fixture.unlink(missing_ok=True)
        raise
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a new plugin from the template.")
    parser.add_argument("id", help="plugin id, also its folder and slash command name")
    parser.add_argument("--name", required=True, help="name shown in the dashboard")
    parser.add_argument("--icon", default="🧩", help="one emoji")
    parser.add_argument("--no-page", action="store_true", help="leave out the dashboard page")
    parser.add_argument("--bot", type=Path, default=REPO_ROOT / ".bot", help="path to a Doppler checkout")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        target = create(args.root, args.bot, args.id, args.name, args.icon, page=not args.no_page)
    except (ScaffoldError, build_index.CatalogueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Created {target} and rebuilt index.json.")
    if not args.no_page:
        print(f"Preview its page with: python scripts/preview_page.py {args.id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
