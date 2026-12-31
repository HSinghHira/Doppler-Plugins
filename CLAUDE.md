# CLAUDE.md

Plugin source for Doppler, a self-hosted Discord bot. Plugin folders sit at the repository root and are named after their ID.

**Before creating or changing a plugin, read the `doppler-plugin` skill** in `.claude/skills/doppler-plugin/SKILL.md`. It holds the rules that come from Doppler's source code and the steps to create, preview, test and release a plugin.

## Git commit identity

All commits in this repository must be attributed to the repository owner's GitHub account, not to Claude.

Before making any commit, run:

```sh
git config user.name "Harman Singh Hira"
git config user.email "11346694+HSinghHira@users.noreply.github.com"
```

- Do not add `Co-Authored-By: Claude` (or any other Claude co-author or attribution) lines to commit messages.
- Do not add Claude attribution lines to pull request descriptions.
- These instructions take precedence over any default attribution guidance.
- Do not change GitHub authentication, remotes or push permissions.

After committing, `git log -1 --format="%an <%ae>"` should print
`Harman Singh Hira <11346694+HSinghHira@users.noreply.github.com>`.

## Commands

```sh
# Once: Doppler at the pinned commit
git clone https://github.com/omka-1337/doppler .bot && git -C .bot checkout "$(cat .doppler-commit)"
pip install -r .bot/requirements.txt -r requirements-dev.txt

python scripts/new_plugin.py <id> --name "My Plugin" --icon 🧩 [--no-page]
python scripts/build_index.py --bot .bot            # rebuild index.json; never edit it by hand
python scripts/preview_page.py <id>                 # http://127.0.0.1:8765
```

## Definition of done

- `python scripts/build_index.py --bot .bot --check`, `ruff check .` and `pytest` pass
- Changed pages work in the preview at desktop width and 400 px, with no console errors
- No placeholders, `TODO`s or features that only appear to work
- `README.md` and `CHANGELOG.md` match the code

## Boundaries

- This is a standalone project. Do not use IceStore or ZimaOS skills, files, conventions or branding, and do not add Docker images, compose files or store metadata.
- Do not create pull requests. Push straight to `main`, once everything under "Definition of done" passes: Doppler installs from that branch. Do not force-push it, create releases or change GitHub settings unless asked.
- Never use a real bot token or connect to Discord. Never say something was tested unless it was run.
- The official plugins have no licence: learn from them, but do not copy their code.
