"""Use speaker selection to turn detection on and off while [audio_input] supplies the program audio.
For example, you can listen through a USB cable and select Muter on Apple TV to start detection.

  [[control]]
  kind = "airplay"

For Bluetooth, use kind = "bluetooth". Install the speaker service but leave [audio_input] unchanged.
If that speaker is already the main audio input, omit this control. A separate speaker control sends
off when the main audio input continues for several seconds without audio from the speaker.
"""
import asyncio
import threading

from audio_input import audible
from parts import Control

UNCHOSEN = 6  # seconds of main audio without speaker audio before sending off


class Speaker(Control):
    """If both inputs go quiet, assume a pause and leave detection on."""
    name, how = "the speaker", "choose Muter as a speaker"
    hears = None  # the AudioInput class for the speaker

    def __init__(self, **options):
        self.audio_input = self.hears(**options)
        self.chosen, self.alone = False, 0  # selected, and seconds of main audio alone
        self.tell = lambda word: None

    @classmethod
    def takes(cls):
        return cls.hears.takes()

    @classmethod
    def setup(cls, asker, settings):
        return cls.hears.setup(asker, settings)

    async def run(self, send):
        loop = asyncio.get_running_loop()
        failed = loop.create_future()
        self.tell = lambda word: loop.call_soon_threadsafe(send, word)

        def follow():
            try:
                for samples in self.audio_input.seconds():
                    if samples is not None and audible(samples):
                        self.alone = 0
                        if not self.chosen:
                            self.chosen = True
                            self.tell("on")
            except Exception as error:
                loop.call_soon_threadsafe(failed.set_exception, error)

        threading.Thread(target=follow, daemon=True).start()
        await failed

    def hear(self, samples):
        if self.chosen and audible(samples):
            self.alone += 1
            if self.alone > UNCHOSEN:
                self.chosen = False
                self.tell("off")


def control(audio_input):
    """The Control class for choosing Muter as this kind of speaker."""
    return type("Speaker", (Speaker,), {"kind": audio_input.kind, "about": f"choosing Muter {audio_input.about}",
                                        "requires": audio_input.requires, "install": audio_input.install,
                                        "hears": audio_input})
