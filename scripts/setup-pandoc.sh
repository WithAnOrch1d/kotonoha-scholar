#!/usr/bin/env bash
set -Eeuo pipefail

PANDOC_VERSION="3.10.1"
PANDOC_SHA256="72948bf5784f560d5ad1876709daca27e0667f262da727bb33f77b58e52df2f5"
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TOOLS_ROOT="$PROJECT_ROOT/data/tools"
PANDOC_ROOT="$TOOLS_ROOT/pandoc-$PANDOC_VERSION"
PANDOC_BIN="$PANDOC_ROOT/bin/pandoc"
DOWNLOAD_URL="https://github.com/jgm/pandoc/releases/download/$PANDOC_VERSION/pandoc-$PANDOC_VERSION-linux-amd64.tar.gz"

if [[ "$(uname -m)" != "x86_64" ]]; then
  echo "This bootstrap script currently supports Linux x86_64 only." >&2
  exit 1
fi

if [[ -x "$PANDOC_BIN" ]] && "$PANDOC_BIN" --version | grep -m 1 -Fq "$PANDOC_VERSION"; then
  echo "Pandoc $PANDOC_VERSION is already installed at $PANDOC_BIN"
  exit 0
fi

temporary_archive="$(mktemp --suffix=.tar.gz)"
cleanup() {
  rm -f "$temporary_archive"
}
trap cleanup EXIT

mkdir -p "$TOOLS_ROOT"
curl --fail --location --retry 3 --output "$temporary_archive" "$DOWNLOAD_URL"
printf '%s  %s\n' "$PANDOC_SHA256" "$temporary_archive" | sha256sum --check --status
tar --extract --gzip --file "$temporary_archive" --directory "$TOOLS_ROOT"

"$PANDOC_BIN" --version | sed -n '1p'
