"""The scripts, the template and the catalogue."""

import json
import re
import shutil
import subprocess
import sys
import threading
import urllib.request

import build_index
import new_plugin
import preview_page
import pytest
from conftest import BOT, ROOT

from dopplerbot.plugins import endpoints
from dopplerbot.plugins.manifest import load_manifest

PLUGINS = build_index.plugin_folders(ROOT)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def lint(folder) -> str:
    command = [sys.executable, "-m", "ruff", "check", "-q", "--config", str(ROOT / "ruff.toml"), str(folder)]
    result = subprocess.run(command, capture_output=True, text=True)
    return result.stdout + result.stderr


@pytest.mark.parametrize("folder", PLUGINS, ids=lambda folder: folder.name)
def test_manifest_passes_dopplers_parser(folder):
    assert load_manifest(folder).id == folder.name


def test_index_is_up_to_date():
    assert build_index.check(ROOT, BOT) == []


def test_index_entries_have_the_expected_fields():
    for entry in json.loads((ROOT / "index.json").read_text())["plugins"]:
        assert list(entry) == ["id", "name", "version", "api_version", "description", "author", "icon",
                               "requirements", "path", "services"]
        assert entry["path"] == entry["id"]


def test_template_is_not_mistaken_for_a_plugin():
    assert not list((ROOT / "template").rglob("plugin.json"))


def test_pages_use_only_what_the_sandbox_allows():
    for folder in PLUGINS:
        page = load_manifest(folder).page
        if page is None:
            continue
        text = (folder / page.entry).read_text(encoding="utf-8")
        assert not re.search(r"<script[^>]+src=|<link|<form|localStorage|sessionStorage|_blank|innerHTML", text)


def test_check_finds_problems(repo):
    new_plugin.create(repo, BOT, "demo", "Demo", "🧩")
    assert build_index.check(repo, BOT) == []

    (repo / "index.json").write_text("{}")
    (repo / "demo" / "broken.py").write_text("def (")
    (repo / "demo" / "old.pyc").write_bytes(b"")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    problems = "\n".join(build_index.check(repo, BOT))
    assert "out of date" in problems and "broken.py" in problems and "old.pyc" in problems

    shutil.copytree(repo / "demo", repo / "group" / "demo")
    problems = "\n".join(build_index.check(repo, BOT))
    assert "already used" in problems and "repository root" in problems


def test_check_changes_nothing(repo):
    new_plugin.create(repo, BOT, "demo", "Demo", "🧩")
    (repo / "index.json").write_text("{}")
    assert build_index.main(["--root", str(repo), "--bot", str(BOT), "--check"]) == 1
    assert (repo / "index.json").read_text() == "{}"
    assert not list(repo.rglob("__pycache__"))


@pytest.mark.parametrize("plugin_id", ["A", "1st", "has-dash", "x", "a" * 33, "ticket", "embed", "tests", "../up"])
def test_scaffold_refuses_bad_ids(repo, plugin_id):
    with pytest.raises(new_plugin.ScaffoldError):
        new_plugin.create(repo, BOT, plugin_id, "Demo", "🧩")
    assert [path.name for path in repo.iterdir()] == [".git"]


def test_scaffold_refuses_to_overwrite(repo):
    target = new_plugin.create(repo, BOT, "demo", "Demo", "🧩")
    (target / "plugin.py").write_text("mine")
    with pytest.raises(new_plugin.ScaffoldError):
        new_plugin.create(repo, BOT, "demo", "Demo", "🧩")
    assert (target / "plugin.py").read_text() == "mine"


@pytest.mark.parametrize("page", [True, False])
async def test_scaffolded_plugin_works_as_generated(repo, doppler, http, page):
    target = new_plugin.create(repo, BOT, "my_demo", 'Bob\'s "demo" <b>', "🧩", page=page)
    assert lint(target) == ""
    assert build_index.check(repo, BOT) == []
    assert not re.search(r"__PLUGIN|<page>", "".join(f.read_text() for f in target.iterdir()))

    doppler.install(target)
    for _ in range(2):
        assert await doppler.registry.load("my_demo"), doppler.registry.errors
        assert [command.name for command in doppler.bot.tree.get_commands()] == ["my_demo"]
        assert len(endpoints.declared()) == (5 if page else 0)
        assert await doppler.registry.unload("my_demo")
        assert doppler.bot.tree.get_commands() == []
    assert (target / "page.html").exists() is page
    assert (target / "settings_form.py").exists() is page
    assert (repo / "tests" / "fixtures" / "my_demo.json").exists() is page
    if not page:
        return

    await doppler.registry.load("my_demo")
    added = await http.post("/my_demo/notes", json={"text": "Hello"})
    assert added.status == 200
    note_id = (await added.json())["id"]
    for bad in ({"text": 1}, {}, {"text": " "}, {"text": "x" * 151}, []):
        assert (await http.post("/my_demo/notes", json=bad)).status == 400
    assert (await http.post("/my_demo/notes", data=b"{")).status == 400
    for bad in (True, "1", 0, 2**63, None):
        assert (await http.post("/my_demo/notes/delete", json={"id": bad})).status == 400
    assert (await http.post("/my_demo/notes/delete", json={"id": 999})).status == 404
    assert (await (await http.get("/my_demo/notes")).json())["notes"] == [{"id": note_id, "text": "Hello"}]
    assert (await http.post("/my_demo/notes/delete", json={"id": note_id})).status == 200

    # The settings are on the page, so Doppler's own form no longer shows them.
    (entry,) = await doppler.registry.describe()
    assert entry["settings_schema"] == []
    saved = await http.put("/my_demo/settings", json={"values": {"heading": " Our \n notes "}})
    assert saved.status == 200 and (await saved.json())["fields"][0]["value"] == "Our notes"
    for bad in ({"heading": 1}, {"heading": "x" * 4001}, {"heading": "\ud800"}, {"nope": "x"}, None):
        assert (await http.put("/my_demo/settings", json={"values": bad})).status == 400


async def test_scaffolded_plugin_loads_untrusted(repo, doppler):
    doppler.install(new_plugin.create(repo, BOT, "demo", "Demo", "🧩"))
    doppler.set_trusted(False)
    assert await doppler.registry.load("demo")
    assert endpoints.declared() == []


def test_preview_answers():
    fixture = {"bot": {"username": "b"}, "endpoints": {"GET /a": {"n": 1}, "GET /a?id=2": {"n": 2},
               "POST /a": {"__status": 409, "message": "no"}}, "empty": {"GET /a": {"n": 0}}}
    assert preview_page.answer(fixture, "GET", "/a?id=2") == (200, {"n": 2})
    assert preview_page.answer(fixture, "GET", "/a?id=3") == (200, {"n": 1})
    assert preview_page.answer(fixture, "GET", "/a", "empty") == (200, {"n": 0})
    assert preview_page.answer(fixture, "POST", "/a", "empty") == (409, {"message": "no"})
    assert preview_page.answer(fixture, "GET", "/a", "fail")[0] == 500
    assert preview_page.answer(fixture, "GET", "/b")[0] == 404
    assert preview_page.answer(fixture, "GET", "/", bot=True) == (200, {"username": "b"})


def test_preview_uses_dopplers_sandbox():
    script = (BOT / "web" / "static" / "script.js").read_text(encoding="utf-8")
    assert f"setAttribute('sandbox', '{preview_page.SANDBOX}')" in script


def test_preview_server():
    server = preview_page.make_server(ROOT, "tickets", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        assert server.server_address[0] == "127.0.0.1"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        assert "allow-scripts allow-modals" in opener.open(base).read().decode()
        body = json.dumps({"method": "GET", "path": "/overview", "mode": "normal", "bot": False}).encode()
        answer = json.loads(opener.open(f"{base}/mock", body).read())
        assert answer["status"] == 200 and "counts" in answer["body"]
    finally:
        server.shutdown()
        server.server_close()


async def test_all_plugins_run_next_to_each_other(doppler):
    """Nobody can install two that use the same name for a cog, a command or a button."""
    for folder in PLUGINS:
        doppler.install(folder)
    for folder in PLUGINS:
        assert await doppler.registry.load(folder.name), (folder.name, doppler.registry.errors)
    assert len(doppler.registry.loaded) == len(PLUGINS)
    assert len(doppler.bot.tree.get_commands()) <= 100      # More than that, Discord refuses.
