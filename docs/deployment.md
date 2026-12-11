# Running Easy Share on a server

Easy Share runs as two small containers built from one image: `web` (the application) and
`content` (the separate address that serves uploaded files). A one-shot `setup` container
runs first on every start: it upgrades the database, removes expired data and, on the
first start, creates the administrator from `.env`. All data lives in one Docker volume.

This page explains the running system. Each job has its own short page:

| Job | Page |
|---|---|
| Install with Docker | [install.md](install.md) |
| Install without Docker | [manual-install.md](manual-install.md) |
| Update | [update.md](update.md) |
| Back up and restore | [backup-restore.md](backup-restore.md) |

## What is exposed

Only Caddy listens on the network. The application containers run as a non-root user,
with a read-only filesystem and no Linux capabilities. Neither Caddy nor the application
writes request paths to logs, because link addresses travel in the path.

## Email (optional)

"Specific people" links send a sign-in code by email. The simplest way to set it up is in
the browser: sign in as the owner, open **Settings → Email**, fill in the mail server and
send a test email. The password is stored encrypted and is never shown again.

If you prefer to keep it in configuration, set these in `.env` and run the `up` command
again. Values in `.env` take precedence, and the form in Settings becomes read-only:

```sh
MAIL_ENABLED=1
MAIL_HOST=smtp.example.org
MAIL_PORT=465
MAIL_ENCRYPTION=ssl          # or starttls with port 587
MAIL_USERNAME=...
MAIL_PASSWORD=...
MAIL_FROM_ADDRESS=share@example.org
```

Use a dedicated mailbox or an app password, not a personal account password. The mail
server sees recipient addresses and the codes.

## Word document previews (optional)

Set `EASYSHARE_DOCX_PREVIEW=1` in `.env` and add `--profile docx` to every compose command:

```sh
docker compose -f compose.prod.yaml --profile docx up -d --build
```

This starts two more containers. `converter` runs LibreOffice and is locked down: no
network, read-only filesystem, no capabilities, memory and process limits, and it can
see only an exchange folder, never the database or stored files. `worker` moves documents
in and results out, and checks that each result really is a PDF. If the flag is on but
the profile is not running, Word files stay at "preview is being prepared".

## AI agents (MCP)

The MCP server runs where the agent runs, not on the Easy Share server:

```sh
git clone https://github.com/nasiriubat/easyshare.git && cd easyshare
uv sync --extra mcp        # or: pip install ".[mcp]"
EASYSHARE_URL=https://share.example.org EASYSHARE_API_TOKEN=es_... uv run easyshare-mcp
```

Create the token on the API page with only the scopes the agent needs. Leave out
`shares:public` unless the agent should be able to make things public.

## Housekeeping

Expired data (trash older than 30 days, dead sessions, activity and error log entries older than the retention set in Settings, by default 365 and 90 days) is
removed on every start. For a server that stays up for months, run it daily from cron:

```sh
0 4 * * * cd /path/to/easyshare && docker compose -f compose.prod.yaml run --rm web easyshare cleanup
```

## Locked out

```sh
docker compose -f compose.prod.yaml run --rm web easyshare user recover --email you@example.org
```

prints a one-time password reset link. Add `--disable-two-factor` if the authenticator
is lost. This needs shell access to the server, which is the point.

## Limits

One server, SQLite, local disk. That is comfortable for a team and thousands of files;
it is not a high-availability setup. Keep the data volume on a local disk, not a network
filesystem.
