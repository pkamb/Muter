#!/bin/bash
# Turns off a speaker that setup-airplay.sh or setup-bluetooth.sh made. Run that script again to bring it back.
# It leaves pairing data, other Bluetooth devices, and shared network services alone.
set -euo pipefail

case "$*" in
    airplay)
        service=muter-airplay
        marker=/etc/systemd/system/muter-airplay.service
        expected='Description=Muter: AirPlay speaker'
        ;;
    bluetooth)
        service=bluealsa
        marker=/etc/systemd/system/bluealsa.service.d/muter.conf
        expected=' -p a2dp-sink'
        ;;
    *)
        echo "Usage: $0 airplay|bluetooth" >&2
        exit 2
        ;;
esac

if ! grep -Fsq -- "$expected" "$marker"; then
    echo "Couldn't verify Muter's $1 installation in $marker. Left $service alone." >&2
    exit 1
fi

sudo systemctl disable --now "$service"
echo "Disabled the Muter $1 speaker, including at boot. Installed packages and pairings were kept."
