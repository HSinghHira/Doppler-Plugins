"""Doppler's real loader, context and databases, with only Discord replaced."""

import asyncio
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / ".bot"
if not (BOT / "dopplerbot").is_dir():
    pytest.exit('No Doppler checkout at .bot. See "Development" in README.md.', returncode=4)
sys.path[:0] = [str(BOT), str(ROOT), str(ROOT / "scripts"), str(ROOT / "tests")]

import fakes  # noqa: E402
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from dopplerbot import database  # noqa: E402
from dopplerbot.plugins import api, endpoints, loader, trust  # noqa: E402


@pytest.fixture
async def doppler(tmp_path, monkeypatch):
    """A PluginRegistry over temporary folders. Plugins are trusted until told otherwise."""
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "bot.db")
    monkeypatch.setattr(database, "_db", None)
    monkeypatch.setattr(database, "_db_lock", asyncio.Lock())
    monkeypatch.setattr(api, "SAVEDATA_DIR", tmp_path / "savedata")
    monkeypatch.setattr(loader, "PLUGIN_ROOTS", (plugins,))
    monkeypatch.setattr(trust, "INSTALLED_RECORD", tmp_path / "installed.json")
    monkeypatch.setattr(trust, "SOURCES_FILE", tmp_path / "sources.json")

    guild = fakes.Guild()
    bot = fakes.Bot(guild)
    registry = loader.PluginRegistry(bot)
    bot.plugins = registry

    def set_trusted(trusted: bool):
        trust.SOURCES_FILE.write_text(json.dumps({"sources": [{"name": "hira", "trusted": trusted}]}))

    def install(folder: Path):
        shutil.copytree(folder, plugins / folder.name, ignore=shutil.ignore_patterns("__pycache__"))
        trust.INSTALLED_RECORD.write_text(json.dumps({p.name: {"source": "hira"} for p in plugins.iterdir()}))
        registry.discover()

    set_trusted(True)
    yield SimpleNamespace(
        bot=bot, guild=guild, registry=registry, install=install, set_trusted=set_trusted, plugins=plugins,
        savedata=tmp_path / "savedata",
    )
    await registry.unload_all()
    assert endpoints.declared() == []
    await database.close_db()


@pytest.fixture
def without_coins(monkeypatch):
    """A Doppler like the versions that never had wallets. Ask for this before plugins are loaded."""
    if hasattr(api, "EconomyAccess"):
        load = api.PluginContext.__init__

        def plain(ctx, *args, **kwargs):
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(api, "EconomyAccess", lambda *_: None, raising=False)
                load(ctx, *args, **kwargs)
            del ctx.economy

        for name in ("EconomyAccess", "EconomyError", "InsufficientFunds"):
            monkeypatch.delattr(api, name)
        monkeypatch.setattr(api.PluginContext, "__init__", plain)


@pytest.fixture
async def http(doppler):
    """Requests that reach plugin endpoints the way the bot's internal API does."""
    async def dispatch(request):
        handler = endpoints.lookup(request.match_info["plugin"], request.method, "/" + request.match_info["tail"])
        if handler is None:
            return web.json_response({"message": "not declared"}, status=404)
        result = await handler(request)  # An escaped exception fails the test.
        return web.json_response(result) if isinstance(result, dict) else result

    app = web.Application()
    app.router.add_route("*", "/{plugin}/{tail:.*}", dispatch)
    async with TestClient(TestServer(app)) as client:
        yield client


@pytest.fixture
async def tickets(doppler, http):
    """The Tickets plugin, configured, with a published panel."""
    doppler.install(ROOT / "tickets")
    assert await doppler.registry.load("tickets"), doppler.registry.errors
    return await fakes.TicketsHarness(doppler, http).prepare()


@pytest.fixture
async def verifier(doppler, http):
    """The Verifier plugin, configured, with a published panel."""
    harness = fakes.VerifierHarness(doppler, http)
    doppler.install(ROOT / "verifier")
    assert await doppler.registry.load("verifier"), doppler.registry.errors
    return await harness.prepare()
