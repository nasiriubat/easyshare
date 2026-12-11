# Installing Easy Share without Docker

For a Linux server with systemd. If you can use Docker, [install.md](install.md) is
shorter. Word document previews need the Docker converter and are not available in this
setup; Word files can still be shared for download.

## What you need

- Linux with systemd, Python 3.11 or newer, and [uv](https://docs.astral.sh/uv/).
- [Caddy](https://caddyserver.com/) (or another reverse proxy that terminates HTTPS).
- Two host names pointing at the server: one for the application, one for uploaded
  content. They must be different.

## 1. Install

```sh
sudo useradd --system --home-dir /opt/easyshare --shell /usr/sbin/nologin easyshare
sudo mkdir -p /opt/easyshare /var/lib/easyshare /etc/easyshare
sudo git clone https://github.com/nasiriubat/easyshare.git /opt/easyshare
cd /opt/easyshare && sudo uv sync --frozen --no-dev
sudo chown -R easyshare:easyshare /var/lib/easyshare
sudo chmod 700 /var/lib/easyshare
```

## 2. Configure

```sh
sudo /opt/easyshare/.venv/bin/easyshare init --env-file /etc/easyshare/easyshare.env \
     --app-url https://share.example.org --content-url https://share-content.example.net \
     --data-dir /var/lib/easyshare
sudo chown root:easyshare /etc/easyshare/easyshare.env && sudo chmod 640 /etc/easyshare/easyshare.env
```

`init` writes fresh secret keys and sets `EASYSHARE_DEV=0` for https addresses. Then edit
`/etc/easyshare/easyshare.env`:

```sh
EASYSHARE_ADMIN_EMAIL=you@example.org
EASYSHARE_ADMIN_PASSWORD=<a password of 12 or more characters>
EASYSHARE_TRUSTED_PROXIES=1
```

`EASYSHARE_TRUSTED_PROXIES=1` matters: it tells Easy Share that Caddy is in front, so rate
limits see the visitor's address rather than Caddy's. Set the `MAIL_` values too if you
want links for specific people. Keep a copy of this file somewhere safe: the keys in it
cannot be recovered.

## 3. Start

```sh
sudo cp /opt/easyshare/deploy/systemd/easyshare-*.service /opt/easyshare/deploy/systemd/easyshare-cleanup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now easyshare-web easyshare-content easyshare-cleanup.timer
```

`easyshare-web` upgrades the database and creates the administrator from the configuration
on first start. The services listen on `127.0.0.1:8000` and `127.0.0.1:8001` only.

## 4. HTTPS

Copy [deploy/Caddyfile.manual](../deploy/Caddyfile.manual) to `/etc/caddy/Caddyfile`,
replace the two host names, and reload Caddy:

```sh
sudo systemctl reload caddy
```

With another proxy, forward each host name to its port, pass the original `Host` header,
set `X-Forwarded-For` / `X-Forwarded-Proto` / `X-Forwarded-Host` itself and discard any that
the visitor sent (Easy Share trusts one proxy's word for them), do not cache, and do not log
request paths
(link addresses and one-time account links travel in the path).

## 5. Check

```sh
sudo -u easyshare EASYSHARE_ENV_FILE=/etc/easyshare/easyshare.env /opt/easyshare/.venv/bin/easyshare doctor
```

Then open the application address and sign in. Afterwards you can remove
`EASYSHARE_ADMIN_PASSWORD` from the configuration file.

## Day to day

Every command needs the same user and configuration file; an alias helps:

```sh
alias es='sudo -u easyshare EASYSHARE_ENV_FILE=/etc/easyshare/easyshare.env /opt/easyshare/.venv/bin/easyshare'
es backup --out /var/lib/easyshare/backups     # then copy the archive off the server
es user recover --email you@example.org       # locked out
```

## Updating

```sh
sudo EASYSHARE_ENV_FILE=/etc/easyshare/easyshare.env /opt/easyshare/.venv/bin/easyshare upgrade
```

`easyshare upgrade` backs up, runs `git pull --ff-only`, installs what the new version
needs, upgrades the database, prints the restart command and runs `doctor`. Add
`--restart` to let it restart the two services itself. It needs root because the install
folder belongs to root; the backup and the database upgrade run as the `easyshare` user.
If the database upgrade fails it tells you how to go back to the backup it has just made.

What each step does, and the same commands by hand: [update.md](update.md).

## Backup and restore

`es backup` above writes the archive. Restoring onto a fresh server is described in
[backup-restore.md](backup-restore.md).

## A note on separation

Both services run as the same `easyshare` user here, so the service that hands out
uploaded files can read the same database and keys as the application. Uploaded content
is still only ever executed in the visitor's browser sandbox, never on the server. If you
want a harder boundary on the server too, use the Docker setup, where each service is its
own container.

## What has been verified

The commands the service files run (`easyshare migrate`, `easyshare user ensure-owner`, and
both `gunicorn` lines) have been run in production mode and answer correctly. The systemd
units and this procedure as a whole have not yet been exercised on a real Linux server.
`easyshare upgrade` is covered by unit tests with git, uv and systemctl replaced by
stand-ins; it has not yet been run as root on a real server.
