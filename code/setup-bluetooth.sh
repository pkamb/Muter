#!/bin/bash
# Makes this Raspberry Pi a silent Bluetooth speaker, so that Muter can listen to a TV that plays its own speakers and
# Bluetooth at once. You can run this again at any time. To change the speaker's name, set name in settings.toml first.
set -euo pipefail

if [[ $# -gt 0 ]]; then
    echo "Usage: $0   To name the speaker, set name in settings.toml. To disable: code/disable-speaker.sh bluetooth" >&2
    exit 2
fi

ROOT=$(cd "$(dirname "$0")/.." && pwd)
NAME=$(PYTHONPATH="$ROOT/code" "$ROOT/.venv/bin/python" -c "import settings; print(settings.read().name)")
"$ROOT/.venv/bin/python" -m pip install "dbus-fast>=5,<6"

sudo apt-get update
sudo apt-get install -y --no-remove --no-install-recommends bluez bluez-alsa-utils libasound2-plugin-bluez alsa-utils rfkill

# TVs list only devices that say they're speakers. This Class means "audio, loudspeaker".
[[ -e /etc/bluetooth/main.conf.before-muter ]] ||
    sudo cp /etc/bluetooth/main.conf /etc/bluetooth/main.conf.before-muter
sudo sed -i -E 's/^#? ?Class *=.*/Class = 0x240414/' /etc/bluetooth/main.conf
grep -q '^Class = 0x240414' /etc/bluetooth/main.conf ||
    sudo sed -i 's/^\[General\]/[General]\nClass = 0x240414/' /etc/bluetooth/main.conf

# Be only a speaker, not a headset or a source of sound.
BLUEALSA=$(command -v bluealsad || command -v bluealsa)
sudo mkdir -p /etc/systemd/system/bluealsa.service.d
printf '[Service]\nExecStart=\nExecStart=%s -p a2dp-sink\n' "$BLUEALSA" |
    sudo tee /etc/systemd/system/bluealsa.service.d/muter.conf >/dev/null
sudo systemctl daemon-reload
# This service would play the TV's sound out loud, and take it from Muter.
sudo systemctl disable --now bluealsa-aplay 2>/dev/null || true

sudo rfkill unblock bluetooth
sudo systemctl enable bluetooth bluealsa
sudo systemctl restart bluetooth bluealsa
sudo usermod -aG audio,bluetooth "$USER"
sleep 2
bluetoothctl power on
bluetoothctl system-alias "$NAME"
systemctl is-active bluetooth
systemctl is-active bluealsa
echo "Done. Next, run: ./muter pair"
echo "If that says it isn't allowed, log out and back in first."
