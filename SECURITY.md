# Security

## Reporting a problem

Please do not open a public issue for a vulnerability. Use the private
["Report a vulnerability" form](https://github.com/nasiriubat/easyshare/security/advisories/new) on GitHub. You
will get an answer within a week. Only the latest release is supported.

## What Easy Share protects

- **Files are private until shared.** Uploaded bytes are stored under random names in a
  private directory and are never reachable by a guessable URL.
- **Uploaded HTML cannot attack the application.** It is served only from a second
  origin, in a frame with `sandbox="allow-scripts"` and a Content Security Policy that
  also carries `sandbox`, so the page runs in an opaque origin even if its URL is opened
  directly. It has no access to the application's pages, cookies or storage, and cannot
  make network requests, open popups, submit forms or navigate the top window.
- **Access is checked on every request.** Content is reached through a short-lived lease
  that is re-authorized each time. Revoking a link or a recipient, changing a PIN or
  address, pausing or trashing a file ends access on the next request.
- **Nothing is public by accident.** Public links need an explicit confirmation in the
  browser, and both a flag and a dedicated scope in the API. So does every other step that
  would expose a file publicly: publishing a new version into a public link, moving a file
  into a publicly shared folder, lifting a file's "never public" mark there, or changing a
  public link. A file restored from the trash comes back private and outside any folder.
- **The gate reveals nothing.** Before sign-in a link shows no file name, type or
  recipient list, and every unavailable link looks the same.
- **Credentials are stored as hashes.** Passwords and PINs use Argon2id; tokens, sessions
  and emailed codes are stored as digests. PINs and API tokens are shown once.
- **Sign-ins are visible to the account.** A sign-in from a browser the account has not
  used before is reported to it by email, and the profile lists every signed-in session
  with a way to end it.
- **Guessing is rate limited** for sign-in, two-factor codes, PINs, emailed codes and
  requests for sign-in or reset links.
- **Guest accounts are fenced in.** A guest signs in with a one-time link sent to their
  email (valid 15 minutes, used by pressing a button, so a mail scanner that opens it does
  not use it up). One central check lets a guest request only their "Shared with me" page,
  the links that name their address and sign-out; every page for files, links, users and
  settings, and the whole API, is closed to them. The list shows only links that name their
  address and work right now, and each is opened through the link itself, so its end date,
  view-or-download rule, PIN and revocation apply unchanged. An admin can take a person off
  every link at once, and the owner can switch emailed sign-in off entirely. Owner and admin accounts can
  never sign in by emailed link, and two-factor sign-in is still asked where it is on.
- **Secrets at rest are encrypted.** Two-factor secrets and a mail password entered in
  Settings are encrypted with a key that lives only in `.env`, so a copy of the database
  alone does not reveal them. Only the owner can change mail settings, and the mail server
  may not be a loopback or link-local address.
- **Files sent in by recipients are contained.** Only people who got through a folder
  link that asks for files can send them, never through a public link. Each file passes
  the same checks as a staff upload and arrives as an unpublished draft, so it is listed
  to nobody. Each link and each visitor has a cap.
- **The webhook cannot be turned inwards.** Only the owner sets it. It must be an https
  address whose name resolves only to public internet addresses, checked at every send,
  and redirects are not followed. Messages are signed and carry no PIN and no file content.
- **Office and text files are never interpreted.** Excel and PowerPoint files are checked
  to be what their name says, refused if they carry macros, and only ever sent as a
  download. CSV, text and Markdown are shown by a page of our own in which every character
  of the file is escaped, on the content origin, inside the same sandbox.
- **Word documents are converted in isolation.** LibreOffice runs in its own container
  with no network and no access to the database or stored files. Its output is checked
  and then displayed by the sandboxed PDF viewer like any other untrusted PDF.
- **Text and branding edited in the browser cannot inject code.** Translations are always
  escaped and may only use the placeholders of the original text; the logo is re-encoded
  to a plain PNG; colours are validated and served from a stylesheet.

## What it does not protect against

- **The server operator.** Whoever controls the server can read everything. Files are not
  end-to-end encrypted; use an encrypted disk if the hosting requires it.
- **An authorized recipient.** Anyone who can view a file can copy, screenshot or forward
  its content. "View only" removes the download button; it is not copy protection.
- **Identity beyond the mailbox.** An emailed code or sign-in link proves access to that
  mailbox, so a guest account is exactly as safe as the mailbox behind it. A PIN
  proves knowledge of the PIN. A personal PIN is attributed to a name you typed, and is
  labelled "not verified" in the activity log.
- **A lease in the wrong hands.** A content lease is a bearer value in a URL, valid for
  five minutes unless renewed. Easy Share keeps it out of logs and referrers, but someone
  who obtains it can fetch that one version until it expires.
- **Every leak from hostile HTML.** The sandbox blocks the known channels in current
  browsers, but a page you upload is code you chose to run for your recipients. Only
  upload HTML you trust, and prefer PDF or images for the most sensitive material.
- **Denial of service.** Rate limits can be used to slow a specific recipient's sign-in
  for a while. There is no protection against traffic floods; put a proxy in front if
  you need that.

## Known limits of this release

- No professional security audit. Three independent code reviews have been done (the
  core, then two rounds of later features) and their findings fixed, with one exception
  listed next; an automated suite covers authorization, the gate, upload handling and
  isolation headers. The isolation was verified in Chromium, Firefox and WebKit with
  `tests/browser/isolation_check.py`.
- On an install without Docker both services run as one system user, so the service that
  hands out uploaded files can read the same database and keys as the application. The
  Docker setup runs them as separate containers.
- Rate limits count attempts in the database; under many simultaneous requests a limit
  can be exceeded by a few attempts before it takes hold.
- Asking for an email code, a sign-in link or a password reset gives the same answer for listed and unlisted addresses, but a
  listed address causes slightly more work on the server. Whether that difference can be
  measured from outside has not been ruled out.
- Email delivery was tested against a fake sender, not a range of real mail servers.
- Activity entries are append-only through the application but not tamper-proof against
  the server operator.

## Operating it safely

- Use two different host names for the application and for content. Easy Share refuses to
  start otherwise.
- Keep `EASYSHARE_DEV=0` on a server.
- Back up the secret keys separately from the data.
- Turn on two-factor sign-in for every administrator.
- Set `EASYSHARE_ALLOW_PUBLIC=0` if public links are never appropriate for you.
- Give an AI agent (MCP) a token with only what it needs. Leave out `shares:public` and
  `users:manage` unless you have a reason. File names and other text the agent reads can be
  written by outsiders, for example people who send files in through a link, and may try to
  give the agent instructions.
