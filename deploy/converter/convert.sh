#!/bin/sh
# Watches /work/in for <key>.docx, writes /work/out/<key>.pdf or /work/out/<key>.failed.
# Each file gets a fresh LibreOffice profile and a hard time limit.
set -u
mkdir -p /work/in /work/out
while true; do
  for file in /work/in/*.docx; do
    [ -e "$file" ] || continue
    key=$(basename "$file" .docx)
    case "$key" in
      *[!0-9a-f]*|"") rm -f "$file"; continue ;;   # only names the application generates
    esac
    rm -rf /tmp/profile /tmp/out
    mkdir -p /tmp/out
    timeout -k 5 "${CONVERT_TIMEOUT:-90}" soffice "-env:UserInstallation=file:///tmp/profile" \
      --headless --norestore --nolockcheck --nodefault --nofirststartwizard \
      --convert-to pdf --outdir /tmp/out "$file" >/dev/null 2>&1
    if [ -s "/tmp/out/$key.pdf" ]; then
      cp "/tmp/out/$key.pdf" "/work/out/$key.pdf.part" && mv "/work/out/$key.pdf.part" "/work/out/$key.pdf"
    else
      : > "/work/out/$key.failed"
    fi
    rm -f "$file"
    rm -rf /tmp/profile /tmp/out
  done
  sleep 1
done
