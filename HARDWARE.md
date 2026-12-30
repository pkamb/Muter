# Hardware

_Written by an AI agent, for people and agents planning a setup._

Muter needs one audio input and one device that mutes. Everything else is optional.

See [SETUP.md](SETUP.md) for installation and testing. Run commands from the Muter folder.

`./muter list` shows every part. Add a brand and model, such as `./muter list LG OLED65C3`, to see what fits. `./muter list KIND` explains how to set one up. Before Muter is installed, search `code/audio_input/`, `code/drivers/`, and `code/controls/` instead. The same notes are at the top of each file.

Few drivers have been tested on real equipment. `list` marks each one as tested, documented (from the maker's own documents), reported (by other projects), guessed, or untested. Guessed commands are for reference only. Setup skips them and Muter refuses to run them.

## Audio Inputs

Take the sound straight from the equipment, never through a microphone. The input must keep playing while the speakers are muted. Some TVs silence every output at once, so check that before buying anything.

A wired setup needs neither AirPlay nor Bluetooth. Install a speaker service only if you choose it for audio or as an [on/off switch](#turning-muter-on-and-off).

| What you watch | How Muter gets audio | `[audio_input]` kind |
|---|---|---|
| Apple TV | Choose Muter alongside the usual speakers | `airplay` |
| TV apps or antenna | TV optical output into a USB audio input, split if a soundbar shares it | `line` |
| Roku, Fire TV, or another streaming box | TV optical output, or an HDCP-compliant HDMI audio extractor before the TV or receiver, into a USB audio input | `line` |
| Cable or satellite | Box audio output, or an HDCP-compliant HDMI audio extractor before the TV or receiver, into a USB audio input | `line` |
| Several sources on a receiver | Record output into a USB audio input, if it carries the selected source | `line` |
| TV that plays its speakers and Bluetooth together | Test first with Bluetooth headphones. They should keep playing during mute | `bluetooth` |
| Video on a Linux computer | Run Muter there, and monitor the player's output | `pipewire` |

- **`line`** on a Raspberry Pi needs a USB adapter with an optical or line **input**. An output-only DAC won't work. Select **stereo PCM** for digital feeds, including HDMI extractors. Muter can't use Dolby or DTS. Check whether switching to stereo affects surround sound. Set `card` to the wired input from `arecord -l`, even if there is only one.
- **`airplay`:** Runs a silent AirPlay speaker on the Raspberry Pi. The Apple TV driver isn't needed for this.
- **`bluetooth`:** Takes over Bluetooth on the Raspberry Pi.
- **`pipewire`:** Find the output's name with `wpctl status -n`.

## Ways to Mute

Control the device that drives the speakers. If that's a soundbar or receiver, try muting it directly.

| Method, best first | What it needs | Feedback |
|---|---|---|
| Serial (RS-232) | USB serial adapter and the right cable. Some devices need null-modem | Usually |
| Network | Device and Raspberry Pi on the same network. Some people [keep their TV offline](#tvs-kept-off-the-network) | Usually |
| HDMI-CEC | HDMI cable from the Raspberry Pi to a spare input | Some soundbars and receivers |
| Infrared | Blaster or LED aimed at the device | None |

Prefer separate mute and unmute commands, then a toggle the device reports. A **blind toggle** gets out of step if a command is missed or someone presses mute on the remote, so start unmuted, and use `./muter show` during a break instead of the remote.

### TVs Kept Off the Network

You can keep the TV offline and still control it.

- **Fully offline:** use serial, HDMI-CEC, or infrared. A soundbar or receiver that makes the sound can still use the network. The TV can't report its app, so you may need a button to turn Muter on and off.
- **Local only:** you can let the TV join the network and block its internet access in the router. Muter's drivers talk straight to the device, not through the maker's cloud, so this should work, but it's untested. The TV needs a fixed address that the Raspberry Pi can reach, and a guest network usually blocks that. The TV's own apps will stop working.

AirPlay audio isn't affected, since it comes from Apple TV. Apple TV and the Raspberry Pi still need the network.

### TVs over the Network

A TV with Roku or Google TV built in uses that driver, whatever its brand.

| Kind | TVs | Mute | Also reports |
|---|---|---|---|
| `lg-webos` | LG, 2014 on | Separate, with feedback | App, input |
| `lg-netcast` | LG, 2012 and 2013 | Toggle, with feedback | |
| `samsung` | Samsung, 2016 on | Separate with UPnP. Blind toggle only with `blind = true` | |
| `samsung-legacy` | Samsung, 2010 to 2013 | Same as `samsung` | |
| `sony` | Sony BRAVIA, 2013 on | Separate, with feedback | Input |
| `vizio` | Vizio SmartCast, 2016 on. Needs Raspberry Pi OS Trixie | Separate, with feedback | App, input |
| `google-tv` | Google TV and Android TV, including many from Sony, TCL, Hisense, and Philips | Toggle with feedback. Lowering requires `cast = true` | App |
| `roku` | Roku TVs. Players only report the app | Toggle with feedback. Older TVs may need `blind = true` | App, input |
| `philips` | Philips JointSpace, 2009 on | Separate, with feedback | Input |
| `panasonic` | Panasonic VIERA, 2011 on | Separate, with feedback | |
| `pjlink` | Most projectors | Separate, with feedback. Can also black out the picture | Input |
| `upnp` | Any TV, receiver, or speaker with a UPnP volume service | Separate, with feedback | |

### Soundbars, Speakers, and Receivers over the Network

All of these have separate mute and unmute, with feedback, except `bose-soundtouch`, which is a toggle with feedback.

| Kind | Devices |
|---|---|
| `sonos` | Sonos soundbars and speakers |
| `samsung-soundbar`, `lg-soundbar`, `sony-audio` | Samsung from 2024 on, LG with Wi-Fi, and Sony soundbars and receivers with network control |
| `bose-soundtouch`, `ambeo`, `devialet`, `bang-olufsen`, `kef` | Bose SoundTouch (not the Smart Soundbars), Sennheiser AMBEO, Devialet, Bang & Olufsen, and KEF |
| `denon`, `heos` | Denon and Marantz receivers, and their HEOS soundbars and speakers |
| `yamaha`, `yamaha-ynca` | Yamaha MusicCast, and older receivers (2010 to 2017) |
| `onkyo`, `pioneer-avr` | Onkyo, Integra, and newer Pioneer receivers, and Pioneer from 2008 to 2015 |
| `cast` | Google Cast speakers and soundbars, such as Nest |
| `bluos`, `linkplay`, `cambridge` | Bluesound and NAD players, WiiM and other LinkPlay speakers, and Cambridge Audio StreamMagic |
| `anthem`, `arcam-450`, `arcam-hda`, `hegel`, `jbl-ma`, `nad`, `rotel`, `rotel-early`, `russound`, `stormaudio` | Receivers, processors, and amplifiers from those makers. `arcam-hda` also covers Lexicon and JBL Synthesis |

### Serial (RS-232)

RS-232 is a wired connection that sends short commands, such as mute and unmute, straight to the device. Many TVs and receivers have it for home theater installers. It doesn't use the network, so it also works with a TV that's kept offline.

- **Adapter:** Raspberry Pi needs a USB to RS-232 adapter. A TTL serial adapter won't work, since it uses different voltages.
- **Port:** usually a 9-pin connector, but some look like a headphone jack. It may be labeled RS-232C, EX-LINK, CONTROL, or SERVICE.
- **Cable:** a null-modem cable might be needed. It swaps the send and receive wires, while a straight cable doesn't. Which one is right depends on the device, and with the wrong one, it won't answer. If that happens, try with and without a null-modem adapter.

`list KIND` gives the cable, port, and any setting to turn on first. These have separate mute and unmute unless noted.

| Maker | Kinds |
|---|---|
| LG | `lg-serial` (2007 on), `lg-serial-2006` |
| Samsung | `samsung-exlink` (2011 on, toggle with feedback) |
| Sony | `sony-pro-serial` (2013 on), `sony-serial` (2007 to 2010, no feedback) |
| Sharp | `sharp-aquos`, also over the network |
| Panasonic | `panasonic-pro`, `panasonic-pro-early` (no feedback), `panasonic-viera-serial` (Europe, guessed, disabled) |
| Pioneer | `pioneer-kuro`, `pioneer-elite-2005`, `pioneer-elite-2006`, `pioneer-cmx` (feedback only on `pioneer-kuro`) |
| Mitsubishi, NEC | `mitsubishi-dlp` (blind toggle), `nec-plasma` (no mute feedback) |
| Fujitsu, BenQ | `fujitsu-plasmavision`, `benq-mh760` |
| Receivers and amplifiers | `denon`, `onkyo-serial`, `yamaha-ynca`, `pioneer-avr`, `anthem`, `arcam-450`, `arcam-hda`, `nad`, `rotel`, `rotel-early`, `cambridge-cxa`, `adcom-gfp915` |

### HDMI-CEC

`cec` sends commands over an HDMI cable. Support varies by device, and it's untested with Muter. The Raspberry Pi still needs a separate audio input.

1. Connect the Raspberry Pi to an HDMI input, and run `sudo apt install v4l-utils`.
2. Turn on CEC on the TV. It may be called Anynet+, SimpLink, BRAVIA Sync, or VIERA Link.
3. Set `to = 0` for the TV or `to = 5` for the audio system. Muter keeps that target even when a device stops answering.

Soundbars and receivers can report mute and volume, but TVs usually can't. Some boxes switch the TV to themselves when asked for the input. CEC can't tell which app is on.

### Infrared

Use `ir` only if you have working codes for the exact model. Mute is a blind toggle with no feedback. Send through an LED wired to the Raspberry Pi, a USB blaster that Linux supports, or a network blaster (Global Cache or Tasmota). Broadlink and ESPHome work through `home-assistant`.

Set `brand` to a name in [ir-codes.toml](code/drivers/ir-codes.toml). The built-in brands are element, emerson, funai, funai-b, hisense, hitachi, insignia, jvc, lg, nec, panasonic, philips, philips-rc6, pioneer, rca, roku-tv, samsung, sanyo, sharp, sharp-newer, sony, toshiba, and vizio. Muter can't send radio (RF).

For a missing code, `./muter list ir` explains how to learn it from the remote or look it up in [irdb](https://github.com/probonopd/irdb). Keep irdb codes in your own settings. For contributions, prefer codes from the manufacturer or your own remote. Check the license before contributing codes from another database.

### Other Ways

- **`home-assistant`** controls any media player or remote that Home Assistant already controls. It can also report the app and input.
- **`apple-tv`** reports the app and title. Use `jobs = ["program"]` for this alone. The experimental `sound` job can remove the TV output and lower **every other selected output** with readable volume except Muter. Check the whole group before trying it.

## Turning Muter On and Off

| Method | Setting |
|---|---|
| Choosing Muter as a speaker | `turn_on = "speaker"`, the default for `airplay` and `bluetooth` |
| Remote key or button | `[[control]]` with `kind = "key"`: a USB remote, the TV's own remote through a FLIRC or infrared receiver, or a button wired to the Raspberry Pi |
| Switch in Apple Home or Home Assistant | `[[control]]` with `kind = "homekit"`. Google Home and Alexa work through Home Assistant |
| AirPlay or Bluetooth speaker used only as a switch | `[[control]]` with `kind = "airplay"` or `"bluetooth"`, while a cable supplies the audio |
| Command | `./muter on`, `off`, and `toggle` |
| Always on | `turn_on = "always"` |

When the speaker is the main audio input, stopping its feed pauses detection and releases an automatic mute. Muter can still be on. A separate speaker control sends `off` after more than six seconds of continued main audio without speaker audio.

Two filters limit when Muter works, but don't turn it on. With `turn_on = "always"`, they can do the whole job, and nobody has to press anything.

- **Only in some apps:** `[apps]`. A device with the `program` job must report the app: `apple-tv`, `roku`, `google-tv`, `lg-webos`, `vizio`, or `home-assistant`. AirPlay alone can't. Muter has no Fire TV driver, so use a button or switch there.
- **Only on one input:** `only_input`, for a cable box that keeps playing behind a game console. The device must report its input: `sony`, `lg-webos`, `vizio`, `roku`, `philips`, `pjlink`, `yamaha`, `onkyo`, `denon`, `cec`, `home-assistant`, and many serial drivers.

## Sound and Screen During Ads

`sound` can be `mute`, `lower` (needs volume feedback), `soften` (night or speech mode), or `keep`. `[screen]` can also dim or blank the picture, switch inputs, or show picture-in-picture or a split screen, on the few TVs that can. Set those up after muting works. [settings.example.toml](settings/settings.example.toml) explains every option.
