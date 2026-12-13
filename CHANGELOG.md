# Changelog

## Unreleased

- Phones: link status and its end date on one line; sign-in and recipient pages without the floating card and tinted band; Get started shows only the steps left, with a progress count.
- Phones, throughout: the title and its actions share one row (secondary actions move into a ⋯ menu, a single main action stays), search applies on Enter without a separate button, filters apply as you pick them and sit two to a row, filter chips and tabs stay on one row that scrolls sideways, and list rows are compact (name and actions on one line, details in a quiet line under it). Activity shows what and when on one line. The list/grid switch sits in the search row.
- Selecting files: on wide screens the actions now appear in the list's own header row, right above the boxes you tick (it says what ticking does while nothing is ticked, and stays in view while you scroll). Phones keep the bar above the bottom menu. Each file's menu has "Move to folder…", and the Delete key moves the ticked files to the trash (with Undo).
- No more drafts, as in any file drive. An upload is ready to share at once: one file goes straight on to the share form. A new version replaces the current one at once (older versions are kept and can be put back), and an upload or copy into a shared folder shows in that folder's links at once. A folder with a public link asks for a tick before a file goes in, and a new version behind a public link asks too. Only files that outsiders send in through a link wait, unseen, until you publish them.
- Breaking for API clients: `POST /files` publishes the file; `POST /files/{id}/versions` publishes the new version, needs `versions:publish` as well as `files:write`, and needs `confirm_public` (with `shares:public`) when a public link would show it.

- A new look throughout: the Inter typeface (bundled, OFL), a calmer type scale, neutrals designed separately for light and dark, the page on an inset sheet beside the menu, quiet section labels and counts in the menu, line-drawn empty states, a sliding tab underline, a check mark when something is copied, and toasts in the corner. A custom accent colour now gets its hover, pressed, soft and focus shades in CSS, for both themes.
- Selecting files (Files and folder pages) brings up an action bar: count, Select all, Move (a folder picker), Copy, Tag, Move to trash, and Clear (Esc). Shift-click selects a range. It sits above the bottom bar on phones.
- Grouped forms: settings and the link form show what each group does beside its fields; required and email fields say what is wrong when you leave them.
- Recipient and sign-in pages: a card that says who shared what, steps for the email code, and a line that the visit is checked and recorded. Emails get a matching HTML part built from the same text.
- Errors is its own menu item under Administration again, with its count. Each entry shows what went wrong, where (page, file, link), who and when, and the next step.
- The owner can clear activity older than 30 or 90 days, or all of it; the clear itself stays recorded. Settings, System sets how long activity (default 365 days, or until cleared) and the error log (default 90 days) are kept; `easyshare cleanup` applies it.

- Simpler screens. The link page has tabs (People, Settings, Activity) and one end-date control; per-person end dates open with Edit; QR code, preset and activity sit in a More menu. The link form has three choices (PIN, specific people with an optional PIN, anyone) and shows the date field when "On a date" is picked. After creating a link you land on its page, with the PIN shown once.
- A shorter menu (Overview, Files, Share links, Activity; Users and Settings; API and MCP under Developers). Settings has tabs with one Save each, a colour picker, and holds Languages and Errors. Rows in lists have one main action and a More menu; only drafts get a badge; normal states are quiet text.
- Our own confirm dialog instead of the browser's. Moving a file to the trash asks nothing and offers Undo for 15 minutes. Phone inputs are 16 px and buttons 44 px. Five text sizes. Visible keyboard focus everywhere; axe-core finds nothing on any page.
- Dates read like "3 days ago" and "ends in 30 days". A time zone for the installation and per person; "on a date" means the end of that day in your zone.
- The PIN and email-code pages can say who shared which file (per link, on by default for new links, off for existing ones). The emails use the same words.
- An email to the owner when a link gets 10 wrong PINs or codes within 15 minutes (at most once an hour; in the summary email for people who chose one). A weekly email to the owner when the self-check finds a failure.
- Empty lists say what to do next; a first-run checklist on the overview; real file type names; Markdown is formatted in the viewer; the errors page says what to do.
- Older Office files (`.doc`, `.xls`, `.ppt`), OpenDocument and video (`.mp4`, `.mov`, `.webm`) upload as download-only files.
- Install the site as an app on a phone (web app manifest; nothing is stored offline).
- MCP tools are generated from the OpenAPI description; the API checks every request's query and body against it (422 with `missing_field`, `invalid_type`, `invalid_value` or `unknown_field`), and refuses a route the description does not list.
- Security review fixes: the upload scan can no longer be slowed down by crafted input; files sent in through a link have a size budget (1 GiB per link, 5 GiB per owner); a user's API tokens are revoked when their password, two-factor or role changes, and making a token asks for the password; widening a public link needs `confirm_public`; email codes lock after 10 wrong tries in an hour; webhooks connect to the address that was checked; per-response sandbox policies are kept.
- `easyshare upgrade` for installs without Docker. A ready-made image on GitHub Container Registry for each release. One page each for install, update, and backup and restore. CI checks dependencies (weekly too), runs ruff, the sandbox test and a phone layout test.
- Breaking for API clients: some 422 codes are now generic (see above), and a non-numeric `limit` or `offset` gives 422 instead of 400.

- File requests: a folder link (never a public one) can let the people who get through it send files in (`allow_upload`). The files pass the usual checks and arrive in the folder as unpublished drafts; the link's maker is told by email.
- A reminder email three days before a link ends, once per end date.
- Summary emails: in Profile, choose one summary a day or a week instead of separate emails about first opens and received files.
- One outgoing webhook for the installation (owner, Settings): signed JSON for opened, downloaded and received events, to an https address on the public internet, sent once.
- The link page shows how many of the named people have opened the link.
- `easyshare cleanup` (the nightly job) also sends the reminders and summaries.

- New-browser alert: an account (not a guest) gets an email when it is signed in to from a browser it has not used before.
- Profile lists "Where you are signed in", with sign-out per session and "Sign out all others".
- Links can have an open limit (`max_opens`): after that many people got through the link's check, nobody new gets in; people already viewing can finish. The link page and the API show how many opens are used.
- The owner sets how long new links last by default (Settings; 30 days unless changed). The link form suggests it, and API and MCP links without an end date get it.

- Managing guests. Users has a "What they can open" page per person, listing every link that names their address, with "Remove all access". A guest's page shows their own recent opens and downloads. The owner can switch sign-in by emailed link off under Settings.
- API: users (`/users`, with the new `users:manage` permission, for owner and admin tokens): list, add a guest or publisher, change the role, suspend, reactivate, list and remove a person's access. It never creates an admin and never returns a password link. MCP has the same seven tools (30 in total).

- More file types. Excel (`.xlsx`) and PowerPoint (`.pptx`) upload as download-only files; CSV, text and Markdown upload and open in a viewer that escapes every character (CSV as a table). A view-only link to a file that cannot be shown is refused, and the form offers "view and download" for such files.
- Folder links can include subfolders (`include_subfolders`, chosen when the link is made; existing links are unchanged). Every rule about what a move, an upload or a publish would expose also looks at links on the folders above.
- "Download all" on a folder link: one ZIP with the files in their subfolders, when the link allows downloading.

- Guest accounts and "Shared with me". A person named on a link can ask for a sign-in link by email (no password), and sees everything shared with their address on one page; links that name them open without a further emailed code. A guest account can reach nothing else. Admins can add guests, and let one upload and share by changing the role to publisher. Publishers without a password can sign in the same way; owner and admin cannot.
- Make a copy of a file, from the file page, in bulk, through the API (`POST /files/{id}/copy`) and MCP.
- API: `POST /shares/{id}/restore` and `GET /shared`. Adding recipients now returns the people just added.
- MCP: twelve more tools, for renaming, moving, copying, trashing and restoring files, folders, recipients, invitations, restoring a link and listing what is shared with you.
- Phones: file, link, user and trash lists show each row as a card with its actions; the main pages are in a bar at the bottom of the screen.
- The theme control is one light/dark button.

- Uploading in the browser publishes the first version, so a new file can be shared straight away. It is still private: only a link exposes a file. An upload into a folder that is already shared by a link stays a draft, and so do uploads through the API and every later version.
- Link names are optional. A new link is named after its file or folder ("Report", then "Report (2)"); the form suggests the name and the API accepts a missing `label`.
- A revoked link can be restored from its page: the same address, PINs and recipients work again. Restoring a public link asks for the public confirmation.
- Row actions carry their name: Share on file rows; Copy link, Revoke and Restore on link rows. Each link row shows how often it was opened, and the file page lists recent activity.
- File, link and create-link pages have a breadcrumb (All files / folder / file / link).
- "Forgot your password?" on the sign-in page when the install can send email: it emails a one-time reset link, answers the same whether or not the address has an account, and is rate limited.
- Creating a link for specific people can email it to them, with a message you can edit. Recipients are entered one per row.
- Choosing a password through a one-time link signs you in; an account with two-factor sign-in is asked for its code.
- "Create share link" is at the top of the file page, and the upload queue has a Share button per file.
- Links remember where they were made (app, REST API or MCP). The Share links page can filter on it, the API returns `created_via` and accepts `GET /shares?created_via=`. Existing links are labelled from the activity log during the upgrade.

## 0.1.0

First release.

- Accounts with owner, admin and publisher roles; two-factor sign-in with recovery codes
- Upload of HTML, ZIP websites, PDF, images and DOCX; paste HTML; private by default
- Isolated content origin with sandbox, Content Security Policy and short-lived leases
- Viewers for HTML, images and PDF
- Links: shared PIN, personal PINs, email code, email code plus PIN, public
- Folder links
- Schedules, expiry, view/download rules, custom addresses, QR codes
- Revoke links and recipients, rotate PINs and addresses, pause sharing, never-public flag
- Versions with draft, publish and rollback; explicit confirmation before public exposure
- Trash with 30-day removal
- Activity log with filters and CSV export
- REST API with scoped tokens, OpenAPI document and built-in interactive reference
- Backup, restore and cleanup commands
- Docker Compose for local use and for a server with automatic HTTPS
- English and Finnish, with an in-browser editor for texts and new languages
- Nested folders, tags, favourites, sorting and bulk actions
- Editing a link after creation
- Watermark, focus mode and full screen in the viewer
- Email invitations and first-open notifications
- Settings in the browser: site name, logo, accent colour, footer, public-link switch,
  two-factor requirement, test email, system check
- Word document preview through an isolated converter (optional Docker profile)
- MCP server for AI agents
- Ownership transfer, with the owner's password and second factor re-checked
- Sharing presets, duplicate link, preview as recipient
- Grid view and paging on the files page
- Idempotency keys in the API
- Install guide and service files for servers without Docker
- Overview as an action centre: shortcuts, what needs attention, recent files, recent
  activity, the week's numbers and most opened files
- Email server settings in the browser (owner only, password stored encrypted); `.env`
  still takes precedence
- Error log page with "Clear all"
- MCP server page with a ready-to-copy configuration
- Icon action columns on files, links, users, recipients and trash
- Choose a folder and tags when uploading or pasting
- Server-side paging and search on users, links and trash
- Deleting a user account that owns nothing
- Messages appear as notifications in the top-right corner
- Renamed from PageGate to Easy Share: package and commands `easyshare`, settings
  `EASYSHARE_*`, API tokens start with `es_`
- Pictures open in a framed viewer with a clear toolbar and a full-screen button
- Live preview on the file page
- Action buttons on files and folders inside a folder
- File page organised in tabs
- Upload page with a queue that shows the progress and result of every file
- MCP server: a refused tool call now tells the agent why (missing confirmation, unknown id,
  wrong token, local files off)
