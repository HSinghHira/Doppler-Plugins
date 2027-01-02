#!/usr/bin/env python3
"""Retake the pictures in docs/screenshots, which the README shows.

Pages are photographed in the preview, with the sample answers from tests/fixtures.
Plugins without a page are drawn from screenshot_messages.html.

    pip install playwright && playwright install chromium
    python scripts/take_screenshots.py                  # all of them
    python scripts/take_screenshots.py tickets welcome
    python scripts/take_screenshots.py --chromium /path/to/chromium
"""

import argparse
import sys
import threading
from pathlib import Path

import preview_page
from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTPUT = REPO_ROOT / "docs" / "screenshots"
MESSAGES = Path(__file__).with_name("screenshot_messages.html")
WIDTH, HEIGHT = 960, 600

# What to press before a page is photographed.
PAGES = {
    "automod": (),
    "tickets": ("#tab-tickets", "text=Refund for a duplicate order"),
    "applications": (),
    "verifier": ("#tab-members", "text=Robin"),
    "welcome": (),
    "levels": ("#tab-designer",),
    "reactionroles": ("text=What is your gender?",),
    "socialalerts": (),
    "fancychannels": ("[aria-label*='📢']",),
    "serverstats": (),
    "statsbot": (),
    "freegames": (),
    "ruleswriter": ("text=Server Rules",),
    "invites": (),
    "tempvoice": (),
    "scheduled": ("text=Weekly game night",),
    "birthdays": (),
    "starboard": (),
    "embedbuilder": (".row:has-text('Server guide')",),
    "sticky": ("text=#introductions",),
    "autoreact": (),
    "githubissues": (),
    "suggestions": (),
    "customcommands": ("b:has-text('/hug')",),
    "giveaways": ("text=Discord Nitro for a year",),
    "events": ("text=Weekly game night",),
    "economy": ("#tab-items",),
    "reminders": (),
    "serverguard": (),
    "serverbackup": ("text=Before 10 channels",),
    "games": (),
    "qotd": (),
    "polls": ("text=What should we do on Saturday?",),
}
WITHOUT_PAGE = ("autorole", "serverlog")

# The fixtures hold hostile and very long names on purpose. They only confuse in a picture.
TIDY = ((" <img src=x onerror=alert(1)>", ""), ("AVeryLongMemberNameWithoutAnySpaces", "Charlie"),
        ("<img src=x onerror=alert(1)>_AVeryLongItemName_AAAA", "Summer Shell"),
        ("staff-a-very-long-channel-name-that-has-to-be-cut-off-<b>somewhere</b>", "staff-chat"))


def photograph_page(browser, plugin_id: str):
    server = preview_page.make_server(REPO_ROOT, plugin_id, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    page = browser.new_page(viewport={"width": WIDTH + 24, "height": HEIGHT + 100}, device_scale_factor=2)

    def tidy(route):
        response = route.fetch()
        text = response.text()
        for ugly, better in TIDY:
            text = text.replace(ugly, better)
        route.fulfill(response=response, body=text)

    try:
        page.route("**/mock", tidy)
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        page.add_style_tag(content=f"iframe {{ height: {HEIGHT}px !important; border: 0 !important; "
                                   "border-radius: 0 !important; }")
        frame = page.frame_locator("iframe")
        page.wait_for_load_state("networkidle")
        for selector in PAGES[plugin_id]:
            frame.locator(selector).first.click()
            page.wait_for_load_state("networkidle")
        page.mouse.move(0, 0)
        frame.locator("html").evaluate("root => root.scrollTo(0, 0)")
        page.wait_for_timeout(500)  # Pictures and transitions.
        page.locator("iframe").screenshot(path=OUTPUT / f"{plugin_id}.png")
    finally:
        page.close()
        server.shutdown()
        server.server_close()


def photograph_messages(browser, plugin_id: str):
    page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=2)
    page.goto(MESSAGES.as_uri())
    page.locator(f"#{plugin_id}").screenshot(path=OUTPUT / f"{plugin_id}.png")
    page.close()


def main() -> int:
    known = (*PAGES, *WITHOUT_PAGE)
    parser = argparse.ArgumentParser(description="Retake the README's screenshots.")
    parser.add_argument("ids", nargs="*", metavar="id", help=f"any of: {', '.join(known)}")
    parser.add_argument("--chromium", help="a Chromium to use instead of Playwright's own")
    args = parser.parse_args()
    if unknown := set(args.ids) - set(known):
        print(f"error: no screenshot is set up for {', '.join(sorted(unknown))}", file=sys.stderr)
        return 1
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        # In a process of its own, a sandboxed iframe is drawn at the wrong scale in screenshots.
        browser = playwright.chromium.launch(
            executable_path=args.chromium, args=["--disable-features=IsolateSandboxedIframes"]
        )
        for plugin_id in args.ids or known:
            (photograph_page if plugin_id in PAGES else photograph_messages)(browser, plugin_id)
            print(f"docs/screenshots/{plugin_id}.png")
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
