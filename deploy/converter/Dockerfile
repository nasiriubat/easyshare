# Document converter: turns DOCX into PDF with LibreOffice.
# It parses untrusted files, so it is kept apart from everything else: no network, no
# database, no secrets, no uploaded-file storage. It sees only a small exchange folder.
FROM debian:bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends libreoffice-writer-nogui fonts-liberation fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --home-dir /tmp converter \
    && mkdir -p /work/in /work/out && chown -R converter:converter /work

COPY convert.sh /usr/local/bin/convert-loop
RUN chmod 755 /usr/local/bin/convert-loop
USER converter
ENV HOME=/tmp
CMD ["convert-loop"]
