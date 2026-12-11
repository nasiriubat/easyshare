# Changelog

## Unreleased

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
