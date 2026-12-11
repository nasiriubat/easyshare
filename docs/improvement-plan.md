# Easy Share: improvement plan

Written 11 December 2026, after the product and UI review of the same day.

**Status, 11 December 2026: done.** Everything below was built, except what is listed under
"Not doing" and two things that need people: a check with a real screen reader and phone, and a public
demo. User management stays in the API and MCP because it was asked for.

How to read it:

- Each point is one change. **P1** = do first, **P2** = next, **P3** = later.
- The order to work in is at the end.
- Rule for this plan: remove and regroup before adding. No new framework, no build step.

## 1. One backend, three faces

The question: can the web pages, the API and the MCP server share one implementation?

### How it is built today

- The rules live in one place already: `easyshare/services/`. Who may do what, validation and the audit log are there.
- The web pages call the services directly and render HTML on the server.
- The API calls the same services and returns JSON.
- The MCP server is already built on the API. Every tool is one or two API calls with a token.
- The OpenAPI file is written by hand in `openapi.py`. A test checks it lists every route.

So the logic is not written three times. What is written three times is the thin layer on top:
a web handler with its page, an API handler with its OpenAPI entry, and an MCP tool.

### What I recommend

- **Keep the web pages on the services, not on the API.** (decision)
  - Moving the browser onto the API means a JavaScript app, a build step and a second way to sign in.
  - Today a browser session can never authorise an API call. That is a security rule worth keeping.
  - Server-rendered pages are the reason the stack is small and the pages work on a slow phone.
- **P1. Generate the MCP tools from the OpenAPI file.**
  - The OpenAPI file already names every call, its inputs and its description.
  - A short allow-list says which calls become tools and under which name.
  - Keep three or four hand-written tools where an agent needs more than one call, such as "upload a local file".
  - Result: a new API call becomes an MCP tool by adding one line.
  - See "Packages" below for how.
- **P1. Make the OpenAPI file the one place that describes inputs.**
  - Today each API handler checks its inputs by hand, and the OpenAPI file repeats them.
  - Check the request against the OpenAPI entry in one shared step.
  - Result: the document and the behaviour cannot drift apart.
- **P1. Decide what the API is for, and stop there.**
  - In: upload, versions, folders, links, recipients, activity.
  - Also in, because it was asked for: user management.
  - Out: settings, languages.
  - A new feature gets an API call only when a script or an agent needs it.
- **P2. Share the input parsing between web and API.**
  - Both turn a form or a JSON body into the same object, for example `ShareInput`.
  - One function per object, used by both, in the services.

### Packages

Checked on 11 December 2026.

- **A package that turns an OpenAPI file into MCP tools exists: `fastmcp`.**
  - `FastMCP.from_openapi(spec, client)` makes one tool per API call.
  - It supports an allow-list, renaming, and carries the descriptions over.
  - Its own documentation warns: agents work clearly better with a small, curated set of tools than with a whole API converted as it is.
  - It is at major version 4, so it changes often.
- **The official `mcp` package, which we use now, has no such generator.** Tools are written by hand.
- **My recommendation: a small generator of our own, about 100 lines, no new package.**
  - The MCP server already has its own API client. It refuses redirects and limits which local files it reads. Keep that.
  - The generator reads our OpenAPI file and the allow-list, and registers the tools.
  - We keep the curated set of about 30 tools, so the warning above does not apply.
  - If this grows past a few hundred lines, switch to `fastmcp`. It is installed only on the agent's computer, never on the server.
- **Do not adopt a package that generates the OpenAPI file from the code** (APIFlask, flask-smorest, flask-openapi3).
  - Each brings a schema library (marshmallow or pydantic) and a rewrite of all 44 API handlers.
  - The hand-written file with its test already works. Using it to check inputs gives the same benefit.

## 2. Screens and workflows

### Share link page (redesign)

- **P1. Split it into tabs, like the file page:** People, Settings, Activity.
- **P1. Top of the page:** link address, Copy, status, end date. Nothing else.
- **P1. Remove the read-only summary.** The settings below it say the same thing.
- **P1. One expiry control** instead of "Expires" plus "Expiry date".
- **P2. Per-person end date:** behind an "Edit" on the row, not a date field and a Save on every row.
- **P2. QR code:** behind a "QR code" button.
- **P2. "Save as preset":** move into a "more" menu.
- **P2. Revoke and "New address":** a clearly separate block at the bottom.

### Share form

- **P1. "On a date" shows the date field right there.** Today it is hidden inside Advanced.
- **P1. Three choices for who can open it.** "Specific people + PIN" becomes a tick box under "Specific people".
- **P2. Personal PINs move into Advanced.**
- **P2. Limit the form width to about 720px.** On a wide screen the name field is 1,100px wide.
- **P2. After creating, go straight to the link page** with the address and PIN shown once at the top.

### Navigation

- **P1. Main menu holds four things:** Overview, Files, Share links, Activity.
- **P1. API and MCP server move to a "Developers" group** at the bottom.
- **P1. Languages and Errors move under Settings.**
- **P2. "New folder" becomes a button.** No input field inside the menu.
- **P3. Guests get no sidebar.** They have one page.

### Files and folders

- **P1. Row actions:** "Share" and a "more" menu. Today there are five controls per row.
- **P1. The bulk bar appears only after you tick a file.**
- **P1. Show "Draft" only.** Drop the green "Published" badge that every file has.
- **P2. Folder page:** files first. Rename becomes a pencil next to the title.
- **P2. "Delete folder" moves into a "more" menu.** It is the loudest button on the page today.
- **P2. Fix the folder note.** It still says a folder link never shows subfolders.
- **P3. File page header:** drop "Open full preview"; "Preview" does the same.

### Settings

- **P2. Tabs:** Branding, Sharing and sign-in, Email, Integrations, System.
- **P2. One Save per tab.** Today there are five Save buttons on one page.
- **P3. Colour picker** for the accent colour instead of a typed code.

### Overview

- **P2. Remove the four file-count cards** and the "Paste HTML" and "New folder" tiles.
- **P2. Activity list:** drop the Result column when everything is OK. Show failures only.
- **P2. On a phone, show activity as cards.** The table is cut off today.
- **P3. Recent files:** a real thumbnail, or a compact list.

### Users

- **P2. Row actions:** "Edit" and a "more" menu. Today there are six icons without labels.

## 3. Look, phones and accessibility

- **P1. Inputs are 16px on phones.** At 15px an iPhone zooms in on every field.
- **P1. Buttons are at least 44px high on phones.** Icon buttons are 32px today.
- **P1. Destructive actions never sit next to harmless ones** without space.
- **P1. Replace the browser's confirm box** with our own dialog. Bootstrap is already bundled.
- **P1. Moving a file to the trash needs no confirmation.** Show an "Undo" message instead.
- **P2. Text sizes:** five steps (13, 15, 16, 18, 24). Today there are seven, and titles barely stand out.
- **P2. Badges show exceptions.** A row of green pills that never change tells nothing.
- **P2. Every icon button has a visible label or sits in a labelled menu.** A tooltip does not work on touch.
- **P2. Viewer on a phone:** keep the word "Focus" and "Leave" next to the icons.
- **P2. Full keyboard and screen-reader check** against WCAG 2.2 AA, on a real phone and a real screen reader.

## 4. Friendliness

- **P1. Dates people can read.** "3 days ago", "ends in 30 days". The exact time on hover.
- **P1. A time zone setting.** Today everything is UTC, so a link "ending on the 10th" ends at 02:00 in Finland.
- **P1. The PIN page says what is being opened and from whom,** when the owner allows it.
  - Today it says only "Protected content". A recipient cannot tell it from a fake.
- **P2. Empty states that say what to do next,** with one button. First run: "Upload your first file".
- **P2. Plain words for file types.** "Excel or PowerPoint" becomes the real type.
- **P2. One explanation of the three ways in** (PIN, emailed code, sign-in link), shown where you choose.
- **P3. A short first-run checklist** on the Overview: set up email, upload a file, create a link.
- **P3. Format Markdown** in the preview.

## 5. Security

- **P1. Check dependencies for known flaws in CI** on every push, and weekly.
- **P2. The emailed code and sign-in link emails name the site and the sender** in the same words as the PIN page.
- **P2. An owner alert** when a link gets many refused attempts in a short time.
- **P3. A security review of the code,** with the findings fixed. An outside tester can follow later.
- Not doing, by decision:
  - Backups to a second place: backups stay as they are now.
  - Passkeys: two-factor sign-in from the profile page is enough.
  - Sign-in through an organisation's identity provider (OIDC).
  - Two-factor for the current accounts and the first admin password in `.env` stay parked.

## 6. Robustness

- **P1. Run the real-browser checks in CI.** The sandbox test exists but runs by hand today.
- **P1. A phone-width screenshot check in CI** for the ten main pages, so layout breaks are caught.
- **P2. Rename tests by feature.** `test_step2` to `test_step5` and `test_final_batch` say when, not what.
- **P2. Split `services/shares.py`** (1,026 lines) into create, access check, and recipients.
- **P2. Errors page says what to do.** "Email could not be sent: check Settings, Email", with a link.
- **P2. A weekly self-check email to the owner** when `doctor` finds a problem.
- **P3. Add a code checker (ruff) to CI.** One tool, no runtime dependency.

## 7. Lean stack and deployment

- **Keep:** Flask, SQLite, server-rendered pages, bundled Bootstrap, plain JavaScript, no build step.
- **Keep:** the second address for uploaded content. It is the one complex part and it is needed.
- **P2. One command to update a server:** pull, back up, migrate, restart, check health, roll back on failure.
  - The GitHub deploy does this already. Offer the same as `easyshare upgrade` for a manual install.
- **P2. Publish a ready-made Docker image** for each release, so a server does not build from source.
- **P2. One page of documentation per job:** install, update, back up, restore.
- **P3. Load Swagger UI and PDF.js only on the pages that use them.** Check that this is already so.
- **Documents:** keep `README`, `CHANGELOG` and this plan. Fold `tracker.md` into `features-and-roadmap.md`.

## 8. New features

Few on purpose. Each one answers something a user meets today.

- **P2. Time zone setting** (see Friendliness).
- **P2. Sender and file name on the PIN page** (see Friendliness).
- **P2. Install as an app on a phone's home screen.**
- **P3. Markdown formatting in the preview.**
- **P3. More download-only types:** older Office formats, video.
- **P3. A public demo and a short video** for the open source project.

## 9. Hide or remove

- "Paste HTML" as a top-level tile. Keep it in the "Create new" menu.
- The App / API / MCP filter on Share links. Replace it with Active, Scheduled, Ended, Revoked.
- The SHA-256 column on Versions. Show it in a details view.
- User management through the API and MCP stays: it was asked for.

## 10. Order of work

1. **Share link page and share form.** The biggest gain for daily use.
2. **Navigation and Settings regrouping.** Small change, clearer product.
3. **Phone basics:** 16px inputs, 44px buttons, own confirm dialog, undo for trash.
4. **Dates and time zone.**
5. **MCP from OpenAPI, and OpenAPI as the input check.** Stops the triple work before the next feature.
6. **Dependency check in CI, browser checks in CI.**
7. **Row menus, badges, text sizes.**
8. **Everything marked P3.**
