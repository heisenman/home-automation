#!/usr/bin/env bash
# Build an offline Zigbee2MQTT bundle on .210 (internet) for ha-2 (none). ADR-0045.
#   provisioning/zigbee/build_bundle.sh <workdir>      -> <workdir>/zigbee2mqtt-<version>.tar.gz + .sha256
# Both boxes must be the same arch and Node major. The version is pinned by tag AND commit.
set -euo pipefail
VERSION=2.14.4
COMMIT=11eb3b11ecf942e1668ffefa250dc039734e30c6
[ $# -eq 1 ] || { sed -n 2,4p "$0"; exit 2; }
work="$(mkdir -p "$1" && cd "$1" && pwd)"
src="$work/zigbee2mqtt-$VERSION"
[ ! -e "$src" ] || { echo "ABORT: $src exists; use a fresh workdir"; exit 1; }
export COREPACK_HOME="$work/corepack" COREPACK_ENABLE_DOWNLOAD_PROMPT=0 CI=true
git -c advice.detachedHead=false clone -q --depth 1 --branch "$VERSION" https://github.com/Koenkk/zigbee2mqtt.git "$src"
cd "$src"
[ "$(git rev-parse HEAD)" = "$COMMIT" ] || { echo "ABORT: tag $VERSION is not the pinned commit"; exit 1; }
corepack pnpm install --frozen-lockfile --store-dir "$work/store"
corepack pnpm run build
rm -rf node_modules                       # then runtime dependencies only
corepack pnpm install --frozen-lockfile --prod --store-dir "$work/store"
rm -rf .git .github test docker images data   # no .git: index.js then never tries to rebuild (needs internet)
test -s dist/.hash
node -e 'require("zigbee-herdsman");require("zigbee-herdsman-converters")'   # runtime deps load after the prune
cd "$work"
tar czf "zigbee2mqtt-$VERSION.tar.gz" --owner=0 --group=0 "zigbee2mqtt-$VERSION"
sha256sum "zigbee2mqtt-$VERSION.tar.gz" > "zigbee2mqtt-$VERSION.tar.gz.sha256"
ls -lh "$work/zigbee2mqtt-$VERSION.tar.gz"
