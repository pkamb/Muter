"""Merge optional Program reports in settings order. Each source fills gaps in earlier reports.
For example, a player may supply the app while an audio input supplies the title.
State uses the app for filtering. A detector can use every field as a hint, such as when a new show begins.
"""
import asyncio

from parts import POLL, Program

ANSWER = 3  # seconds a device may take to say what's on


class WhatsOn:
    def __init__(self, devices, audio_input=None, changed=None):
        """Read drivers with the "program" job in settings order. The audio input fills missing fields."""
        self.devices = [device for device in devices if "program" in device.jobs]
        self.audio_input, self.changed = audio_input, changed
        self.said = {}  # device -> the Program it last gave
        for device in self.devices:
            device.followers += (self.heard,)

    @property
    def knows_app(self):
        """Whether a configured driver advertises program reports. Audio inputs can supply metadata separately."""
        return any(device.abilities.knows_program for device in self.devices)

    @property
    def program(self):
        """What's on, from the first device, with gaps filled in from the next ones, and then from the audio input."""
        known = Program()
        for device in self.devices:
            if isinstance(said := self.said.get(device), Program):
                known |= said
        return known | self.audio_input.program if self.audio_input else known

    async def ask(self):
        """Poll drivers with knows_program=POLL at startup and periodically while detection is on."""
        async def ask(device):
            try:
                self.said[device] = await asyncio.wait_for(device.get_program(), ANSWER)
            except Exception:  # the device didn't answer, or a plug-in failed. Either way, it can't tell now
                self.said.pop(device, None)

        await asyncio.gather(*(ask(device) for device in self.devices if device.abilities.knows_program == POLL))
        if self.changed:
            self.changed()

    def heard(self, event, device):
        """Handles an Event from a device."""
        if event.kind == "program":
            self.said[device] = event.value
        elif event.kind == "lost":
            self.said.pop(device, None)
        else:
            return
        if self.changed:
            self.changed()
