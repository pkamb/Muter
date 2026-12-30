#!/bin/bash
# Makes this Raspberry Pi a silent AirPlay speaker, so that Muter can listen. It runs in the background as
# muter-airplay. You can run this again at any time. To change the speaker's name, set name in settings.toml first.
set -euo pipefail

if [[ $# -gt 0 ]]; then
    echo "Usage: $0   To name the speaker, set name in settings.toml. To disable: code/disable-speaker.sh airplay" >&2
    exit 2
fi

ROOT=$(cd "$(dirname "$0")/.." && pwd)
NAME=$(PYTHONPATH="$ROOT/code" "$ROOT/.venv/bin/python" -c "import settings; print(settings.read().name)")
NQPTP_VERSION=1.2.9
SHAIRPORT_VERSION=5.6.3
BUILD=$HOME/muter-build

# Keep the settings of an earlier Shairport Sync.
if [[ -f /etc/shairport-sync.conf && ! -e /etc/shairport-sync.conf.before-muter ]]; then
    sudo cp /etc/shairport-sync.conf /etc/shairport-sync.conf.before-muter
fi

sudo apt-get update
sudo apt-get install -y --no-remove --no-install-recommends build-essential git autoconf automake libtool \
    pkg-config libpopt-dev libconfig-dev avahi-daemon libavahi-client-dev libssl-dev libplist-dev \
    libsodium-dev uuid-dev libgcrypt-dev xxd libplist-utils libavutil-dev libavcodec-dev \
    libavformat-dev

# Bookworm has systemd.pc in systemd. Trixie has it in systemd-dev.
if ! pkg-config --exists systemd; then
    sudo apt-get install -y --no-remove --no-install-recommends systemd-dev
fi

# build <repo> <version> <configure options...>
build() {
    local repo=$1 version=$2
    shift 2
    git clone --quiet --depth 1 --branch "$version" "https://github.com/mikebrady/$repo.git" "$work/$repo"
    cd "$work/$repo"
    autoreconf -fi
    ./configure "$@"
    make -j2
    sudo make install
}

mkdir -p "$BUILD"
work=$(mktemp -d "$BUILD/build.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
if [[ "$(nqptp -V 2>/dev/null)" != *"$NQPTP_VERSION"* ]]; then
    build nqptp "$NQPTP_VERSION" --with-systemd-startup
fi
# --with-metadata passes on what the sender says besides the sound, such as pauses and titles.
SHAIRPORT_OPTIONS=(--sysconfdir=/etc --with-pipe --with-avahi --with-ssl=openssl --with-systemd-startup
    --with-airplay-2 --with-metadata)
BUILT="$BUILD/shairport-sync-options"  # the options of the last build. It's built again if they change
if [[ "$(shairport-sync -V 2>/dev/null)" != "$SHAIRPORT_VERSION"* ||
      "$(cat "$BUILT" 2>/dev/null)" != "${SHAIRPORT_OPTIONS[*]}" ]]; then
    build shairport-sync "$SHAIRPORT_VERSION" "${SHAIRPORT_OPTIONS[@]}"
    echo "${SHAIRPORT_OPTIONS[*]}" >"$BUILT"
fi

# Always use full volume, so that the AirPlay volume can't affect what Muter hears.
sudo tee /etc/shairport-sync.conf >/dev/null <<EOF
general = {
    name = "$NAME";
    output_backend = "pipe";
    ignore_volume_control = "yes";
};
pipe = {
    name = "/run/muter-airplay/audio";
    output_rate = 48000;
    output_format = "S16_LE";
    output_channels = 2;
};
metadata = {
    enabled = "yes";
    include_cover_art = "no";
    pipe_name = "/run/muter-airplay/metadata";
};
EOF

# Run Shairport Sync as Muter's own service.
sed 's/^Description=.*/Description=Muter: AirPlay speaker/' /usr/lib/systemd/system/shairport-sync.service |
    sudo tee /etc/systemd/system/muter-airplay.service >/dev/null
# Only the service and members of its group can reach the pipes.
sudo tee -a /etc/systemd/system/muter-airplay.service >/dev/null <<'EOF'

[Service]
RuntimeDirectory=muter-airplay
RuntimeDirectoryMode=0750
EOF
sudo usermod -aG shairport-sync "$USER"
sudo systemctl daemon-reload
sudo systemctl disable --now shairport-sync
sudo systemctl enable avahi-daemon nqptp muter-airplay
sudo systemctl restart avahi-daemon nqptp muter-airplay
sleep 3
# Check each one. For several at once, is-active succeeds if any of them runs.
systemctl is-active avahi-daemon
systemctl is-active nqptp
systemctl is-active muter-airplay
echo "Done. \"$NAME\" should now appear as an AirPlay speaker."
echo "Before running Muter, log out and back in to pick up the shairport-sync group."
