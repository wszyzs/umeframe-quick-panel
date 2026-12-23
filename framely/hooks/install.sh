#!/bin/sh
# Framely onInstall: run the vendored installer in framely mode.
set -eu
PAYLOAD_DIR=$(cd "$(dirname "$0")/.." && pwd)
sh "$PAYLOAD_DIR/install.sh" --yes --quiet --framely
