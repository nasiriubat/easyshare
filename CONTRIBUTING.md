# Contributing

Thanks for helping. Bug reports, translations and small focused pull requests are all
welcome.

## Setup

```sh
uv sync
uv run easyshare init
uv run easyshare migrate
uv run easyshare user create-owner
uv run easyshare serve        # http://localhost:8000
uv run pytest
```

## How the code is laid out

- `easyshare/services/` holds the rules: who may do what, link states, credentials.
  Every permission check lives here so that pages and the API cannot disagree.
- `easyshare/web/` holds thin routes that call the services. `api.py` is the REST API.
- `easyshare/content.py` is the separate application that serves uploaded files.
- `easyshare/openapi.py` is the API description; a test fails if it and the routes differ.
- `easyshare/locales/*.json` are the translations.

## Checking isolation in real browsers

The pytest suite checks headers and authorization. Whether a browser really contains a
hostile page is checked separately, against a running Easy Share:

```sh
uv run --with playwright python -m playwright install chromium firefox webkit
EASYSHARE_PASSWORD='...' uv run --with playwright python tests/browser/isolation_check.py \
    --url http://localhost:8000 --email you@example.org
```

Run it after any change to `easyshare/content.py`, the viewer templates or the Content
Security Policy.

## Ground rules

- **Security rules are not negotiable to make something work.** Do not relax the sandbox
  or Content Security Policy, serve uploaded bytes from the application origin, add a
  public access path, or weaken a check to fix compatibility. Propose it in an issue.
- **Add a test with every change**, and for anything touching access, a test that the
  wrong person is refused.
- **Database changes need a migration**: change `models.py`, then generate one with
  `uv run python -c "from pathlib import Path; from easyshare import migrate; migrate.upgrade(Path('data/easyshare.db')); migrate.revision(Path('data/easyshare.db'), 'what changed')"`.
  A test checks that models and migrations agree.
- **No external assets.** Pages must not load anything from a CDN.
- **Every text shown to people goes through the translation files**, in both `en.json`
  and `fi.json`. A test checks that they have the same keys.
- Never commit real credentials, mail passwords or confidential sample files.

## Translations

Copy `easyshare/locales/en.json` to a new file named with the language code (for example
`sv.json`), translate the values, and set `_name` to the language's own name. Keep the
`{placeholders}` as they are.

## Pull requests

Describe what changes for the person using Easy Share, say how you tested it, and keep one
topic per pull request.
