# AGENTS.md

_Written by an AI agent for other agents working on Muter._

- **Setting up Muter for someone?** Read the [rules](#rules) and [installation workflow](#installation-workflow) below. Follow [SETUP.md](SETUP.md) with the user.
- **Changing the code or adding a device?** Read the [rules](#rules) and [code/AGENTS.md](code/AGENTS.md) before editing.

Run commands from the Muter folder. **`./muter` with no arguments starts Muter.**

## Rules

### Device Control

- Discover devices only during `setup` and `find`. While running, contact only devices in the settings.
- Get the owner's clear yes before you connect to another computer, install anything, contact equipment, pair, listen, mute, or enable startup, or change, restart, or update the Raspberry Pi.
- Never guess commands, or send service or power commands.
- Ask before you add anything that contacts more than the devices in the settings or acts by itself.
- Respect the viewer's remote whenever the device reports changes. Restore sound promptly when the program returns and undo changes on shutdown. Explain where feedback is missing.

### Privacy

Keep commercial detection local. Muter may store statistical averages of program and commercial audio to improve detection. Never save audio, program titles, channel names, individual commercial fingerprints, or identifiable viewing records. Never transmit learned data.

- Don't send audio or program details to external services or build a central database of commercial fingerprints or break times.
- Never suggest a microphone or camera, or add support for one. Muter takes the TV's own audio signal, such as over a cable or AirPlay, and never listens to the room.
- Keep settings, addresses, pairing keys, learned data, names, and email addresses out of project files and commits.
- Don't name shows, channels, or services that something was tested on in code, docs, tests, or commit messages.

### Content

Muter is intended for personal use in the home. During setup, remind the user to [check their providers' terms](README.md#legal) for restrictions on automated audio analysis or interference with advertising. Never suggest ways around those restrictions.

Muter listens to ordinary stereo audio and uses the TV or sound system's own commands to adjust volume, mute, switch inputs, or use picture-in-picture. Muter never captures or analyzes video, and never modifies the stream itself.

- Never suggest decrypting or getting around copy protection, including HDCP video and protected high-definition audio. Use audio outputs that the equipment already offers.
- Any HDMI audio extractor must be HDCP-compliant.
- Never record, share, or retransmit audio or video, or add an option to.
- Don't describe Muter as an ad blocker. Never cut, skip, or replace ads in a stream or recording, or stop an app from loading them.
- Picture-in-picture cards can show parody or vintage ads for fun. Use original artwork, public domain images, or images licensed for that use. Don't use Muter to promote products or businesses, show sponsored content, or sell ad space.
- Never get around a service's sign-in, subscription, or region limits.
- Only include third-party material in the project if it's in the public domain or licensed for redistribution under terms compatible with the [GNU GPL](LICENSE.txt), version 3 or later. Credit what's used. Use brand names only to describe compatibility or credit a source.
- Don't give legal advice, or promise that a setup is allowed.

### Documents and Commits

- README.md is the owner's. SETUP.md has the shared installation and operating instructions, HARDWARE.md lists what Muter works with, [code/AGENTS.md](code/AGENTS.md) is for changing the code, and this file has the rest. Don't repeat one in another. Put details of a single part at the top of its source file.
- Use Oxford commas and write “Raspberry Pi” in full.
- Make one small commit per change, with its docs. Don't push unless the owner says so.

## Installation workflow

1. **Ask one question at a time.** Start with [the user's setup](SETUP.md#your-tv-and-speakers). Find out what they watch, what drives the speakers, and when they want detection off. Respect any preference to keep equipment offline.
2. **Check the exact models.** Use [HARDWARE.md](HARDWARE.md) and the manufacturer's manuals. Before installation, look up driver notes in `code/drivers/`. Distinguish tested features from documented or reported ones. Never use guessed commands.
3. **Propose a plan.** Explain the audio connection, how you'll mute and restore the speakers, and what starts and stops detection. Account for a box that keeps playing, other inputs, and anyone using headphones. Prefer existing equipment. If a purchase is needed, give the user a short shopping list and let them decide. Wait for agreement on the plan.
4. **Install and configure.** Follow [Installing Muter](SETUP.md#installing-muter). Get a clear yes before each step that installs software or uses equipment. Prefer a small `settings/settings.toml` for a known setup. Back up existing settings. Run `./muter plan` before pairing or testing. Install a speaker service only if the user wants that input or control and understands the system changes.
5. **Test with the user.** Follow [Testing your setup](SETUP.md#testing-your-setup). Say which speakers or screen will change and for how long. Use an agreed source. Have the user confirm both mute and restore, then check that audio reached Muter throughout the break. Verify input and app restrictions separately.
6. **Leave the user in control.** Explain what worked, what remains untested, and how to [use and stop Muter](SETUP.md#everyday-use). Offer startup only after testing. Show how to undo any [startup or speaker service](SETUP.md#starting-automatically) you enabled.

Run interactive commands in a terminal on the target computer, or have the user run them. Keep codes, passwords, tokens, addresses, and live program details out of chat. Never ask the user to paste a complete settings file, status report, or log.

### Command scope

| Command | What it accesses |
|---|---|
| `help`, `version`, `list`, `plan`, `plugins` | Local files and plug-ins. Use only trusted plug-ins |
| `install` | Python packages for the local virtual environment |
| `find`, `setup` | Searches the network. HDMI-CEC polling is optional. Setup can also offer pairing and a test break |
| `pair`, `check`, `try`, `send`, or no command | Configured equipment. `try` ignores app filters. `send` has no automatic restore |
| `listen` | Audio input or a WAV file. Ignores app and input filters |
| `key`, `card` | Local input devices or display |
| `status`, `on`, `off`, `show`, `hide`, `toggle`, `flip`, `set` | The running copy of Muter. Commands can change the equipment |
