"""Real-browser isolation check. Not part of the pytest suite: it needs a running
Easy Share and browser downloads.

    uv run --with playwright python -m playwright install chromium firefox webkit
    EASYSHARE_PASSWORD='...' uv run --with playwright python tests/browser/isolation_check.py \
        --url http://localhost:8000 --email you@example.org

It signs in, uploads tests/fixtures/attack.html (a page that tries to break out of the
sandbox), opens it in the viewer in each browser engine and fails if any attempt was
allowed, if the trusted page was navigated away, or if a popup opened.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

FIXTURE = Path(__file__).parent.parent / "fixtures" / "attack.html"
EXPECTED = {"origin is opaque", "read parent document", "read top location", "read cookies", "localStorage",
            "sessionStorage", "indexedDB", "eval", "popup", "top navigation", "service worker", "external fetch",
            "same-lease fetch", "external script", "external image"}


def run(engine, args) -> list[str]:
    problems: list[str] = []
    browser = engine.launch()
    context = browser.new_context(ignore_https_errors=args.insecure)
    page = context.new_page()
    page.goto(args.url + "/login")
    page.fill("#email", args.email)
    page.fill("#password", args.password)
    page.click("form[novalidate] button.btn-primary")
    page.wait_for_url("**/admin/**")
    page.goto(args.url + "/admin/files/upload")
    page.set_input_files("#files", str(FIXTURE))
    page.click("form[enctype] button.btn-primary")
    page.wait_for_url("**/admin/files/*")
    detail = page.url
    page.click("a:has-text('Preview')")
    page.wait_for_selector("iframe.viewer-frame")
    frame = None
    for _ in range(100):
        frame = next((f for f in page.frames if "/c/" in f.url), None)
        if frame:
            break
        page.wait_for_timeout(100)
    if frame is None:
        return ["the content frame never loaded"]
    frame.wait_for_selector("#out li")
    page.wait_for_timeout(4000)
    lines = frame.locator("#out li").all_text_contents()
    seen = {line.split(":")[0] for line in lines}
    problems += [f"ALLOWED: {line}" for line in lines if "ALLOWED" in line]
    problems += [f"probe did not report: {name}" for name in sorted(EXPECTED - seen)]
    if frame.locator("#js").text_content() != "JavaScript runs (expected)":
        problems.append("the page's own script did not run")
    if "/preview" not in page.url:
        problems.append(f"the trusted page was navigated to {page.url}")
    if len(context.pages) != 1:
        problems.append("a popup opened")
    if "/c/" not in frame.url:
        problems.append(f"the frame was navigated to {frame.url}")
    # tidy up: move the probe file to the trash
    page.goto(detail)
    page.once("dialog", lambda dialog: dialog.accept())
    page.click("form[action$='/trash'] button")
    page.wait_for_url("**/admin/files/**")
    browser.close()
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--email", required=True)
    parser.add_argument("--password", default=os.environ.get("EASYSHARE_PASSWORD"),
                        help="better: set EASYSHARE_PASSWORD, so the password is not visible in the process list")
    parser.add_argument("--insecure", action="store_true", help="accept a self-signed certificate (local testing)")
    parser.add_argument("--engines", default="chromium,firefox,webkit")
    args = parser.parse_args()
    if not args.password:
        parser.error("set EASYSHARE_PASSWORD (or pass --password)")
    args.url = args.url.rstrip("/")
    failed = False
    with sync_playwright() as p:
        for name in args.engines.split(","):
            try:
                problems = run(getattr(p, name), args)
            except Exception as exc:  # report and continue with the next engine
                problems = [f"could not run: {type(exc).__name__}: {str(exc)[:200]}"]
            print(f"{name}: {'PASS (15 escape attempts blocked)' if not problems else 'FAIL'}")
            for problem in problems:
                print(f"  - {problem}")
            failed = failed or bool(problems)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
