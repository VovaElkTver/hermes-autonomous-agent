#!/bin/bash
# Run TLA+ model checking for verification models.
# Downloads TLC v1.7.4 (checksum-pinned) if not cached.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CACHE_DIR="${HOME}/.cache/hermes-tlc"
TLC_JAR="tla2tools-1.7.4.jar"
TLC_URL="https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar"
TLC_SHA256="936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"

mkdir -p "$CACHE_DIR"

if [ ! -f "$CACHE_DIR/$TLC_JAR" ]; then
  echo "Downloading TLC v1.7.4..."
  curl --fail --location --retry 2 --proto '=https' "$TLC_URL" --output "$CACHE_DIR/$TLC_JAR"
  echo "$TLC_SHA256  $CACHE_DIR/$TLC_JAR" | sha256sum --check
fi

cd "$SCRIPT_DIR"

echo "=== TurnAdmission: fixed.cfg ==="
java -Dfile.encoding=UTF-8 -cp "$CACHE_DIR/$TLC_JAR" tlc2.TLC -config fixed.cfg TurnAdmission.tla

echo "=== TurnAdmission: high-contention.cfg ==="
java -Dfile.encoding=UTF-8 -cp "$CACHE_DIR/$TLC_JAR" tlc2.TLC -config high-contention.cfg TurnAdmission.tla

echo "=== TurnAdmission: single-session.cfg ==="
java -Dfile.encoding=UTF-8 -cp "$CACHE_DIR/$TLC_JAR" tlc2.TLC -config single-session.cfg TurnAdmission.tla

echo ""
echo "All TLA+ models passed."
