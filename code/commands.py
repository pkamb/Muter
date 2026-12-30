"""The commands people can give Muter while it runs. Every control sends these same words: a key, the Home app, the
command line, or a plug-in.

    on, off, toggle    enable or disable detection while the audio input stays open
    show               restore sound and picture for the rest of this break
    hide               apply the configured sound and screen changes until show
    flip               hide or show, whichever Muter isn't doing: one key to correct either mistake
    status             report Muter's state, and change nothing
    set NAME=VALUE     change sound, screen, or app settings until restart, e.g. lower=50% or apps.exclude=Plex
"""
WORDS = ("on", "off", "toggle", "show", "hide", "flip", "status", "set")


def check(command):
    """Splits a command into its word and the rest. Raises ValueError, listing the commands, if there's no such
    word."""
    word, _, rest = str(command).strip().partition(" ")
    if word not in WORDS or bool(rest) != (word == "set"):
        raise ValueError(f"The commands are {', '.join(WORDS)} NAME=VALUE, not {command}")
    return word, rest


class Commands:
    """Carries out the commands."""

    def __init__(self, state, tv, reread=None):
        """`reread` reads the settings again, with these NAME=VALUEs applied."""
        self.state, self.tv, self.reread = state, tv, reread
        self.changed = []  # settings changed since Muter started

    def do(self, command, control):
        """Returns what to log, if anything changed, and what to answer. Raises ValueError with what's wrong."""
        word, rest = check(command)
        state, said = self.state, None
        if word in ("on", "off", "toggle"):
            if state.on_off.press({"on": True, "off": False, "toggle": None}[word]):
                said = state.pressed(control.name, control.sound_cue)
        elif word == "set":
            return "Settings changed until Muter restarts", self.set(rest)
        elif word != "status" and not state.on:
            raise ValueError("Muter is off, so it hides nothing: turn it on first")
        elif word != "status" and not state.at_input:
            raise ValueError("Muter is waiting for the selected input")
        elif word == "show" or word == "flip" and state.hide:
            said = state.viewer_showed(control.name)
        elif word in ("hide", "flip"):
            said = state.viewer_hid(control.name)
        answer = str(state.status(self.tv.hidden))
        if word == "status" and self.tv.progress:
            answer += f" {self.tv.progress}"
        return said, answer

    def set(self, change):
        """Update app filters now and sound and screen settings for the next break."""
        if not self.reread:
            raise ValueError("Settings can't be changed here")
        config = self.reread([*self.changed, change])
        self.tv.want(config.wanted, config.make_screen())
        self.state.include_apps, self.state.exclude_apps = config.include_apps, config.exclude_apps
        self.changed.append(change)
        return ". ".join([f"Changed {change.strip()}, until Muter restarts",
                          f"In ads, it will {self.tv.doing}, {self.state.where}", *self.tv.notes])


__all__ = ["WORDS", "Commands", "check"]
