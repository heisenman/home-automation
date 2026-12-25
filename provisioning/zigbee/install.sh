#!/usr/bin/env bash
# Install / upgrade Zigbee2MQTT on the box that holds the dongle (ha-2). ADR-0045.
#   sudo provisioning/zigbee/install.sh <zigbee2mqtt-X.Y.Z.tar.gz>     (its .sha256 must sit beside it)
# Code -> /opt/zigbee2mqtt-X.Y.Z (root-owned), /opt/zigbee2mqtt -> it. Data + network key stay in
# instance/zigbee2mqtt (0700) and are never overwritten. Touches no other service.
set -euo pipefail
[ "$(id -u)" = 0 ] && [ $# -eq 1 ] || { sed -n 2,5p "$0"; exit 2; }
repo="$(cd "$(dirname "$0")/../.." && pwd)"
owner="$(stat -c %U "$repo")"
tgz="$(readlink -f "$1")"; name="$(basename "$tgz" .tar.gz)"
[[ "$name" =~ ^zigbee2mqtt-[0-9.]+$ ]] || { echo "ABORT: unexpected bundle name $name"; exit 1; }
(cd "$(dirname "$tgz")" && sha256sum -c "$name.tar.gz.sha256")

shopt -s nullglob
ports=(/dev/serial/by-id/usb-Itead_Sonoff_Zigbee_3.0_USB_Dongle_Plus_V2_*)
[ ${#ports[@]} -eq 1 ] || { echo "ABORT: expected exactly one ZBDongle-E, found ${#ports[@]}"; exit 1; }

[ -d "/opt/$name" ] || { tmp="$(mktemp -d /opt/.z2m-XXXXXX)"; tar xzf "$tgz" -C "$tmp"; chown -R root:root "$tmp/$name"
                         chmod -R go-w "$tmp/$name"; mv "$tmp/$name" "/opt/$name"; rmdir "$tmp"; }
ln -sfn "/opt/$name" /opt/zigbee2mqtt

data="$repo/instance/zigbee2mqtt"
install -d -o "$owner" -g "$owner" -m 0700 "$data"
if [ ! -e "$data/configuration.yaml" ]; then
  sed "s|__SERIAL_PORT__|${ports[0]}|" "$repo/config-examples/zigbee2mqtt.example.yaml" > "$data/configuration.yaml"
  chown "$owner:$owner" "$data/configuration.yaml"; chmod 0600 "$data/configuration.yaml"
fi
install -m 0644 "$repo/systemd/ha-zigbee2mqtt.service" /etc/systemd/system/ha-zigbee2mqtt.service
systemctl daemon-reload
systemctl enable ha-zigbee2mqtt
systemctl restart ha-zigbee2mqtt          # Type=notify: returns only once the coordinator + MQTT are up
systemctl is-active ha-zigbee2mqtt
