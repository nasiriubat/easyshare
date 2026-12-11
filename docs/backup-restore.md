# Backing up and restoring Easy Share

A backup is one archive with the database and every uploaded file, with checksums. It
does **not** contain the secret keys. Keep the keys separately; without the same keys a
restored install cannot verify PINs or read stored two-factor secrets.

One server holds the only copy until you move the archive somewhere else. Copy it off
the server.

## Back up, with Docker

```sh
# writes /data/backups/easyshare-backup-<date>.tar.gz inside the volume
docker compose -f compose.prod.yaml run --rm web easyshare backup --out /data/backups

# copy it off the server
docker compose -f compose.prod.yaml cp web:/data/backups ./backups
```

Save the secret keys once, somewhere private:

```sh
docker compose -f compose.prod.yaml run --rm web cat /data/easyshare.env
```

(If you filled the keys into `.env` yourself, back up `.env` instead.)

## Restore, with Docker

On a fresh server: set up `.env` as in [install.md](install.md), put the saved keys into
`.env`, then:

```sh
docker compose -f compose.prod.yaml run --rm setup                       # creates the volume
docker compose -f compose.prod.yaml cp ./easyshare-backup.tar.gz web:/data/restore.tar.gz
docker compose -f compose.prod.yaml run --rm web easyshare restore /data/restore.tar.gz --force --yes
docker compose -f compose.prod.yaml up -d
```

## Back up, without Docker

With the `es` alias from [manual-install.md](manual-install.md):

```sh
es backup --out /var/lib/easyshare/backups     # then copy the archive off the server
```

The keys are in `/etc/easyshare/easyshare.env`. Keep a copy of that file somewhere safe.

## Restore, without Docker

On a fresh server: install and configure as in [manual-install.md](manual-install.md),
using the saved configuration file (same keys). Then stop both services, restore, and
start them again:

```sh
sudo systemctl stop easyshare-web easyshare-content
es restore /path/to/easyshare-backup.tar.gz --force --yes
sudo systemctl start easyshare-web easyshare-content
```

## After a restore

Links and sessions that existed at backup time are active again after a restore; review
them. Then run `easyshare doctor`.

## The commands themselves

```sh
easyshare backup            # write a backup archive (--out chooses the folder, default ./backups)
easyshare restore FILE      # restore one (stop Easy Share first)
```

`restore` refuses to replace existing data without `--force`, asks for confirmation
without `--yes`, and checks every checksum before it changes anything.
