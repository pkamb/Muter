# Muter

Muter is an application for the Raspberry Pi that automatically mutes your TV during commercials.

Muter listens to your television's live audio for ads. When it detects the sound of a commercial, it mutes your TV. When it detects that the program has returned, it unmutes.

<p align="center">
  <img src="images/picture-in-picture.png" alt="Muter's screen says 'We'll be right back' while an advertisement is shown in picture-in-picture mode in the corner.">
  <br>
  <sub>Screenshot of Muter using the TV's picture-in-picture mode to shrink <a href="https://commons.wikimedia.org/wiki/File:1928_Kalamazoo_Range.jpg">the muted commercial</a> into a corner.</sub>
</p>

Depending on your TV, Muter can shrink or hide the video while muted using the TV's built-in features. Muter can also automatically switch TV inputs during commercials.

Muter was designed primarily for live sports, including football, baseball, and basketball. It can also mute ads from cable news networks, ad-supported streaming apps, and live TV broadcasts via cable, satellite, or over-the-air antenna.

## Supported TVs and devices

Muter is designed to work with __any__ TV, cable box, satellite service, streaming app, or antenna broadcast.

Muter needs to be able to hear what's playing, even when the speakers are muted. And it needs a way to send commands to your TV or sound system. Various options exist for each of these requirements.

Muter works on top of Apple TV, tvOS, Google TV, Android TV, Roku, Fire TV, Tizen, and webOS. It doesn't modify the operating system, the apps, or the video stream. There's nothing to install on your TV or streaming device.

## How does it work?

Commercial breaks often begin with a brief moment of silence. Muter looks for these gaps, along with other audio characteristics such as changes to music and speech.

Muter learns what the program you're watching sounds like and listens for its return. For example, during a football game, the voices of the announcers and the sound of the crowd help distinguish the game from commercials.

For any given second of audio, several detection algorithms vote on whether a commercial is playing. You can [contribute your own detection algorithm](code/AGENTS.md#add-a-device-or-another-part) to improve the analysis.

## Limitations

This initial release of Muter is a proof of concept. It works well; I've used it when watching football for the month before release. On my setup it reliably mutes the TV, often before I hear any sound at all from the ad. It then unmutes when the game comes back on.

However, Muter is currently only tested with my particular TV and sound system. Your setup and hardware will require tweaks and adjustments. You'll need to determine which features your TV supports, how Muter will get the audio stream, and how it will send commands back to the TV. Getting Muter working in your setup is a __project__.

The ad detection isn't perfect. Some commercials will slip through. Occasionally Muter will mute part of the game, or take a few seconds to turn the sound back on. You may still need to pick up your remote control.

## Privacy

Muter never records or saves audio or video. Muter listens to the TV's own audio stream, __not__ a microphone that could pick up conversations in the room. Muter does not analyze video at all, and does not need a camera or microphone to detect ads.

To improve ad detection, Muter [keeps averages of what programs and ads sound like](SETUP.md#what-muter-keeps). This includes averages of the voices on TV. These files can't be played back and stay on your Raspberry Pi. You can delete them at any time.

If your TV or streaming device reports the app, channel, or title of what's playing, Muter may use this metadata alongside the audio to help detect ads. This information is not saved, and Muter forgets it when it restarts.

Muter runs locally. There's no account, no cloud service, and no tracking.

## Setup

Read the [setup guide](SETUP.md) before buying any cables or adapters. You can [install Muter yourself](SETUP.md#installing-muter). You don't need an AI agent to install or run it.

### Using a coding agent

Muter was built with AI coding tools. Working alongside a coding agent was extremely helpful to quickly build the app and to debug esoteric issues with my particular TV and sound system.

I'd recommend using one if you're having trouble figuring out what your TV supports or how to hook everything up.

Clone the repo, open the Muter folder in your coding agent, and use this prompt:

> Read AGENTS.md and SETUP.md. Help me choose the simplest and best setup for my equipment and walk me through the plan. Ask one question at a time. Get my OK before installing anything, contacting devices, pairing, listening, muting, or enabling startup.

## Hardware

Muter runs on a Raspberry Pi or similar computer. In most cases you will want it physically near your TV.

You will also need other cables and hardware, depending on your setup. The [hardware guide](HARDWARE.md) lists every device and connection that Muter currently supports.

<p align="center">
  <img src="images/example_hardware.jpeg" alt="A black cable runs from a USB port on the Raspberry Pi to a serial cable and orange null modem adapter.">
  <br>
  <sub>A Raspberry Pi with a USB-to-serial cable and a null modem adapter to connect to the TV's RS-232 port.</sub>
</p>

### Audio input

Muter needs access to the TV's live audio stream, which must keep playing while the TV is muted. Some options include:

* __Audio Out__: Your TV, cable box, or receiver likely has a dedicated Audio Out port.
* __Audio extractor__: An HDCP-compliant HDMI audio extractor can supply stereo audio from a cable box or other HDMI source.
* __AirPlay__: Muter can act as an AirPlay speaker, and Apple TV devices can send audio directly to Muter. This is also an easy way to turn Muter on and off.
* __Bluetooth__: Muter can act as a Bluetooth speaker; some devices can send audio via Bluetooth.

The Raspberry Pi has no audio input of its own, so you may also need a USB audio adapter.

### TV commands

Muter communicates back to your TV or sound system to tell it to mute and unmute. A number of options exist, depending on your setup:

* __Serial cable__: Directly connect Muter to the TV's RS-232 port to send home theater commands; available on many TVs.
* __HDMI-CEC__: Send commands over an HDMI cable to a spare input. Some TVs, soundbars, and receivers support this.
* __IR blaster__: Send infrared signals using the remote control codes for your device. This will work for any TV or receiver with an infrared remote.
* __Network commands__: Some smart TVs may offer control via the local network.
* __Smart home automation__: If you have an existing home automation setup, Muter may be able to work with it to control your TV or sound system.

## Additional features

### Turning Muter on and off

You can turn Muter on and off using a remote control, a smart home switch, or by selecting Muter as an AirPlay speaker. You can also configure it to run only with particular apps or TV inputs.

### Lower volume

Rather than muting entirely, the system can lower the volume during commercials and turn the sound back up when the program returns.

### Switch inputs

Switch to a different TV input during commercials; flip back when the game returns.

Your device can even drive a display input on its own. Muter ships with the "We'll be right back" screen shown above.

### Picture-in-picture

Some TVs offer picture-in-picture mode, which shrinks the advertisement down to a small corner of the screen.

Use PiP mode to automatically display another channel or input during commercials, while still seeing a thumbnail version of the muted ad.

### Dim or turn off the screen

Many TVs offer energy saving options; Muter may be able to trigger these modes.

During commercials, turn down the TV brightness or turn off the screen entirely.

## Contributing

Most of the device configurations in this repository are untested. If you get Muter working with your particular TV or sound system, please contribute your changes back to the project. Include the model number and a description of what worked.

Improvements to the commercial detection algorithms are also welcome.

Muter is designed to support new devices and detection algorithms through [plug-ins](code/AGENTS.md#add-a-device-or-another-part). The [examples](examples/) folder is a good place to start.

## Credits

- `code/yamnet.tflite` is Google's [YAMNet](https://github.com/tensorflow/models/tree/master/research/audioset/yamnet), which recognizes sounds. [Apache License 2.0](LICENSES/Apache-2.0.txt).
- `code/voices.npz` holds weights from Resemble AI's [Resemblyzer](https://github.com/resemble-ai/Resemblyzer), which tells voices apart, converted for NumPy. [Apache License 2.0](LICENSES/Apache-2.0.txt).
- The optional speaker services use [Shairport Sync](https://github.com/mikebrady/shairport-sync) for AirPlay and [BlueALSA](https://github.com/arkq/bluez-alsa) for Bluetooth.
- The example [Kalamazoo Stove Company advertisement](https://commons.wikimedia.org/wiki/File:1928_Kalamazoo_Range.jpg) is taken from the November 1928 issue of _Country Gentleman_ magazine. The image is in the public domain.

## Legal

Muter automates the built-in functions of your TV and sound system. It performs the same actions available from the device's own remote control or from a home theater automation system. Optional features use the TV's own commands to dim the screen, switch inputs, or activate picture-in-picture mode.

Muter does not record, modify, or retransmit the incoming television broadcast or media stream. It does not intercept advertising requests, remove advertisements from the stream, or advance playback past commercial breaks.

Muter processes ordinary stereo audio supplied by your equipment. It does not capture or analyze video, decrypt protected media streams, or bypass High-bandwidth Digital Content Protection (HDCP). Any HDMI audio extractor used with Muter must be HDCP-compliant.

Muter is intended for personal use in the home. Check your content providers' terms of service for restrictions on automated audio analysis or interference with advertising. Muter should not be used in any way prohibited by those terms.

Muter is an independent open source project. It is not affiliated with or endorsed by any television manufacturer, streaming platform, or content provider.

## License

Copyright © 2026 Peter Kamb

Muter is free software under the [GNU General Public License](LICENSE.txt), version 3 or later. It is provided without warranty, to the extent permitted by applicable law.

Third-party components retain their respective licenses. See [Credits](#credits).