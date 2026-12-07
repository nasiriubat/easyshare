# Deploying Easy Share

Easy Share runs as two small containers built from one image: `web` (the application) and
`content` (the separate address that serves uploaded files). A one-shot `setup` container
runs first on every start: it upgrades the database, removes expired data and, on the
first start, creates the administrator from `.env`. All data lives in one Docker volume.

## What you need

- A Linux server with Docker and the Compose plugin, and ports 80 and 443 open.
- **Two host names** pointing at the server: one for the application and one for uploaded
  content, for example `share.example.org` and `share-content.example.net`. They must be
  different. Two different domains isolate best; two subdomains of one domain also work.

Two names are required because uploaded HTML must never be served from the address you
sign in on. Easy Share refuses to start if they are the same.

## Steps

```sh
git clone https://github.com/nasiriubat/easyshare.git && cd easyshare
cp .env.example .env
```

Edit `.env`:

```sh
EASYSHARE_APP_URL=https://share.example.org
EASYSHARE_CONTENT_URL=https://share-content.example.net
EASYSHARE_DEV=0
EASYSHARE_ADMIN_EMAIL=you@example.org
EASYSHARE_ADMIN_PASSWORD=<a password of 12 or more characters>
```

Leave the three `EASYSHARE_..._KEY` / `PEPPER` lines empty; they are generated on first
start and stored in the data volume. Then:

```sh
docker compose -f compose.prod.yaml up -d --build
docker compose -f compose.prod.yaml logs setup      # should end with "Owner ... created from .env"
docker compose -f compose.prod.yaml run --rm web easyshare doctor
```

Open your application address and sign in. Caddy obtains and renews the HTTPS
certificates by itself; the first request can take a few seconds.

After the first start you can remove `EASYSHARE_ADMIN_PASSWORD` from `.env`. It is only
read when no administrator exists; change the password inside Easy Share (Profile).

## Trying the production setup on your own machine first

You can run the same stack locally: any name ending in `.localhost` points at your own
machine, and Caddy issues its own certificate for it (your browser will warn about it).
Set `EASYSHARE_APP_URL=https://app.localhost` and
`EASYSHARE_CONTENT_URL=https://content.localhost` in `.env` and start it as above.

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

Expired data (trash older than 30 days, dead sessions, activity older than 90 days) is
removed on every start. For a server that stays up for months, run it daily from cron:

```sh
0 4 * * * cd /path/to/easyshare && docker compose -f compose.prod.yaml run --rm web easyshare cleanup
```

## Upgrading

```sh
docker compose -f compose.prod.yaml run --rm web easyshare backup --out /data/backups
git pull
docker compose -f compose.prod.yaml up -d --build
```

The `setup` container upgrades the database before the new version starts.

## Backup and restore

```sh
# writes /data/backups/easyshare-backup-<date>.tar.gz inside the volume
docker compose -f compose.prod.yaml run --rm web easyshare backup --out /data/backups

# copy it off the server
docker compose -f compose.prod.yaml cp web:/data/backups ./backups
```

The archive contains the database and every uploaded file, with checksums. It does **not**
contain the secret keys. Save them once, somewhere private:

```sh
docker compose -f compose.prod.yaml run --rm web cat /data/easyshare.env
```

(If you filled the keys into `.env` yourself, back up `.env` instead.) Without the same
keys a restored install cannot verify PINs or read stored two-factor secrets.

To restore on a fresh server: set up `.env` as above, put the saved keys into `.env`,
then:

```sh
docker compose -f compose.prod.yaml run --rm setup                       # creates the volume
docker compose -f compose.prod.yaml cp ./easyshare-backup.tar.gz web:/data/restore.tar.gz
docker compose -f compose.prod.yaml run --rm web easyshare restore /data/restore.tar.gz --force --yes
docker compose -f compose.prod.yaml up -d
```

Links and sessions that existed at backup time are active again after a restore; review
them.

## Locked out

```sh
docker compose -f compose.prod.yaml run --rm web easyshare user recover --email you@example.org
```

prints a one-time password reset link. Add `--disable-two-factor` if the authenticator
is lost. This needs shell access to the server, which is the point.

## Running it locally

`docker compose up -d --build` (without `-f`) runs the same image over plain http on
`localhost:8000`, bound to this machine only. Use it for trying things out.

If Docker reports "all predefined address pools have been fully subnetted", it has run
out of network ranges because of unused networks from other projects. Run
`docker network prune`, or create `compose.override.yaml`:

```yaml
networks:
  default:
    ipam:
      config:
        - subnet: 10.213.77.0/24
```

## Limits

One server, SQLite, local disk. That is comfortable for a team and thousands of files;
it is not a high-availability setup. Keep the data volume on a local disk, not a network
filesystem.
