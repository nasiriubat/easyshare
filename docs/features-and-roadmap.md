# Easy Share: features and improvement plan

Status on 11 December 2026. The first part lists what Easy Share does today, one plain
sentence per point. The second part is the improvement plan: what comes next, in order.

## What we have

### Uploading and file types

- You can upload a single HTML file, or paste HTML straight into the browser.
- You can upload a ZIP of linked pages, and it is shared as one small website.
- You can upload PDFs, images and Word documents.
- You can upload Excel, PowerPoint, older Office, OpenDocument and video files; they are shared for download and are never opened by the server.
- You can upload CSV, plain text and Markdown files.
- A new file is published as soon as it is uploaded, and stays private until you create a link.
- Every upload is checked: the content must match its file type, and oversized or unsafe archives are refused.
- At upload, Easy Share warns you when a page uses things that will not work when shared, such as scripts from other websites.
- You can choose a folder and tags while you upload or paste, and a folder page has "Upload here".
- The upload page sends files one at a time and shows for each one its progress or the reason it failed; it also works as a plain form without scripts.
- A stored file is never changed afterwards; a replacement is always a new version.

### Sharing

- A link can be opened by anyone with a PIN, by named people who confirm their email, by named people plus a PIN, or by anyone with the link.
- Recipients need no account and no password.
- Each link has its own rule: preview only, preview and download, or download only.
- Each link can have an end date and a start date; the owner sets how long new links last unless the maker chooses.
- A link can stop letting people in after a set number of opens.
- A folder link can ask for files: people who get through it can send files in, and only you see them until you publish them.
- One file can have many links, each with different settings.
- A folder can be shared with one link that lists its published files.
- A folder link can include the files in all its subfolders, if you tick that when you create it.
- A link that only allows viewing cannot be made for a file that cannot be shown in the browser, so nobody gets an empty page.
- New links get a name automatically, which you can change.
- You can email the link to the named people with your own message.
- You can save link settings as presets and duplicate an existing link.
- A link has a QR code, and its address or PIN can be replaced.
- Public links can be switched off for the whole installation.
- A PIN link has either one PIN for everyone or a personal PIN for each named person.
- The page a recipient lands on shows nothing about the file until they have signed in.
- Each named person can get their own, earlier end date.
- After a link is made you can change its name, viewing rule, dates, watermark and notification, but not who can open it.
- A duplicated link gets a new address and new PINs, and keeps the version, the settings and the list of people.
- A preset holds choices only, never people and never the confirmation for a public link.
- A link can have an address you choose yourself.
- A file can be marked "never public", and public links need both the switch in `.env` and the switch in Settings.
- Anything that would make a file public asks you first: publishing, moving, duplicating a link or extending a public link.
- Each invitation shows whether it was delivered and can be sent again.
- The page of all links can be searched and filtered by state and by where the link was made: the app, the API or MCP.
- You can preview a link exactly as a recipient would see it; this creates no session, code, PIN or "opened" event.

### Shared with me (guest accounts)

- A person named on a link can sign in with only their email address: they get a sign-in link by email.
- After signing in they see "Shared with me": every file and folder shared with their address, on one page.
- Each item shows who shared it, when, until when, and whether it is new.
- A link that names them opens straight away, without another emailed code; a PIN is still asked where the link has one.
- A guest account is created by itself the first time a recipient signs in, and an admin can also add one.
- A guest can open what is shared with them and nothing else.
- An admin can let a guest upload and share by changing their role to publisher.
- For each person, an admin sees every link that names them, and can remove all of it with one button.
- A guest sees their own recent opens and downloads on their page.
- The owner can switch sign-in by emailed link off for the whole installation.

### Control after sharing

- You can revoke a link, and restore it later with the same address.
- You can remove a single person from a link.
- You can pause all sharing of one file with one action.
- Changes take effect on the next request, also for pages that are already open.
- A link whose file was deleted says so and cannot be restored by mistake.
- Moving a file to the trash revokes its links and takes it out of its folder, so restoring it never brings old access back.

### What the recipient sees

- HTML, websites, images and PDFs open in the browser.
- CSV files open as a table, and text and Markdown files as readable text (Markdown is not formatted).
- Word documents open in the browser when the optional converter is installed, and are download-only without it.
- An optional watermark shows who is viewing.
- The viewer has a focus mode and full screen.
- A folder link shows a list grouped by subfolder, and each file can be opened or downloaded from it.
- "Download all" on a folder link gives every file as one ZIP, when the link allows downloading.
- The watermark shows the viewer's email address, the name they gave, or an anonymous ID.
- A picture is fitted to the window, and full screen fills the screen.

### Organising

- Files live in nested folders and can have tags and favourites.
- A file can be moved to another folder, copied, renamed and deleted, one at a time or several at once.
- Deleted files go to a trash, can be restored, and are removed after 30 days.
- Files can be searched, sorted and shown as a list or a grid.
- No drafts: an upload is ready to share at once, and a new version replaces the current one at once. You can go back to an older version.
- A link can stay on one version or follow the latest.
- Every inner page has a breadcrumb back to the folder and the file list.
- Folders can be nested up to five levels deep.
- The file page has tabs for overview, share links, versions and settings, and remembers the tab you used last.
- Long lists are split into pages on the server, and the list or grid choice is remembered.
- An action on several files checks each file on its own and never confirms making something public.

### Monitoring

- The overview starts with what needs attention, such as links about to end and refused sign-ins.
- Each link row shows how often it was opened and when it was last opened.
- Each file page shows its recent activity.
- The activity log records opens, downloads and refused attempts, and can be exported as CSV.
- You get an email the first time each invited person opens a link, and when files are sent in.
- The link page shows how many of the named people have opened it.
- You get an email three days before one of your links ends.
- You can choose one summary email a day or a week in place of the separate emails.
- A webhook can tell another system when a link is opened, a file is downloaded or files are sent in.
- An error log shows background problems, such as an email that could not be sent.
- Events and refusal reasons are shown in plain words; the technical code stays in a tooltip and in the CSV.
- The CSV export is safe to open in a spreadsheet: a cell can never run as a formula.
- Activity is kept for 365 days and the error log for 90 days by default; the owner can change both in Settings, or clear activity by hand (the clear itself stays recorded).
- The "opened" email is sent once per person, and once per link for anonymous and shared-PIN viewers.
- The overview also shows recent files, file counts by type, this week's numbers and the most opened files; a publisher sees only their own.
- The error log is for the owner and admins, keeps the newest 500 entries and can be cleared.

### Accounts and sign-in

- There are four roles: owner, admin, publisher and guest.
- Owners and admins sign in with email and password, with optional two-factor sign-in.
- Publishers sign in with a password, or with an emailed link if they have no password.
- Guests always sign in with an emailed link.
- A new publisher or admin gets a one-time link to choose a password, and is signed in afterwards.
- "Forgot your password?" is shown when email is configured.
- Other sessions are signed out when a password is reset or a role changes.
- Your profile lists every browser where you are signed in, and you can sign out any of them or all the others.
- You get an email when your account is signed in to from a browser it has not used before.
- The first administrator is created from `.env`; there is no built-in password, and the example password is refused.
- There is one owner, who can hand ownership to an active admin after the password and second factor are checked again.
- Admins can add, edit, suspend and reactivate users, reset a password and sign a user out everywhere.
- A user can be deleted only when they own no files, folders or links; otherwise the account is suspended.
- Two-factor sign-in comes with recovery codes, and turning it off needs a current code as well as the password.
- The owner can require two-factor sign-in for everyone.
- Sessions are kept on the server and end after a time without use, and after a fixed longest time.
- A locked-out account is recovered with a command on the server, never over the web.

### Security

- Uploaded pages are served from a second address in a sandbox, so their scripts can never act as a signed-in user.
- Uploaded pages cannot reach the network, cookies or browser storage.
- Content links are short-lived and checked again on every request.
- PINs and passwords are stored only as hashes, and tokens and sign-in links only as digests.
- A sign-in link works once, for 15 minutes, and only after pressing a button, so mail scanners cannot use it up.
- Owner and admin accounts can never sign in by emailed link.
- One central check keeps every page for files, links, users and settings, and the whole API, closed to guests.
- Sign-in, PIN, email-code, sign-in-link and password-reset attempts are rate-limited.
- Pages that take an email address give the same answer whether or not the address is known.
- The mail server password and the webhook's signing secret are stored encrypted.
- Webhook messages are signed, go only to https addresses on the public internet, and never contain a PIN or file content.
- Files sent in through a link pass the same checks as any upload, and each link and visitor has a cap.
- The Docker setup runs as a non-root user with a read-only filesystem and no extra privileges.
- Security headers, secure cookies and HTTPS-only are on in production.
- A self-check command verifies configuration, storage and the database.
- A content link lasts five minutes and is renewed while the viewer is open.
- Sign-in lockout counts per network address and email together, so a stranger cannot lock an account out.
- The API never accepts the browser's session cookie, only a token.
- Neither the proxy nor the application writes request paths to its logs, because link addresses travel in the path.
- Easy Share refuses to start when its configuration is wrong or the two addresses are the same.

### API and MCP

- A REST API covers files (including copy, move and trash), versions, folders, share links (including restore), recipients, invitations, QR codes, activity, "shared with me" and users.
- Through the API, an owner or admin token can add guests and publishers, change their role, suspend them and remove a person's access; it can never create an admin or hand out a password link.
- API tokens are personal, expire, can be revoked, and carry only the permissions you pick.
- A public link through the API needs an explicit confirmation and its own permission.
- The API has built-in interactive documentation and an OpenAPI file.
- An MCP server gives AI agents 30 tools for the same things, under the same rules.
- Guest accounts have no API access.
- A repeated API request with the same idempotency key does not do the work twice and never shows a PIN again.
- A test fails when the OpenAPI file and the real API routes differ.
- The sidebar has an MCP server page with a ready-to-copy configuration for your install and the list of tools.

### Look, phones and languages

- Site name, logo, accent colour and footer can be changed in Settings.
- English and Finnish are included, and any text can be edited or a language added in the browser.
- One button switches between light and dark.
- On a phone, lists show each row as a card with its actions, and the main pages sit in a bar at the bottom.
- A logo you upload replaces the site name in the header; there is no icon beside the name.
- Messages appear as notifications in the top-right corner: a success fades after a few seconds, an error stays until closed.
- Email texts are edited in the same language editor, and a language can be exported and imported as a file.

### Running it

- It is one small server with SQLite, with no separate database to run.
- It installs with Docker or directly with Python.
- Backup and restore are single commands, and expired data is cleaned up automatically.
- A push to the main branch can deploy to the server, with a backup first and a rollback on failure.
- It is open source under the MIT licence, with an automated test suite.
- Every server setting is in one file, `.env`.
- The mail server can be entered in Settings and tried with a test email; values in `.env` win and make the form read-only.
- The Settings page shows the same system check as the `easyshare doctor` command.
- Both the application and the content address have a health address, `/healthz`.
- Word previews are an optional extra container (LibreOffice, about 650 MB) with no network and no access to your data.
- An install without Docker is updated with one command, `easyshare upgrade`.

### What has been checked, and what has not

- The automated tests run on every push.
- A hostile test page is blocked on all 15 escape attempts in Chromium, Firefox and WebKit (`tests/browser/isolation_check.py`).
- Three rounds of independent code review found nothing critical or high: 3 medium and 5 low, then 1 medium and 5 low, then 1 medium and 10 low.
- Every review finding was fixed with a test, except the three low ones listed under "Known limits".
- An automated accessibility audit (axe) of 28 admin pages reports no violations in Easy Share's own pages; the bundled Swagger reference has contrast and label issues of its own.
- The 28 admin pages do not scroll sideways at 390 and 1440 pixels wide.
- The local Docker setup was run end to end, including the Word converter with a real Word file, and backup and restore.
- The server setup runs behind Caddy with HTTPS, locally on two `.localhost` names and on one public server.
- The commands of the install without Docker were run in production mode; the systemd units have not been run on a real Linux server.
- Email was tested with a fake mail sender, not yet against a real mail server.
- The MCP server was tested against the application and with a real MCP handshake, not with a specific agent product.
- The full screen button is wired, but real full screen was not exercised in the automated browser.
- Not done: a test by a person with a screen reader.
- Not done: a professional security audit, which is recommended before confidential use.

### Known limits

- A listed email address causes slightly more server work than an unlisted one when a code is asked for; whether that can be measured from outside is not confirmed.
- In the install without Docker, the content service runs as the same user as the application; the Docker setup separates them.
- When many requests arrive at the same instant, a rate limit can be passed by a few attempts.
- Invitations are sent in the background, not from a durable queue: a restart in the middle loses that batch, and "send again" fixes it.
- The files page reads all of your own files to work out who can see each one before it cuts the page: fine for thousands of files, not for tens of thousands.
- A PDF that relies on fonts not embedded in the file may look different.

### Decisions and why

- Existing folder links do not start showing subfolders; you tick it per link, so what a link exposes stays easy to reason about.
- There is one owner account and other administrators use the admin role, which keeps the rules simple.
- The content address is the same code run as a second application: what matters is a separate address, not separate code.
- Email addresses are compared without regard to upper and lower case, on the whole address.
- The content address answers with `Access-Control-Allow-Origin: *` so that module scripts and fonts load in the sandbox; there are no cookies there, so it grants nothing.
- The first administrator comes from `.env` because that is the simplest start; there is still no built-in password.
- Trashing a file revokes its links and removes it from its folder, so restoring it never re-exposes it.
- Who can open a link cannot be edited, because that would silently change what an already-sent link means; make a new link instead.
- The mail server password is encrypted with the key from `.env` and is never sent back to the browser.
- A user who owns files cannot be deleted, only suspended, because deleting would orphan files, links and the activity history.
- Word conversion is optional because LibreOffice is large and must be isolated; installs that do not need it stay small.
- Ownership can only go to an existing active admin: someone already trusted with administration.
- Turning two-factor off needs a current code, so a stolen password alone is not enough.
- A duplicated link keeps the original's version, so duplicating never exposes a newer version than the original did.
- A high cap per email address sits beside the per-address lockout, so guessing from many places is still slowed down.

## Improvement plan

Each step is built with its API endpoints, MCP tools, token permissions, tests and a
phone-width check, like the steps before it.

### Step 1: guest accounts, copy, phone layout (done, 11 December 2026)

- Sign-in by emailed link and the "Shared with me" page.
- Guest role, and admins switching a person to publisher.
- File copy in the browser, API and MCP.
- API and MCP: restore a link, list what is shared with you, and twelve more MCP tools.
- Lists as cards and a bottom navigation bar on phones.

### Step 2: more file types and easier downloads (done, 11 December 2026)

- Excel and PowerPoint files accepted as download-only.
- CSV, plain text and Markdown files accepted, with a preview.
- "Download all" as one ZIP on a folder link.
- Folder links that include subfolders.

Left for later from this step: formatting Markdown (headings, lists) in the preview, and more
download-only types such as older Office formats and video.

### Step 3: managing guests (done, 11 December 2026)

- A page per person that shows everything they can reach, with "remove all access".
- A guest's own recent activity on their page.
- An owner setting that switches sign-in by emailed link on or off.
- API endpoints and MCP tools for users: list, add a guest or publisher, change a role, suspend, remove access.

### Step 4: stronger sign-in and safety (partly done, 11 December 2026)

Done:

- An email alert when an account signs in from a browser it has not used before.
- A list of your signed-in sessions, with "sign out" for each and "sign out all others".
- A limit on how many times a link can be opened.
- A default end date for new links, set by the owner.

Decided against (11 December 2026): passkeys (two-factor sign-in is enough), backups to a second
location (backups stay as they are), sign-in through an organisation's identity provider. A code security
review was done instead of an outside one; see step 6.

### Step 5: working together (done, 11 December 2026)

- A file request: a folder link through which a customer can send files to you.
- A reminder email three days before a link ends.
- "Opened by 2 of 5" on the link page, next to the per-person list.
- A daily or weekly summary email in place of one email per event.
- A webhook that tells another system when a link is opened, a file is downloaded or files are sent in.

### Step 6: simpler screens, friendlier, safer (done, 11 December 2026)

The full list, with what was decided, is in [improvement-plan.md](improvement-plan.md).

- The link page has tabs (People, Settings, Activity); the link form has three choices and the end date right there.
- A shorter menu, Settings in tabs with one Save each, quieter lists with a "More" menu per row.
- Our own confirm dialog, Undo after moving a file to the trash, bigger touch targets on phones.
- Dates like "3 days ago", and a time zone for the installation and for each person.
- The PIN page can say who shared what. An alert when a link gets many wrong PINs or codes.
- Older Office files, OpenDocument and video upload as download-only files. Markdown is formatted.
- MCP tools are made from the API description, and the API checks every request against it.
- A code security review, with its findings fixed. Install the site as an app on a phone.
- CI checks dependencies, runs a code checker, the sandbox test and a phone layout test.

Still open:

- A check with a real screen reader and a real phone.
- A public demo and "good first issue" tasks for contributors.
