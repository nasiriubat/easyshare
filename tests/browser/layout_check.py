"""Phone-width layout check. Not part of the pytest suite: it needs a running Easy Share
and a browser download.

    uv run python tests/browser/layout_check.py --seed          # once, on a test install
    uv run --with playwright python -m playwright install chromium
    EASYSHARE_PASSWORD='...' uv run --with playwright python tests/browser/layout_check.py \
        --url http://localhost:8000 --email you@example.org

It signs in and opens the sign-in page and the ten main pages at 390 x 844. It fails if a
page is wider than the screen (it scrolls sideways), answers with an error status, or
writes an error to the browser console.

`--seed` adds a few files, a folder and a PIN link with the application's own code, using
the configuration of the install (EASYSHARE_ENV_FILE). The owner account must exist. Use it
on a throwaway install only. Without seeded data the check still runs, but it has no file,
folder or link page to open and says so.

Set EASYSHARE_BROWSER_PATH to use a Chromium that is already on the machine.
"""
from __future__ import annotations

import argparse
import io
import os
import re
import sys

WIDTH, HEIGHT = 390, 844
ID = "[0-9a-f]{32}"
OVERFLOW = "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"


def seed() -> int:
    from sqlalchemy import select

    from easyshare import create_app
    from easyshare.config import load_config
    from easyshare.db import db
    from easyshare.models import User
    from easyshare.services import artifacts, folders, shares, uploads

    cfg = load_config()
    app = create_app(cfg)
    page = (b"<!doctype html><meta charset=utf-8><title>Report</title><h1>Quarterly report</h1><p>"
            + b"Revenue grew in the third quarter. " * 30 + b"</p>")
    with app.app_context():
        owner = db.scalar(select(User).where(User.role == "owner"))
        if owner is None:
            print("No owner account yet: run `easyshare user ensure-owner` first.")
            return 1
        folder = folders.create(owner, "Client pack")
        made = []
        for name, data, target in (
                ("Quarterly report.html", page, folder),
                ("Onboarding guide for the new customer portal 2027.html", page, None),
                ("Revenue 2026.csv", b"Month;Revenue\n2026-01;12830\n2026-02;13660\n", folder),
                ("Read me first.txt", b"Welcome.\n\nThese files are for the board meeting.\n", None)):
            artifact = artifacts.create(owner, name.rsplit(".", 1)[0], uploads.ingest(cfg, name, io.BytesIO(data)))
            if target is not None:
                folders.move(owner, cfg, artifact, target)
            artifacts.publish(owner, artifact, artifact.versions[0])
            made.append(artifact)
        shares.create(owner, cfg, shares.ShareInput(label="Guide for the customer", mode="pin", pin_strategy="shared"),
                      artifact=made[1])
        db.commit()
    print(f"Seeded {len(made)} files, one folder and one PIN link.")
    return 0


def first_link(page, pattern: str) -> str | None:
    """The first address on the current page that matches, found by its URL and nothing else."""
    hrefs = page.eval_on_selector_all("a[href]", "els => els.map(e => new URL(e.href).pathname)")
    return next((href for href in hrefs if re.fullmatch(pattern, href)), None)


def check(args) -> int:
    from playwright.sync_api import sync_playwright

    problems: list[str] = []
    console: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("EASYSHARE_BROWSER_PATH") or None)
        context = browser.new_context(viewport={"width": WIDTH, "height": HEIGHT}, ignore_https_errors=args.insecure)
        page = context.new_page()
        page.on("console", lambda message: console.append(message.text[:200]) if message.type == "error" else None)
        page.on("pageerror", lambda error: console.append(f"script error: {str(error)[:200]}"))

        def visit(name: str, path: str | None) -> None:
            if path is None:
                problems.append(f"{name}: no such page was found (run --seed first)")
                print(f"MISSING  {name}")
                return
            console.clear()
            response = page.goto(args.url + path)
            page.wait_for_load_state("networkidle")
            found = []
            if response is None or response.status >= 400:
                found.append(f"answered {response.status if response else 'nothing'}")
            overflow = page.evaluate(OVERFLOW)
            if overflow > 0:
                found.append(f"is {overflow}px wider than the screen")
            found += [f"console error: {text}" for text in console]
            if found and args.screenshots:
                os.makedirs(args.screenshots, exist_ok=True)
                page.screenshot(path=os.path.join(args.screenshots, f"{name}.png"), full_page=True)
            print(f"{'FAIL' if found else 'ok  '}     {name}  {path}")
            problems.extend(f"{name} ({path}) {text}" for text in found)

        visit("sign-in", "/login")
        page.fill("input[type=email]", args.email)
        page.fill("input[type=password]", args.password)
        page.keyboard.press("Enter")
        page.wait_for_url("**/admin/**")

        visit("overview", "/admin/")
        visit("files", "/admin/files/")
        file_page = first_link(page, f"/admin/files/{ID}")
        folder_page = first_link(page, f"/admin/folders/{ID}")
        visit("upload", "/admin/files/upload")
        visit("file", file_page)
        visit("new link", file_page and file_page + "/shares/new")
        visit("share links", "/admin/shares")
        visit("link", first_link(page, f"/admin/shares/{ID}"))
        visit("folder", folder_page)
        visit("settings", "/admin/settings")
        visit("profile", "/admin/profile")
        browser.close()

    print(f"{WIDTH} x {HEIGHT}: " + ("PASS" if not problems else f"FAIL ({len(problems)})"))
    for problem in problems:
        print(f"  - {problem}")
    return 1 if problems else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", action="store_true", help="add test files, a folder and a PIN link, then exit")
    parser.add_argument("--url")
    parser.add_argument("--email")
    parser.add_argument("--password", default=os.environ.get("EASYSHARE_PASSWORD"),
                        help="better: set EASYSHARE_PASSWORD, so the password is not visible in the process list")
    parser.add_argument("--insecure", action="store_true", help="accept a self-signed certificate (local testing)")
    parser.add_argument("--screenshots", help="folder for a full-page picture of each page that fails")
    args = parser.parse_args()
    if args.seed:
        return seed()
    if not (args.url and args.email and args.password):
        parser.error("--url, --email and EASYSHARE_PASSWORD (or --password) are needed")
    args.url = args.url.rstrip("/")
    return check(args)


if __name__ == "__main__":
    sys.exit(main())
