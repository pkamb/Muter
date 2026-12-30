# Set Up Muter

_Written with assistance from an AI agent._

Before you buy anything, figure out three things.

- How will Muter hear the TV while the speakers are muted?
- How will it mute and unmute the speakers?
- When do you want it running?

If you're [using a coding agent](README.md#using-a-coding-agent), work through these questions together. If you already know how you're going to connect everything, skip to [installing Muter](#installing-muter).

## Planning your setup

### Your TV and speakers

- What's the make and model of your TV or projector?
- Is it on your network? If you keep it offline, do you want it to stay that way?
- Which speakers do you use? The TV's own speakers, a soundbar, or a receiver with separate speakers? What's the make and model?
- How do you mute the sound now? Which remote do you use? Does anyone use headphones or a hearing aid streamer at the same time?
- How do you watch live TV? Cable or satellite box, antenna, an app on the TV, or a streaming device?
- Does the box keep playing when you switch inputs?
- What else do you use the TV for? Movies, games, music? When should Muter leave the sound alone?
- Do you already have a Raspberry Pi? Which model?

### Getting audio to Muter

Look for an audio output on the TV, receiver, or box. If you can, connect headphones or speakers to that output and mute your usual speakers. **If both go quiet, Muter won't hear the program come back.**

- **Wired.** Use a USB adapter with a line or optical **input**. Select stereo PCM for digital audio. Check whether that affects your surround sound.
- **HDMI.** An HDCP-compliant audio extractor can get sound from an HDMI box. It won't hear the TV's built-in apps.
- **AirPlay.** On Apple TV, look for the option to select multiple audio outputs. You'll need to select Muter alongside your usual speakers.
- **Bluetooth.** Try Bluetooth headphones alongside the TV speakers first. Do the headphones keep playing through mute?

See [audio inputs](HARDWARE.md#audio-inputs) for other options.

### Controlling the sound

Start with the device that drives the speakers. Your TV remote might actually be muting the soundbar or receiver.

Look up the model in the [hardware guide](HARDWARE.md#ways-to-mute). Try serial or network control first. Separate mute and unmute commands are best. A single mute button can get out of sync if Muter can't tell whether the speakers are muted.

### Turning Muter on and off

A cable box might keep playing after you switch to a game console. Muter could hear a commercial and mute your game. If your TV or receiver reports the selected input, you can restrict Muter to the cable input. Otherwise turn detection off before switching away.

Start with commands or add a [button or switch](HARDWARE.md#turning-muter-on-and-off). Choosing Muter as a speaker can also turn detection on. Some TVs reconnect automatically.

## Example setups

Replace the sample addresses, inputs, and sound card with your own.

### Apple TV and TV speakers

Apple TV sends audio to the usual speakers and to Muter over AirPlay. Muter mutes the Sony TV over the network. Enable Simple IP Control on the TV. You don't need to pair Muter with Apple TV just to get audio.

```toml
[audio_input]
kind = "airplay"

[[device]]
kind = "sony"
host = "192.0.2.1"
jobs = ["sound"]
```

### Cable box and receiver

Connect the box's audio output to a USB audio input on the Raspberry Pi. The Denon receiver drives the speakers and selects the source. Here the cable box is on `SAT/CBL`. Turn on Network Control on the receiver.

```toml
[audio_input]
kind = "line"
card = "USB"

[[device]]
kind = "denon"
host = "192.0.2.2"
jobs = ["sound"]
only_input = "SAT/CBL"
```

Start detection with `./muter on`. Once you've [tested the input](#testing-your-setup), you can add `[on_off]` with `turn_on = "always"` for automatic operation on that input.

## Installing Muter

Use a Raspberry Pi 3B or newer, or the Linux computer that plays the video. Muter needs Python 3.11 or newer.

Use [Raspberry Pi Imager](https://www.raspberrypi.com/software/) to write 64-bit Raspberry Pi OS Lite to a new microSD card. Set the username, Wi-Fi, and SSH there. Trixie is recommended. Bookworm also works except with Vizio.

Connect to the Raspberry Pi as your usual user. For example, with username `pi` and hostname `muter`, run `ssh -l pi muter.local`. Run the remaining commands on the computer that will run Muter.

Clone or copy the project to `~/Muter`. Leave out any existing `.venv`. If Python's `venv` module is missing, run `sudo apt install python3-venv`.

```bash
cd ~/Muter
./muter install
```

This creates `.venv` and installs the core Python packages. AirPlay and Bluetooth are separate. For a USB audio input, run `arecord -l` to find the card. If the command is missing, install `alsa-utils`.

### Write the settings

There are two ways to create `settings/settings.toml`.

- **Wizard.** Run `./muter setup`. It searches the network, asks questions, and writes your settings. It asks before replacing a file and keeps the old one as `settings.toml.bak`. Press Enter to defer pairing and testing.
- **By hand.** Back up any existing file. Start with an [example above](#example-setups) or copy [settings.example.toml](settings/settings.example.toml) to `settings.toml` in the same folder. Look up your model with `./muter list LG OLED65C3`, substituting your own brand and model. Then look up a suggested driver, e.g. `./muter list lg-webos`. Neither command searches the network.

Start with sound only. Give `jobs = ["sound"]` to the device that drives the speakers. If the TV selects inputs and the receiver plays the sound, put `only_input` on a separate `[[device]]` for the TV.

Run `./muter plan`. Check the audio input, mute device, activation, and filters. Install any extra package it asks for and run it again. If it reports an unfinished change, check the equipment with the remote before starting Muter.

### Optional speaker services

Skip this section unless you're using AirPlay or Bluetooth for audio or as a switch. To rename the speaker, set `name` at the top of `settings.toml` first.

- **AirPlay** — Run `code/setup-airplay.sh`. It takes several minutes and replaces the standard Shairport Sync service.
- **Bluetooth** — Run `code/setup-bluetooth.sh` on a dedicated Raspberry Pi. It changes the Bluetooth name, device class, and audio service.

The speaker starts at boot. Log out and back in for the new group membership. An existing user service may need a reboot.

## Testing your setup

Keep the remote handy. Stop any running copy first with Ctrl-C or `systemctl --user stop muter`. Use steady speech for the audio tests.

1. **Pair.** Run `./muter pair` if needed. Enter any codes or passwords locally.
2. **Check.** Run `./muter check` and watch for a prompt on the TV. Resolve any device errors while the equipment is on. With `only_input`, check the intended input, another input, and standby. Expect `matched`, `waiting`, and `waiting`. The check prints the reported input name. Correct `only_input` if it differs. If the check switches inputs or gives unreliable results, use [manual control](#manual-control).
3. **Listen.** Select both Muter and the usual speakers if using AirPlay. Run `./muter listen`. The levels should follow the program. Stop with Ctrl-C. This test ignores app and input restrictions.
4. **Try a break.** Start unmuted. Run `./muter try 15`. It checks `only_input` and ignores app filters. The speakers should go quiet and come back. Muter should report that it still heard audio. If the sound stays muted, use the remote first.
5. **Run it.** Start `./muter`. Leave it running. Open another terminal on the same computer and run `cd ~/Muter`. For manual activation, run `./muter on`. Check `./muter status` on a source you want muted and one you want left alone.

### Manual control

If you can't rely on the reported input, remove `only_input` and any AirPlay or Bluetooth `[[control]]`. Set this in `settings.toml`, editing the section if it already exists.

```toml
[on_off]
turn_on = "control"
```

Run `./muter off` before switching away from a box that keeps playing. Check that the sound is back.

### Only in some apps

Give the device running the apps the `program` job. If one TV does both jobs, use `jobs = ["sound", "program"]`. For a separate Apple TV, you could add this to the first example.

```toml
[[device]]
kind = "apple-tv"
host = "192.0.2.3"
jobs = ["program"]

[apps]
include = ["YouTube TV", "MLB"]
```

Stop Muter, run `./muter plan`, pair the new device, and restart. Check app names with `./muter status` while detection is on. With `include`, detection waits for a known match. With `exclude`, detection can run when the app is unknown. Fill in at most one list.

## Everyday use

Run these from a second terminal in `~/Muter`.

| Command | What it does |
|---|---|
| `./muter status` | Shows whether detection is on and what's playing if known |
| `./muter show` | Restores sound and picture for the rest of this break |
| `./muter hide` | Applies the break settings until `show` or `off`. Ignores app filters and respects `only_input` |
| `./muter on`, `./muter off` | Enables or disables detection. Off restores the equipment and leaves the audio input open |
| `./muter set sound=mute` | Changes a setting until Muter restarts |

If Muter can tell you unmuted with the remote, it leaves that break alone. If the device only toggles mute without reporting its state, use `./muter show` instead. Automatic muting stops after 15 minutes. After two hours without audio, detection returns to its startup setting. `off_when_quiet` changes that timeout.

Ctrl-C stops Muter and tries to restore the sound and picture. Restart after editing the settings.

## Starting automatically

Test first, then stop Muter. The service expects the project in `~/Muter`.

```bash
mkdir -p ~/.config/systemd/user
cp code/muter.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now muter
sudo loginctl enable-linger "$USER"
```

For a different settings file, add `Environment=MUTER_SETTINGS=/absolute/path/to/settings.toml` under `[Service]` in the installed copy before `daemon-reload`.

| Task | Command |
|---|---|
| Watch the log | `journalctl --user-unit muter -f` |
| Restart after changing settings | `systemctl --user restart muter` |
| Stop before testing | `systemctl --user stop muter` |
| Stop and disable startup | `systemctl --user disable --now muter` |
| Disable a speaker after stopping Muter | `code/disable-speaker.sh airplay` or `code/disable-speaker.sh bluetooth` |

Disabling a speaker leaves its packages, pairings, groups, and configuration in place.

## Updating Muter

Stop Muter with Ctrl-C or `systemctl --user stop muter`. Then run these commands.

```bash
cd ~/Muter
git pull --ff-only
./muter install
./muter plan
```

Fix any settings error that `plan` reports, then start Muter again. `./muter version` shows which version you have.

If you copied the project without Git, copy the new files over the old ones instead of running `git pull`. Updating keeps your `settings/` folder.

## Troubleshooting

| Problem | What to check |
|---|---|
| Muter runs but does nothing | `./muter status`, then `./muter plan`. Check activation and app or input restrictions. |
| No audio | Check the cable, card, and stereo PCM setting. Run `./muter list line` or substitute your audio input. |
| The speakers stay on | Check the sound device in `./muter plan`. Run `./muter check` and verify the device's control settings. |
| Muter loses audio when muted | Try another output. With volume feedback, `sound = "lower"` may also work. Repeat `./muter try 15`. |
| The sound stays muted | Use the remote first. Check the log for failed commands or a mute toggle without feedback. |
| Muter mutes movies or games | Check the selected input and app filters, or use manual control. |

## What Muter keeps

Muter saves no audio or viewing history. Keep `settings/` private. If you set `MUTER_SETTINGS`, these files go beside that file instead.

| File | Contents |
|---|---|
| `learned.npz`, `learned-voices.npz` | Averages of what programs and ads sound like, including voices. They can't be played back and have no titles or channels |
| `keys.json` | Pairing keys. Some devices have their own file, such as `apple-tv.json` |
| `bluetooth.address` | The paired TV's address, if used |
| `changed.json` | Changes Muter still needs to undo |

To clear what Muter learned, stop it and delete both `learned` files.
