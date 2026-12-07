#!/bin/sh
# Easy Share container entrypoint.
#   setup    create secret keys if .env has none, migrate the database, create the first admin from .env
#   web      trusted application (admin UI, recipient gate) on :8000
#   content  isolated content origin on :8001
#   worker   passes Word documents to the converter (only with --profile docx)
#   anything else is run as a command, e.g. `easyshare user create-owner`
set -eu

case "${1:-web}" in
  setup)
    chmod 700 "$EASYSHARE_DATA_DIR"
    # Keys left empty in .env are generated once and kept in the data volume.
    if [ -z "${EASYSHARE_SECRET_KEY:-}" ] || [ -z "${EASYSHARE_ENCRYPTION_KEY:-}" ] || [ -z "${EASYSHARE_CREDENTIAL_PEPPER:-}" ]; then
      easyshare keys --file "$EASYSHARE_ENV_FILE"
    fi
    easyshare migrate
    easyshare cleanup
    exec easyshare user ensure-owner
    ;;
  web)
    # No access log: one-time account links and share addresses travel in the URL path.
    exec gunicorn --bind 0.0.0.0:8000 --workers "${EASYSHARE_WEB_WORKERS:-2}" --threads 4 \
      --access-logfile /dev/null easyshare.wsgi:app
    ;;
  worker)
    exec easyshare worker
    ;;
  content)
    exec gunicorn --bind 0.0.0.0:8001 --workers "${EASYSHARE_CONTENT_WORKERS:-2}" --threads 4 \
      --access-logfile /dev/null easyshare.wsgi:content_app
    ;;
  *)
    exec "$@"
    ;;
esac
