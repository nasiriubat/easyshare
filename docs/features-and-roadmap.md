# Easy Share: features and improvement plan

Status on 11 December 2026. The first part lists what Easy Share does today, one plain
sentence per point. The second part is the improvement plan: what comes next, in order.

## What we have

### Uploading and file types

- You can upload a single HTML file, or paste HTML straight into the browser.
- You can upload a ZIP of linked pages, and it is shared as one small website.
- You can upload PDFs, images and Word documents.
- You can upload Excel and PowerPoint files; they are shared for download and are never opened by the server.
- You can upload CSV, plain text and Markdown files.
- A new file is published as soon as it is uploaded, and stays private until you create a link.
- Every upload is checked: the content must match its file type, and oversized or unsafe archives are refused.
- At upload, Easy Share warns you when a page uses things that will not work when shared, such as scripts from other websites.

### Sharing

- A link can be opened by anyone with a PIN, by named people who confirm their email, by named people plus a PIN, or by anyone with the link.
- Recipients need no account and no password.
- Each link has its own rule: preview only, preview and download, or download only.
- Each link can have an end date and a start date; the owner sets how long new links last unless the maker chooses.
- A link can stop letting people in after a set number of opens.
- A folder link can ask for files: people who get through it can send files in, and these arrive as drafts that only you see.
- One file can have many links, each with different settings.
- A folder can be shared with one link that lists its published files.
- A folder link can include the files in all its subfolders, if you tick that when you create it.
- A link that only allows viewing cannot be made for a file that cannot be shown in the browser, so nobody gets an empty page.
- New links get a name automatically, which you can change.
- You can email the link to the named people with your own message.
- You can save link settings as presets and duplicate an existing link.
- A link has a QR code, and its address or PIN can be replaced.
- Public links can be switched off for the whole installation.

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

### What the recipient sees

- HTML, websites, images and PDFs open in the browser.
- CSV files open as a table, and text and Markdown files as readable text (Markdown is not formatted).
- Word documents open in the browser when the optional converter is installed, and are download-only without it.
- An optional watermark shows who is viewing.
- The viewer has a focus mode and full screen.
- A folder link shows a list grouped by subfolder, and each file can be opened or downloaded from it.
- "Download all" on a folder link gives every file as one ZIP, when the link allows downloading.

### Organising

- Files live in nested folders and can have tags and favourites.
- A file can be moved to another folder, copied, renamed and deleted, one at a time or several at once.
- Deleted files go to a trash, can be restored, and are removed after 30 days.
- Files can be searched, sorted and shown as a list or a grid.
- A replacement upload is a draft until you publish it, and you can go back to an older version.
- A link can stay on one version or follow the latest.
- Every inner page has a breadcrumb back to the folder and the file list.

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

### API and MCP

- A REST API covers files (including copy, move and trash), versions, folders, share links (including restore), recipients, invitations, QR codes, activity, "shared with me" and users.
- Through the API, an owner or admin token can add guests and publishers, change their role, suspend them and remove a person's access; it can never create an admin or hand out a password link.
- API tokens are personal, expire, can be revoked, and carry only the permissions you pick.
- A public link through the API needs an explicit confirmation and its own permission.
- The API has built-in interactive documentation and an OpenAPI file.
- An MCP server gives AI agents 30 tools for the same things, under the same rules.
- Guest accounts have no API access.

### Look, phones and languages

- Site name, logo, accent colour and footer can be changed in Settings.
- English and Finnish are included, and any text can be edited or a language added in the browser.
- One button switches between light and dark.
- On a phone, lists show each row as a card with its actions, and the main pages sit in a bar at the bottom.

### Running it

- It is one small server with SQLite, with no separate database to run.
- It installs with Docker or directly with Python.
- Backup and restore are single commands, and expired data is cleaned up automatically.
- A push to the main branch can deploy to the server, with a backup first and a rollback on failure.
- It is open source under the MIT licence, with an automated test suite.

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

Still open, each waiting for a decision:

- Passkeys for staff. This needs one more software library and a careful build of its own.
- Encrypted backups to a second location, with a tested restore. This needs a storage place outside the server.
- A review by an independent security tester, with the findings published.

### Step 5: working together (done, 11 December 2026)

- A file request: a folder link through which a customer can send files to you.
- A reminder email three days before a link ends.
- "Opened by 2 of 5" on the link page, next to the per-person list.
- A daily or weekly summary email in place of one email per event.
- A webhook that tells another system when a link is opened, a file is downloaded or files are sent in.

### Step 6: polish and the open source project

- A simpler share form, with the rarely used settings on a second tab.
- A full keyboard and screen-reader check against WCAG 2.2 AA.
- Installing the site as an app on a phone's home screen.
- Sign-in through an organisation's own identity provider (OIDC).
- A public demo, a short video, and "good first issue" tasks for contributors.
