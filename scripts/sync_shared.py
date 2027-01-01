#!/usr/bin/env python3
"""Copy the shared parts of Auto Setup from template/shared/ into every plugin that has a recipe.py.

Plugins cannot import from each other, so each has its own copy.

    python scripts/sync_shared.py [--check]
"""

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHARED = ROOT / "template" / "shared"
BLOCK = re.compile(r"<!-- Auto Setup:.*?<!-- /Auto Setup -->\n", re.DOTALL)


def wanted(root: Path = ROOT) -> dict[Path, str]:
    """Each copy, and what it should contain."""
    python, command, html = ((SHARED / f"{name}.tmpl").read_text(encoding="utf-8")
                             for name in ("auto_setup.py", "auto_setup_command.py", "auto_setup.html"))
    files = {}
    for recipe in sorted(root.glob("*/recipe.py")):
        folder = recipe.parent
        files[folder / "auto_setup.py"] = python
        page = folder / "page.html"
        if page.is_file():
            text = BLOCK.sub("", page.read_text(encoding="utf-8"))
            files[page] = text.replace("</body>", html + "</body>")
        else:
            files[folder / "auto_setup_command.py"] = command
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Copy the shared parts of Auto Setup into the plugins.")
    parser.add_argument("--check", action="store_true", help="only say which copies differ")
    check = parser.parse_args(argv).check
    different = [(path, text) for path, text in wanted().items()
                 if not path.is_file() or path.read_text(encoding="utf-8") != text]
    for path, text in different:
        if not check:
            path.write_text(text, encoding="utf-8")
        print(f"{'differs' if check else 'updated'}: {path.relative_to(ROOT)}")
    return 1 if check and different else 0


if __name__ == "__main__":
    sys.exit(main())
