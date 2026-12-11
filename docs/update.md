# Updating Easy Share

Every update starts with a backup. The database is upgraded by the new version itself
when it starts. To go back after a failed update, see
[backup-restore.md](backup-restore.md).

## With Docker, built on the server

```sh
docker compose -f compose.prod.yaml run --rm web easyshare backup --out /data/backups
git pull
docker compose -f compose.prod.yaml up -d --build
```

The `setup` container upgrades the database before the new version starts. Check the
result:

```sh
docker compose -f compose.prod.yaml run --rm web easyshare doctor
```

If you use Word previews, add `--profile docx` to every compose command.

## With Docker, using the published image

Back up, set the new release in `.env` (`EASYSHARE_VERSION=...`), then:

```sh
docker compose -f compose.prod.yaml run --rm web easyshare backup --out /data/backups
git pull                                              # compose file and Caddy configuration
docker compose -f compose.prod.yaml pull
docker compose -f compose.prod.yaml up -d --no-build
```

## Without Docker

One command does the steps in order:

```sh
sudo EASYSHARE_ENV_FILE=/etc/easyshare/easyshare.env /opt/easyshare/.venv/bin/easyshare upgrade
```

1. It writes a backup to the `backups` folder in the data directory (`--backup-dir`
   chooses another place).
2. It runs `git pull --ff-only` in the install folder. If that folder is not a git
   checkout it says so and skips the step.
3. It runs `uv sync --frozen --no-dev`, if `uv` is found.
4. It upgrades the database.
5. It prints the restart command. It restarts the services itself only with `--restart`.
6. It runs `easyshare doctor`.

It runs as root because the install folder belongs to root; the steps that touch your
data run as the user who owns the data directory. It stops at the first step that fails
and says what was and was not changed. If the database upgrade fails, it prints the
commands that put the previous code back and restore the backup it has just made.

It does not check that the site answers after the restart. Do that yourself:

```sh
curl -fsS http://127.0.0.1:8000/healthz && curl -fsS http://127.0.0.1:8001/healthz
```

The same by hand, with the `es` alias from [manual-install.md](manual-install.md):

```sh
es backup --out /var/lib/easyshare/backups
cd /opt/easyshare && sudo git pull && sudo uv sync --frozen --no-dev
sudo systemctl restart easyshare-web easyshare-content
```

## From GitHub

In the project's own repository, a push to `main` asks the server to update itself
(`.github/workflows/deploy.yml`): the server pulls, builds, restarts, checks health and
goes back to the previous version if the new one does not come up.
