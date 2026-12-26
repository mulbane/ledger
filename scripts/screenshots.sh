#!/bin/sh
# Retake docs/screenshots from `ledger seed-demo` data, in containers only: a demo server and a
# headless Chromium sharing its network (so it opens localhost:8000), both removed afterwards. Run from the repo root at a
# release. Uses made-up data only; the demo's time zone is fixed so the days read the same.
# The leak check reads images as text too: if a short term turns up by chance in a JPEG's
# bytes, change the quality in screenshots.py by one and run this again.
set -eu
TZ_DEMO=America/Los_Angeles
OUT="$PWD/docs/screenshots"
cleanup() { docker stop ledger-demo >/dev/null 2>&1 || true; }
trap cleanup EXIT
docker run -d --rm --name ledger-demo --platform linux/amd64 -v "$PWD":/src -w /src \
  -e LEDGER_DATABASE_URL=sqlite:////tmp/demo.db -e LEDGER_TIMEZONE="$TZ_DEMO" -e LEDGER_HOST=0.0.0.0 \
  -e LEDGER_UNENTERED_DAYS=14 -e LEDGER_UNATTENDED_MINUTES=30 \
  python:3.12-slim-bookworm sh -c "pip install -q --no-cache-dir -e . >/dev/null 2>&1 && ledger migrate >/dev/null && ledger seed-demo && ledger serve" >/dev/null
docker run --rm --name ledger-shots --network container:ledger-demo --platform linux/amd64 \
  -v "$PWD/scripts":/scripts:ro -v "$OUT":/out python:3.12-slim-bookworm sh -c '
apt-get -qq update >/dev/null 2>&1 && apt-get -qq install -y --no-install-recommends fonts-roboto fonts-dejavu-core fontconfig >/dev/null 2>&1
cat > /etc/fonts/local.conf <<FC
<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "fonts.dtd"><fontconfig>
<alias binding="strong"><family>sans-serif</family><prefer><family>Roboto</family></prefer></alias>
<alias binding="strong"><family>system-ui</family><prefer><family>Roboto</family></prefer></alias>
<alias binding="strong"><family>monospace</family><prefer><family>DejaVu Sans Mono</family></prefer></alias>
</fontconfig>
FC
fc-cache -f >/dev/null
pip install -q --no-cache-dir playwright==1.49.1 tzdata >/dev/null 2>&1 && playwright install --with-deps chromium >/dev/null 2>&1
for i in $(seq 1 60); do python -c "import urllib.request; urllib.request.urlopen(\"http://localhost:8000/healthz\")" 2>/dev/null && break; sleep 2; done
python /scripts/screenshots.py /out '"$TZ_DEMO"
