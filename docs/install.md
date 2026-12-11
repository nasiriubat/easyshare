# Installing Easy Share with Docker

This page puts Easy Share on a server with HTTPS. For a server without Docker, see
[manual-install.md](manual-install.md). How the pieces fit together, email, Word previews
and housekeeping are in [deployment.md](deployment.md).

Afterwards: [update.md](update.md) and [backup-restore.md](backup-restore.md).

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

Now save the secret keys somewhere private: see [backup-restore.md](backup-restore.md).

## Option: the published image instead of building

The steps above build the image on the server. Releases are also published as a
ready-made image, `ghcr.io/nasiriubat/easyshare`, tagged with the version and `latest`.
The published versions are listed on the
[packages page](https://github.com/nasiriubat/easyshare/pkgs/container/easyshare); if the
release you want is not there, build as above.

You still need the clone: it holds `compose.prod.yaml` and the Caddy configuration. Add
two lines to `.env`:

```sh
EASYSHARE_IMAGE=ghcr.io/nasiriubat/easyshare
EASYSHARE_VERSION=0.2.0        # the release you want
```

and start it without building:

```sh
docker compose -f compose.prod.yaml pull
docker compose -f compose.prod.yaml up -d --no-build
```

Name a version rather than `latest`, so that you choose when the server changes. The
Word converter (`--profile docx`) is not published and is still built on the server.

## Trying the production setup on your own machine first

You can run the same stack locally: any name ending in `.localhost` points at your own
machine, and Caddy issues its own certificate for it (your browser will warn about it).
Set `EASYSHARE_APP_URL=https://app.localhost` and
`EASYSHARE_CONTENT_URL=https://content.localhost` in `.env` and start it as above.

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
