# Easy Share

[![CI](https://github.com/nasiriubat/easyshare/actions/workflows/ci.yml/badge.svg)](https://github.com/nasiriubat/easyshare/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)

Share HTML pages, small websites, PDFs and images through links you control.

![The overview page: what needs attention, recent files and this week's numbers](docs/screenshots/overview.png)

Easy Share is a small self-hosted server. You upload a file, it stays private, and you
hand out links that are protected by a PIN, limited to named email addresses, or public
if you say so explicitly. Recipients need no account and no password. You can see who
opened what, and take access away at any time.

A full list of what it does, in plain sentences, and what is planned next:
[docs/features-and-roadmap.md](docs/features-and-roadmap.md).

It exists because "nobody will guess this URL" is not access control. Dashboards,
reports and prototypes exported as HTML tend to end up on public static hosting; Easy Share
gives them the same convenience with a real gate in front.

| A file, with its live preview | What a recipient sees |
|---|---|
| ![File page with tabs and a live preview](docs/screenshots/file-page.png) | ![The viewer a recipient gets, with a watermark](docs/screenshots/recipient-viewer.png) |

## What it does

- **Upload** single HTML files, ZIP websites, PDFs, images, Word, Excel, PowerPoint, OpenDocument, video
  files, CSV, text and Markdown, or paste HTML. Everything starts private: nobody else can open a file until you create a link.
- **Share** with four kinds of link: anyone with a PIN, specific people (a code sent to
  their email), specific people plus a PIN, or anyone with the link. One file can have
  many links, each with its own expiry, start time and view/download rule.
- **Share a folder** with one link that lists every published file in it, with its
  subfolders if you choose, and a "Download all" button when downloading is allowed.
- **Shared with me**: a person a link names can sign in with a link sent to their email,
  with no password, and see everything shared with their address on one page. Such a
  guest account can do nothing else; an admin can later let it upload and share.
- **Revoke** a link, a single recipient, or change the PIN or the address. It takes
  effect on the next request, including for pages already open.
- **Invite and follow up**: email the link to the people on the list, and get a note the
  first time each of them opens it, or one summary a day or a week.
- **Receive files**: a folder link can let people send files to you; they arrive as
  files only you see until you publish them.
- **Viewer**: HTML, images, PDF, CSV, text and Word documents in the browser, with an optional
  watermark naming the viewer, focus mode and full screen.
- **No drafts**: an upload is ready to share at once, and a new version replaces the current one at once; older versions are kept, so you can put one back.
  Links can stay on one version or follow the latest.
- **Organise** with nested folders, tags, favourites, search, sorting, list or grid view
  and bulk actions. Move, copy and delete files; deleted files wait 30 days in the trash. Save link settings as presets, duplicate a link, and preview exactly
  what a recipient will see.
- **Overview** that starts with what needs your attention (links about to end, refused
  sign-ins, files sent in through links), then recent files, activity and the week's numbers.
- **Activity** log of opens, downloads and denied attempts, with CSV export, and an
  **error log** for things that went wrong in the background (a failed email, a document
  that could not be converted).
- **REST API** with scoped tokens and built-in interactive documentation, and an
  **MCP server** so AI agents can upload and share under the same rules.
- **Make it yours**: site name, logo, accent colour and footer; edit any text or add a
  language in the browser. English and Finnish are included.
- Light and dark theme. On a phone, lists become cards and the main pages sit in a bar at
  the bottom.

## Who can do what

| Role | Signs in with | Can do |
|---|---|---|
| Guest | A link sent to their email | Open what is shared with their address. Nothing else. |
| Publisher | Password, or an emailed link if they have no password | Upload, organise and share their own files |
| Admin | Password | The same for everyone's files, and manage publishers and guests |
| Owner | Password | Everything, including settings and admins |

A guest account appears by itself the first time a recipient signs in; an admin can also
add one. To let a guest upload and share, an admin changes their role to publisher.

## How uploaded HTML is kept contained

An uploaded page can contain any JavaScript, so Easy Share never serves it from the
application's own address. Uploaded content is served from a second address, inside a
sandboxed frame with a strict Content Security Policy, through short-lived links that are
re-checked on every request. A page can run its own scripts, but it cannot read the
Easy Share application, cookies, browser storage or the network.

The trade-off: pages that load libraries from a CDN, call an API, or use `localStorage`
will not work as they are. Bundle what the page needs into the upload. Easy Share tells you
at upload time when a page is likely to be affected.

Read [SECURITY.md](SECURITY.md) for what Easy Share does and does not protect against.

## Quick start with Docker

```sh
git clone https://github.com/nasiriubat/easyshare.git && cd easyshare
cp .env.example .env
# edit .env: set EASYSHARE_ADMIN_EMAIL and EASYSHARE_ADMIN_PASSWORD (12+ characters)
docker compose up -d --build
```

Open <http://localhost:8000> and sign in with the email and password from `.env`.

This runs on your own machine over plain http, for trying it out. To put it on a server
with HTTPS, follow [docs/install.md](docs/install.md); it is the same `.env` and one
different command.

## Running it on a server

One short page per job:

| Job | Page |
|---|---|
| Install with Docker (build it, or use the published image) | [docs/install.md](docs/install.md) |
| Install without Docker | [docs/manual-install.md](docs/manual-install.md) |
| Update | [docs/update.md](docs/update.md) |
| Back up and restore | [docs/backup-restore.md](docs/backup-restore.md) |
| How it runs, email, Word previews, housekeeping | [docs/deployment.md](docs/deployment.md) |

## Quick start without Docker

Requires Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run easyshare init                # writes .env with fresh secret keys
# edit .env: set EASYSHARE_ADMIN_EMAIL and EASYSHARE_ADMIN_PASSWORD
uv run easyshare migrate
uv run easyshare user ensure-owner   # creates the administrator from .env
uv run easyshare serve               # local use only
```

## Configuration

Everything is in one file, `.env`. [.env.example](.env.example) lists every setting with
an explanation. The ones you will touch:

| Setting | Meaning |
|---|---|
| `EASYSHARE_APP_URL` | Address people use to open Easy Share |
| `EASYSHARE_CONTENT_URL` | A second, different address used only for uploaded content |
| `EASYSHARE_ADMIN_EMAIL`, `EASYSHARE_ADMIN_PASSWORD` | First administrator, created on first start |
| `EASYSHARE_DEV` | `1` for local http testing, `0` on a server |
| `EASYSHARE_ALLOW_PUBLIC` | `0` forbids public links for the whole install |
| `MAIL_*` | Optional. Email can also be set up in the browser under Settings; values in `.env` take precedence |
| `EASYSHARE_DOCX_PREVIEW` | `1` shows Word documents in the browser (needs the converter, below) |

Without email configured, PIN and public links work; email-based links are switched off
rather than weakened. The owner can enter the mail server under **Settings → Email**; the
password is stored encrypted with the key from `.env` and is never shown again.

## Commands

```sh
easyshare doctor            # check configuration, storage and database
easyshare cleanup           # remove expired data and send the daily emails (also runs on every Docker start)
easyshare worker            # passes Word documents to the converter (Docker runs it for you)
easyshare backup            # write a backup archive
easyshare restore FILE      # restore one (stop Easy Share first)
easyshare upgrade           # update an install without Docker: back up, pull, install, upgrade the database, check
easyshare user recover      # one-time password reset link for a locked-out account
```

With Docker, prefix them with `docker compose run --rm web` (not `upgrade`: with Docker,
follow [docs/update.md](docs/update.md)).

## API

Sign in and open **API** in the sidebar: create a token there, browse the interactive
reference, and download the OpenAPI document as JSON or YAML.

```sh
curl -H "Authorization: Bearer es_..." -H "Content-Type: application/json" \
     -d '{"name": "Report", "html": "<h1>Hello</h1>"}' \
     https://app.example.org/api/v1/files
```

Nothing becomes public through the API by accident: public links need an explicit
`confirm_public` and a token with the `shares:public` scope.

## Word documents

Word files can always be shared for download. To show them in the browser, set
`EASYSHARE_DOCX_PREVIEW=1` in `.env` and start Docker with the extra profile:

```sh
docker compose --profile docx up -d --build
```

That adds a converter container (LibreOffice) with no network and no access to your
data; it only sees a small exchange folder. The first build downloads about 650 MB.

## AI agents (MCP)

Easy Share is not on PyPI yet, so install it from a clone of this repository, on the
machine where the agent runs:

```sh
uv sync --extra mcp        # or: pip install ".[mcp]"
EASYSHARE_URL=https://app.example.org EASYSHARE_API_TOKEN=es_... uv run easyshare-mcp
```

Point your MCP client at that command. The **MCP server** page in the sidebar shows a
ready-to-copy configuration for your install and the list of tools. The server is a thin layer over the REST API with
the token you give it, so an agent can do exactly what that token allows, and nothing
becomes public without an explicit flag and the `shares:public` scope. Set
`EASYSHARE_MCP_ROOT` to a folder if the agent should be able to upload local files from it.

## Status

Version 0.1, the first public release. It is used and tested, but young: read the limits
below before you rely on it.

What has been verified, and how:

- **Automated tests** (349) cover authorization, the recipient gate, guest accounts,
  uploads, isolation headers, the API (44 operations), the MCP server (30 tools) and every
  security fix. They run on each push, together with a code checker (ruff) and a check
  of the dependencies for known flaws (pip-audit), which also runs once a week.
- **End-to-end walkthrough** in a real browser, as an administrator, a publisher and a
  recipient, was done for the first release: every page and every kind of link, the REST
  API and the MCP server against a running install. Features added since (guest sign-in,
  Shared with me, copy, the phone layout) were checked in a browser one by one.
- **Isolation in real browsers**: a hostile test page (`tests/fixtures/attack.html`) is
  blocked on all 15 escape attempts in Chromium, Firefox and WebKit
  (`tests/browser/isolation_check.py`). CI runs the Chromium part on each push; Firefox
  and WebKit are run by hand.
- **Phone layout**: CI opens the sign-in page and the ten main pages at 390 pixels wide
  and fails if one scrolls sideways, answers with an error or logs a console error
  (`tests/browser/layout_check.py`).
- **Production stack**: `compose.prod.yaml` has been run with Caddy and HTTPS on two
  local host names, and the same containers run on one public server behind Caddy with
  Let's Encrypt certificates.
- **Accessibility**: an automated audit (axe) reports no violations on the application's
  own admin pages. The bundled API reference (Swagger UI) has contrast issues of its own,
  and nothing has been tested with a screen reader yet.
- **Code review**: three independent code reviews, findings fixed. This is **not** a
  professional security audit; get one before trusting it with highly sensitive material.
- **Email** has been tested against a fake mail sender, not a range of real mail servers.

Not there yet, and good places to help:

- Thumbnails for pictures and documents (lists show a type icon)
- An option to strip location data from photos on upload
- A package on PyPI (a Docker image is built for each release from now on; none is published yet)
- Storage on S3-compatible services (files live on the local disk)
- More languages (English and Finnish are included)

See [SECURITY.md](SECURITY.md) for the threat model, [docs/design.md](docs/design.md) for
the design document and [docs/features-and-roadmap.md](docs/features-and-roadmap.md) for
every feature, what has been checked, the known limits and the plan.

## Development

```sh
uv sync
uv run pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md). The stack is deliberately plain: Flask,
SQLAlchemy, SQLite, server-rendered pages and a little vanilla JavaScript. No Node build
step, no Redis, no external services. Site settings (name, logo, colours, policy
switches) and languages are edited in the browser; server settings live in `.env`.

## Contributing

Bug reports, ideas, translations and pull requests are welcome. Start with
[CONTRIBUTING.md](CONTRIBUTING.md) and the [code of conduct](CODE_OF_CONDUCT.md).

- Found a bug or have an idea? [Open an issue](https://github.com/nasiriubat/easyshare/issues/new/choose).
- Found a security problem? Do **not** open an issue; follow [SECURITY.md](SECURITY.md).
- Want to translate? Add a language in the browser under **Languages**, export it, and
  send the file as a pull request.

## License

[MIT](LICENSE). Easy Share bundles Bootstrap, Lucide icons, PDF.js and Swagger UI, each
under its own open-source licence.
