#!/usr/bin/env python3
"""Preview a plugin's dashboard page without running Doppler.

The page runs in an iframe with the same sandbox as the dashboard, and talks to
a mock window.doppler that answers from tests/fixtures/<id>.json.

    python scripts/preview_page.py tickets [--port 8765]

Fixture format:

    {
      "bot": {"username": "...", "global_name": "...", "avatar_url": null},
      "endpoints": {"GET /items": {...}, "GET /item?id=2": {...}},
      "empty": {"GET /items": {...}}
    }

A key with a query string wins over the same path without one. "empty" holds
the answers used in the Empty mode; anything missing there falls back to
"endpoints". An answer of the form {"__status": 400, "message": "..."} is an
error. Fixtures are fixed answers: saving something does not change them.
"""

import argparse
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MODES = ("normal", "slow", "fail", "empty")
SLOW_SECONDS = 3
SANDBOX = "allow-scripts allow-modals"

BRIDGE = """<script>
window.doppler = (() => {
  const waiting = new Map();
  let next = 1;
  addEventListener('message', ({ data }) => {
    if (!data || data.__doppler !== 'reply' || !waiting.has(data.id)) return;
    const { resolve, reject } = waiting.get(data.id);
    waiting.delete(data.id);
    data.error ? reject(new Error(data.error)) : resolve(data.result);
  });
  const send = (message) => new Promise((resolve, reject) => {
    const id = next++;
    waiting.set(id, { resolve, reject });
    parent.postMessage({ ...message, id }, '*');
  });
  return {
    call: (method, path, body) => send({ __doppler: 'call', method, path, body }),
    bot: () => send({ __doppler: 'bot' }),
  };
})();
</script>"""

HOST = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Page preview</title>
<link rel="icon" href="data:,">
<style>
body { margin: 0; padding: 12px; background: #1e1f22; color: #dbdee1; font: 13px system-ui, sans-serif; }
.bar { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin-bottom: 12px; }
select, button { background: #2b2d31; color: inherit; border: 1px solid #3f4147; border-radius: 4px;
  padding: 6px 8px; font: inherit; }
iframe { display: block; box-sizing: border-box; width: 100%; max-width: 100%; height: 78vh;
  background: #2b2d31; border: 1px solid #3f4147; border-radius: 8px; }
</style></head><body>
<div class="bar">
  <strong id="title"></strong>
  <label>Responses <select id="mode">
    <option value="normal">Normal</option><option value="slow">Slow</option>
    <option value="fail">Failed</option><option value="empty">Empty</option></select></label>
  <label>Width <select id="width"><option value="100%">Full</option>
    <option value="400px">400 px</option></select></label>
  <button type="button" id="reload">Reload page</button>
</div>
<div id="stage"></div>
<script>
const setup = __SETUP__;
const mode = document.getElementById('mode');
const width = document.getElementById('width');
let frame;
document.getElementById('title').textContent = setup.title;
mode.value = setup.mode;

function mount() {
  frame = document.createElement('iframe');
  frame.title = setup.title;
  frame.setAttribute('sandbox', setup.sandbox);
  frame.style.width = width.value;
  frame.srcdoc = setup.bridge + setup.html;
  document.getElementById('stage').replaceChildren(frame);
}

addEventListener('message', async ({ source, data }) => {
  if (!frame || source !== frame.contentWindow || !data) return;
  if (data.__doppler !== 'call' && data.__doppler !== 'bot') return;
  const reply = (result, error) =>
    source.postMessage({ __doppler: 'reply', id: data.id, result, error }, '*');
  const bot = data.__doppler === 'bot';
  // The dashboard refuses these before sending anything, so the preview does too.
  if (!bot && (typeof data.path !== 'string' || !data.path.startsWith('/') || data.path.includes('..'))) {
    reply(null, 'Invalid path');
    return;
  }
  try {
    const response = await fetch('/mock', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bot, mode: mode.value, path: data.path,
        method: String(data.method || 'GET').toUpperCase() }),
    });
    const answer = await response.json();
    if (answer.status >= 400) reply(null, answer.body.message || `HTTP ${answer.status}`);
    else reply(answer.body);
  } catch (error) {
    reply(null, String(error));
  }
});

mode.addEventListener('change', mount);
width.addEventListener('change', () => { frame.style.width = width.value; });
document.getElementById('reload').addEventListener('click', mount);
mount();
</script></body></html>"""


class PreviewError(Exception):
    """The page cannot be previewed."""


def load_plugin(root: Path, plugin_id: str) -> tuple[dict, Path]:
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,31}", plugin_id):
        raise PreviewError(f"{plugin_id!r} is not a valid plugin id.")
    manifest_path = root / plugin_id / "plugin.json"
    if not manifest_path.is_file():
        raise PreviewError(f"There is no plugin {plugin_id!r} in {root}.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    page = manifest.get("page")
    if not page:
        raise PreviewError(f"{plugin_id!r} has no dashboard page.")
    return manifest, manifest_path.parent / page["entry"]


def load_fixture(root: Path, plugin_id: str) -> dict:
    path = root / "tests" / "fixtures" / f"{plugin_id}.json"
    if not path.is_file():
        raise PreviewError(f"There are no mock responses at {path}.")
    return json.loads(path.read_text(encoding="utf-8"))


def answer(
    fixture: dict, method: str, path: str, mode: str = "normal", bot: bool = False
) -> tuple[int, dict]:
    """The status and body a mocked request gets."""
    if mode == "fail":
        return 500, {"message": "Simulated failure."}
    if bot:
        return 200, fixture.get("bot", {})
    keys = (f"{method} {path}", f"{method} {path.split('?', 1)[0]}")
    groups = ("empty", "endpoints") if mode == "empty" else ("endpoints",)
    for group in groups:
        for key in keys:
            if key in fixture.get(group, {}):
                body = dict(fixture[group][key])
                return body.pop("__status", 200), body
    return 404, {"message": f"No mock response for {keys[0]}."}


def host_page(root: Path, plugin_id: str, mode: str = "normal") -> str:
    # Read on every request, so editing the page only needs a browser refresh.
    manifest, page = load_plugin(root, plugin_id)
    setup = {
        "title": f"{manifest['page'].get('icon', '')} {manifest['page']['title']}".strip(),
        "sandbox": SANDBOX,
        "bridge": BRIDGE,
        "html": page.read_text(encoding="utf-8"),
        "mode": mode,
    }
    # "</script>" inside the page would otherwise end the host's own script.
    return HOST.replace("__SETUP__", json.dumps(setup).replace("<", "\\u003c"))


def make_server(
    root: Path, plugin_id: str, port: int, slow_seconds: float = SLOW_SECONDS
) -> ThreadingHTTPServer:
    load_plugin(root, plugin_id)
    load_fixture(root, plugin_id)

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, content_type: str, body: str):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path, _, query = self.path.partition("?")
            if path != "/":
                self._send(404, "text/plain", "Not found")
                return
            mode = query.removeprefix("mode=")
            try:
                page = host_page(root, plugin_id, mode if mode in MODES else "normal")
                self._send(200, "text/html", page)
            except (OSError, ValueError, KeyError, PreviewError) as error:
                self._send(500, "text/plain", f"Could not load the page: {error}")

        def do_POST(self):
            if self.path != "/mock":
                self._send(404, "text/plain", "Not found")
                return
            try:
                request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if request["mode"] == "slow":
                    time.sleep(slow_seconds)
                status, body = answer(
                    load_fixture(root, plugin_id), request["method"], request.get("path") or "/",
                    request["mode"], bool(request["bot"]),
                )
            except (OSError, ValueError, KeyError, TypeError, PreviewError) as error:
                status, body = 500, {"message": f"Mock server error: {error}"}
            self._send(200, "application/json", json.dumps({"status": status, "body": body}))

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Preview a plugin's dashboard page.")
    parser.add_argument("id", help="plugin id")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        server = make_server(args.root, args.id, args.port)
    except (OSError, ValueError, PreviewError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Previewing {args.id} at http://127.0.0.1:{server.server_port}/ (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
