# Changing the Code

_Written by an AI agent for other agents working on Muter._

Read the [rules](../AGENTS.md#rules) first. Run commands from the Muter folder.

## Coding Conventions

- Keep defaults simple. A new device, audio input, detector, or control should fit without changes to the other parts. Change shared code only when the interface can't express the capability. [test_apart.py](../tests/test_apart.py) lists allowed imports.
- Keep only what people need to run, change, and test Muter. Keep recordings, transcripts, anything made from them, research notes, and tools for one person's equipment elsewhere.

### Privacy and Content

The [privacy](../AGENTS.md#privacy) and [content](../AGENTS.md#content) rules apply to plug-ins too. Run detectors and voters locally. Controls can receive audio even when detection is off. Keep live program details out of files and logs, including `Verdict.why`.

Screen effects use the TV's own controls. In picture-in-picture mode, draw the card on Muter's input and let the TV show the original broadcast in the corner. Leave the incoming video untouched.

## How the Code Works

The detector answers "Is this an ad?" [state.py](state.py) answers "Should we hide it?" [tv.py](tv.py) mutes and restores. The detector can keep saying it's an ad while the viewer listens to the rest of a break.

| Folder | Purpose |
|---|---|
| [code/audio_input/](audio_input) | Supply one second of stereo audio at a time |
| [code/detectors/](detectors) | Decide what's an ad. The [default detector](detectors/default) combines votes |
| [code/drivers/](drivers) | Control devices, with Python or [tables](drivers/tables) |
| [code/controls/](controls) | Take the viewer's commands from the terminal, a key, a switch, or a speaker |
| [code/cards/](cards) | Draw a picture to show during a break |
| [examples/](../examples) | Plug-ins to copy |
| [images/](../images) | Pictures for the README |
| [tests/](../tests) | Test everything with pretend devices and generated audio |

| To change | Start here |
|---|---|
| Interfaces between parts | [parts.py](parts.py) |
| How settings choose parts | [settings.py](settings.py) and [plugins.py](plugins.py) |
| How audio and device reports reach the detector | [loop.py](loop.py) and [whats_on.py](whats_on.py) |
| When Muter turns on or off | [on_off.py](on_off.py) |
| What a viewer's command does | [commands.py](commands.py) and [state.py](state.py) |
| What happens during a break | [sound.py](sound.py), [screen.py](screen.py), and [changes.py](changes.py) |
| Commands, setup questions, and checks | [muter.py](muter.py), [wizard.py](wizard.py), and [tryout.py](tryout.py) |

### One Second of Audio

1. `Muter.follow` in [loop.py](loop.py) reads one second of audio. It keeps reading while Muter is off, so that choosing the speaker can turn it on.
2. If Muter is on, and the input and app pass their filters, `Detector.hear` gets a `Second`. [whats_on.py](whats_on.py) adds the app, title, and channel if a device knows them. Reading and detecting share a worker thread.
3. On the event loop, `State.heard` takes the verdict. `State.hide` combines it with the filters and what the viewer asked for.
4. `Muter.match` compares `State.hide` with what the TV is doing, and changes it if they differ. It checks `only_input` again before muting. If the detector stalls, its verdict expires after 5 seconds, or 10 while a stream restarts. If the input or app changes, or Muter is turned on or off, it discards any verdict still on its way.

### Muting and Restoring

`TV.sound` picks one device with the `sound` job, and skips any that says it's playing something else. It prefers separate mute and unmute, then a toggle it can read, then setting a readable volume to zero, then a blind toggle. Ties go to the first in the settings.

A break is a stack of changes. Each saves the starting value if it can. Muter makes sound changes first, and undoes the last one first, unless the viewer steps in, when sound comes first. A failed change can be retried without repeating the others.

`changed.json` lets Muter finish after a crash. It matches a device by `device_id`, which comes from its settings unless you set one, and by its driver. A blind toggle isn't replayed, since that could mute the TV.

### Finding Ads

Each second, the [voters](detectors/default/voters.py) see the same `Evidence`, and each votes for ads, for the program, or not at all. All votes count equally, and a tie changes nothing. A voter can name others in `stands_in_for`, to leave out their votes for that second. `./muter list voter` shows them all. `./muter listen` uses a temporary learner and reports detector verdicts. It doesn't run the app and input filters or the automatic mute limit.

A stream restart can mean the next ad. The `stream` voter waits for three seconds of audio before voting for the program.

A [short gap](detectors/default/silences.py) in the sound often starts a break. After 65 seconds without one, the `clock` voter votes for the program. Separately, `State` ends an automatic break after 15 minutes. A minute of program verdicts resets that limit.

The [learner](detectors/default/learner.py) compares each second with averages of likely ads (short stretches between gaps) and likely programs (the middle of long stretches). Those guesses can be wrong. It keeps up to 30 groups of similar programs, and one average for all ads. Titles and channels help it pick a group, and stay in memory. When Muter starts or is turned on, or the app changes, it doesn't assume the last program is still on. `effort = "low"` skips voices.

## Add a Device or Another Part

Try `./muter list` with the brand and model first. If nothing fits, copy the closest of these.

| What you need | Start here | Turn it on in |
|---|---|---|
| Device with serial or TCP commands | [Device table](#device-tables) | `[[device]]` |
| Device with another protocol | [example_driver.py](../examples/example_driver.py) | `[[device]]` |
| App, title, or channel | [example_program.py](../examples/example_program.py) | `[[device]]` with `jobs = ["program"]` |
| Audio input | [example_audio_input.py](../examples/example_audio_input.py) | `[audio_input]` |
| Another signal for finding ads | [show_memory.py](detectors/default/show_memory.py), a voter | `extra_voters` under `[detector]` |
| Another way of finding ads | [example_detector.py](../examples/example_detector.py) | `kind` under `[detector]` |
| Button or switch for Muter | [example_control.py](../examples/example_control.py) | `[[control]]` |
| Picture to show during ads | [example_card.py](../examples/example_card.py) | `[card]`, with `show = "muter"` under `[screen]` |

Put your own in `~/.config/muter/plugins/`, so that updates don't touch them, with device tables in its `tables/` folder. [plugins.py](plugins.py) lists other places. Use a new `kind`, since a repeated one replaces the original. Only use code you trust: even `list` and `plan` run it. `./muter plugins` shows what loaded, and any errors. Restart Muter after a change.

To try the examples without equipment, save this as `~/muter-draft.toml`.

```toml
[audio_input]
kind = "line"
card = "USB"

[detector]
kind = "example-loud"

[[device]]
kind = "example-tv"
```

```bash
MUTER_PLUGINS="$PWD/examples" MUTER_SETTINGS="$HOME/muter-draft.toml" ./muter plan
```

### Device Tables

A table describes a device that takes short commands. Copy a similar [built-in table](drivers/tables), or [the example](../examples/tables/example-serial-tv.toml), to `~/.config/muter/plugins/tables/my-tv.toml`. The file's name is its `kind`. Check each command against the manual for that model.

| Connection | In the table, under `[link]` | In `settings.toml`, under `[[device]]` |
|---|---|---|
| Serial | `kind = "serial"`, and the baud rate and other serial settings | `port`, the adapter's path from `ls /dev/serial/by-id` |
| TCP | `kind = "network"` and the `port` number | `host`, the device's address |

1. Set `name` and `maker` at the top, `role = "audio"` if it isn't a TV, and `match` or `models`, which `list` and `setup` go by. Under `[format]`, say how commands and replies begin and end.
2. Under `[commands]`, give `mute_on` and `mute_off`, or `mute_toggle` if there's only one.
3. Under `[queries]`, add `mute` if the device can report it. A query's `reply` needs one group around the value.
4. A table can hold only an `input` query, for a TV that needs just `only_input`.
5. Set `status` to `documented` for commands from the manufacturer's manual or `reported` if another project uses them on this model. Keep unverified tables at `guessed`. Even `plan` rejects them.
6. Run `./muter list my-tv`, select `kind = "my-tv"` in the settings, and run `./muter plan` before the [real test](../SETUP.md#testing-your-setup). `./muter send NAME` sends a named command or input to the first device and doesn't undo it. Use `./muter send --raw COMMAND` only for a command you've verified in the device manual.

`KEYS` in [table.py](drivers/table.py) explains every field. [denon.toml](drivers/tables/denon.toml) is a good example of replies.

### Python Parts

Subclass the class in [parts.py](parts.py), or `Card` in [screen.py](screen.py). Set `kind` and a one-line `about`, and explain setup at the top of the file, which is what `list KIND` shows.

- **Settings:** the arguments of `__init__` are the settings. Raise `ValueError` for a bad one, and say what to fix.
- **Device access.** Keep imports and `__init__` free of device access. Even `list` imports plug-ins, and `plan` constructs the selected parts.
- **Packages:** list them in `requires`, and import them inside the methods that use them.
- **Drivers:** set `role`, `brands`, and `match`, which `list` and `setup` go by. Say what the device can do in `abilities`. Muter chooses the device, and puts things back. Raise `OSError` if nothing reached the device, or `Uncertain` if it might have. Retrying an unanswered toggle can undo a mute. For `only_input`, add `get_input()`, and return an empty string if the input is unknown.
- **Voters:** `vote(evidence)` returns `Verdict(True)` for ads, `Verdict(False)` for the program, or `None`. On `vote(None)`, forget recent history.
- **Detectors:** `hear(second)` returns a `Verdict` for every second, and `ad=True` for the whole break. On `hear(None)`, forget recent history, and return `Verdict(False)`. On `turned_on()`, don't assume the last program is still on. Muter passes `data_dir` for averages only.

To add one to Muter itself, put tables in `code/drivers/tables/`, and Python parts in their folder with a line in `BUILT_IN` in [plugins.py](plugins.py).

## Tests

Use generated audio and [pretend devices](../tests/pretend.py). Run the tests before each commit. Set `status` to `tested` only after verifying a driver or table on real equipment. Record the model and firmware in `tested`.

```bash
.venv/bin/python -m unittest tests/test_tv.py    # One file
.venv/bin/python -m unittest                     # All of them
```
