# Easy Share tracker

Status values: **done**, **doing**, **not done**. "Done" means the code exists and its tests pass.
Spec: [docs/design.md](docs/design.md). Totals: 101 done, 0 partly done, 2 not done.

## Foundation

| Feature | Status | Notes |
|---|---|---|
| Repo layout, pyproject, MIT license | done |  |
| Typed config with startup validation (fails closed) | done |  |
| One `.env` for everything; `.env.example` identical in layout | done | A test keeps them in step |
| SQLite (WAL, foreign keys) + Alembic migrations | done |  |
| App factory, security headers, CSRF, host check | done |  |
| Local Bootstrap, icons, Swagger UI, PDF.js (no CDN) | done |  |
| Admin shell: sidebar, light/dark/system theme | done | No icon beside the site name |
| CLI: `init`, `migrate`, `doctor`, `serve`, `worker`, `cleanup`, `backup`, `restore` | done |  |
| Tests and CI workflow | done | 279 tests pass locally; the same suite runs on GitHub for every push and passes there |

## Accounts

| Feature | Status | Notes |
|---|---|---|
| First administrator from `.env` (no built-in default password) | done | The example password is refused |
| Login, logout, server-side sessions, idle/absolute expiry | done |  |
| Login, two-factor and password re-check rate limiting | done |  |
| Roles: owner / admin / publisher / guest | done | A guest only opens what is shared with their address |
| Sign-in by emailed one-time link (guests and publishers) | done | 15 minutes, used by pressing a button; never for owner or admin |
| "Shared with me" page | done | Only links that name the address and work right now; opened through the link itself |
| User management: create, edit, suspend, reactivate, reset, sign out everywhere | done | Icon buttons in an Actions column; list is searched and paged on the server |
| Delete a user | done | Only an account that owns no files, folders or links; otherwise suspend it |
| One-time account setup / password reset links | done |  |
| Two-factor (TOTP) with recovery codes | done | Turning it off needs a current code as well as the password |
| Owner can require two-factor for everyone | done | Settings page |
| Ownership transfer | done | To an active admin; password and second factor re-checked |
| CLI account recovery | done |  |

## Files

| Feature | Status | Notes |
|---|---|---|
| Upload HTML, ZIP website, PDF, DOCX, images; paste HTML | done | Private by default |
| Choose a folder and tags while uploading or pasting | done | Also "Upload here" on a folder page; moving later is on the file page and in bulk actions |
| Upload page: two columns and a live queue | done | The queue sits directly under the drop area. Files are sent one at a time; each row shows Ready, Uploading (with progress), Processing, Uploaded or Failed with the reason. Works as a plain form without scripts |
| Hostile archive and disguised file rejection | done |  |
| Upload compatibility notes | done |  |
| Immutable private storage | done |  |
| Versions: draft, publish, rollback | done |  |
| Confirmation before anything becomes public | done | Publish, move, un-restrict, duplicate, extending a public link |
| Files page: search, access chips, tag filter, sort | done |  |
| Files page: list or grid view, paging | done | 24 per page, done on the server; the view choice is remembered. The page still reads all of your own files to work out who can see each one before it cuts the page: fine for thousands of files, would need rework for tens of thousands |
| Icon action columns (preview, download, share, trash…) | done | Files, links, users, recipients, trash. Each icon has a tooltip and a screen-reader label |
| Folders: nested up to 5 levels, rename, move, delete | done |  |
| Tags | done |  |
| Favourites | done |  |
| Bulk move / tag / trash | done | Each file is checked on its own; bulk never confirms public exposure |
| Trash, restore, delete for good, automatic removal after 30 days | done |  |
| File page: tabs for Overview, Share links, Versions, Settings | done | Overview holds the live preview (through the isolated origin), details and "Upload a new version". The last tab used is remembered per file |
| Action buttons on files inside folders | done | Same icon buttons as the All files page; folders inside a folder have upload, share and delete |

## Isolation and viewing

| Feature | Status | Notes |
|---|---|---|
| Separate content origin with sandbox + CSP | done | All 15 escape attempts of `tests/fixtures/attack.html` blocked in Chromium, Firefox and WebKit |
| Short-lived content leases, rechecked per request | done | 5 minutes, extended while the viewer is open |
| HTML and website viewer | done |  |
| Image viewer | done | The picture sits in a card with space around it, fitted to the window; "Full screen" fills the screen and the Exit button is a dark pill that stays readable on any picture |
| PDF viewer (PDF.js inside the sandbox) | done | PDFs that rely on fonts not embedded in the file may look different |
| DOCX preview through an isolated converter | done | Optional: `EASYSHARE_DOCX_PREVIEW=1` and `--profile docx`. Verified with a real Word file in Docker |
| Viewing modes: view only, view + download, download only | done |  |
| Focus mode and full screen | done | Full screen button present and wired; real full screen was not exercised in the automated browser |
| Watermark | done | On/off per link; shows the viewer's email, unverified name or anonymous ID |
| Preview as recipient (simulation) | done | No recipient session, code, PIN or "opened" event is created |

## Sharing

| Feature | Status | Notes |
|---|---|---|
| Multiple named links per file | done |  |
| Shared PIN and personal PINs | done |  |
| Email code and email + PIN | done | Tested with a fake mail sender; not yet tried against a real SMTP server |
| Public links with explicit confirmation | done |  |
| Recipient gate that reveals nothing before sign-in | done |  |
| Start time and expiry, per link and per recipient | done |  |
| Edit a link after creation | done | Name, viewing rule, schedule, watermark, notification. Who can open it is fixed |
| Duplicate a link | done | New address and PINs; same version, settings and list |
| Sharing presets | done | Choices only; never recipients or a public confirmation |
| Revoke link / recipient, change PIN / address, pause sharing | done |  |
| Never-public flag; install-wide public switch | done | `.env` switch and Settings switch; both must allow |
| Custom addresses | done |  |
| Folder links | done | PRD FR-09. Direct files only, not subfolders |
| QR code (SVG and PNG) | done |  |
| All-links page | done | Search, state filter, and a filter by where the link was made (All, App, API, MCP) with counts; 25 per page on the server |
| Email invitations with delivery status and resend | done | Sent on a background thread, not a durable queue: a restart mid-send loses that batch (shown as "Sending"; resend works) |
| First-opened notification | done | Once per person; once per link for anonymous and shared-PIN viewers |

## Activity

| Feature | Status | Notes |
|---|---|---|
| Audit events for sign-in, files, links, viewing | done |  |
| Activity page with filters, scoped per user | done |  |
| CSV export (formula-injection safe) | done |  |
| Removal after 90 days | done | Fixed at 90 days |
| Plain-language event names and reasons | done | The technical code stays available as a tooltip and in the CSV |
| Overview as an action centre | done | Shortcuts, "Needs your attention" (links ending soon, refused sign-ins, drafts waiting, two-factor off, logged errors), recent files, recent activity, file counts by type (all, web pages, images, PDF and Word), this week's numbers and most opened files. Publishers see only their own |
| Error log page with "Clear all" | done | Owner and admins. Records failed emails, failed Word conversions and unexpected server errors; keeps the newest 500 |

## API and agents

| Feature | Status | Notes |
|---|---|---|
| REST API `/api/v1` (33 operations) | done | Session cookies are never accepted |
| Scoped, expiring, revocable tokens | done |  |
| Idempotency keys | done | The key is claimed before the work starts; replays never repeat PINs |
| OpenAPI document, checked against the routes by a test | done |  |
| API page: Swagger reference + download JSON/YAML | done | PRD FR-10 |
| MCP server (stdio, 11 tools) | done | Tested against the app and with a real MCP handshake; not tried with a specific agent product |
| MCP server page in the sidebar | done | Ready-to-copy configuration for this install and the tool list |

## Settings and languages

| Feature | Status | Notes |
|---|---|---|
| Settings page: site name, accent colour, footer, logo | done | Owner only |
| Policy switches: public links, require two-factor | done |  |
| Email server settings in the browser, with test email | done | Owner only. The password is stored encrypted and never shown again. Values in `.env` take precedence and make the form read-only. Not yet tried against a real SMTP server |
| Notifications (toasts) in the top-right corner | done | Success messages fade after a few seconds; errors stay until closed |
| System check on the Settings page | done | Same checks as `easyshare doctor` |
| Language editor: edit texts, add a language, import / export | done | Email texts are edited here too |
| English and Finnish | done |  |

## Operations

| Feature | Status | Notes |
|---|---|---|
| Docker Compose: local | done | Verified end to end, including the Word converter |
| Docker Compose: server with HTTPS | done | Run locally behind Caddy with HTTPS on two `.localhost` names. Not yet run on a public server with public DNS and Let's Encrypt |
| Deployment guide (Docker) | done | [docs/deployment.md](docs/deployment.md) |
| Install guide and service files without Docker | done | [docs/manual-install.md](docs/manual-install.md). Its commands were run in production mode; the systemd units were not run on a real Linux server |
| Backup and restore commands | done | Verified inside Docker |
| Cleanup command (also runs on each Docker start) | done |  |
| Health endpoints | done |  |
| README, SECURITY, CONTRIBUTING, CHANGELOG | done | README has screenshots (made-up demo data) and a list of open areas for contributors |
| Code of conduct, issue and pull request templates, package links | done |  |
| Independent code security review | done | Three rounds, no critical or high findings. Round 1: 3 medium, 5 low. Round 2: 1 medium, 5 low. Round 3: 1 medium, 10 low. All fixed with tests except three low items that are documented instead (see below) |
| Real-browser isolation test in Chromium, Firefox, WebKit | done | `tests/browser/isolation_check.py` |
| Automated accessibility audit | done | axe on 28 admin pages: no violations in Easy Share's own pages. The bundled Swagger reference on the API page has contrast and label issues of its own |
| Mobile layout | done | No sideways overflow at 390 and 1440 px on 28 admin pages |
| Screen-reader test by a person | not done | Needs a human with a screen reader |
| Professional security audit | not done | Needs an independent security firm. Recommended before confidential use |

## Known and accepted limits

Low-severity review findings that are documented rather than fixed.

| Item | What it means |
|---|---|
| Email-code timing | A listed address causes slightly more server work than an unlisted one; whether that is measurable from outside is unconfirmed |
| Non-Docker install: one service user | The content service runs as the same user as the application there; the Docker setup separates them |
| Rate-limit counters under heavy parallel load | Check-then-count can be exceeded by a few attempts when many requests arrive at the same instant |

## Decisions made during the build

| Decision | Why |
|---|---|
| Folder links list direct files only, not subfolders | Keeps implicit exposure easy to reason about |
| One owner account; other admins use the Admin role | PRD calls the owner "unique"; simpler invariants |
| Content gateway is the same codebase run as a second app | A separate origin is what matters, not a separate codebase |
| Email compare is case-insensitive on the whole address | PRD asks for a documented policy |
| Content origin sends `Access-Control-Allow-Origin: *` | Lets module scripts and fonts load in the sandbox; there are no cookies there, so it grants nothing |
| First administrator comes from `.env` | Requested. There is still no built-in password, and the example value is refused |
| Trashing a file revokes its links | So restoring it never brings old links back |
| No request paths in container logs | Link addresses and one-time account links travel in the path |
| Login lockout is per address + email, with a high per-email cap | A stranger must not be able to lock an account out |
| Who can open a link cannot be edited | Changing it would silently change what an already-sent link means; create a new link instead |
| Email server settings can be entered in Settings | You asked for it. The password is encrypted with the `.env` key and never sent back to the browser; `.env` values still win |
| A user who owns files cannot be deleted, only suspended | Deleting would orphan files, links and the activity history |
| Word conversion is an optional Docker profile | LibreOffice adds about 650 MB and must be isolated; installs that do not need it stay small |
| A custom logo replaces the site name in the header | You asked for no icon beside the name; a logo you upload is your own choice |
| A trashed file also leaves its folder | So restoring it can never re-expose it through a folder link |
| Ownership can only go to an existing active admin | The new owner is someone already trusted with administration |
| Turning two-factor off needs a current code | A stolen password alone must not be enough |
| A duplicated link keeps the original's version | Duplicating must not expose a newer version than the original did |
