"""Add a switch in Apple Home or Home Assistant to turn detection on and off and see its current state.

  1. Run .venv/bin/pip install "HAP-python[QRCode]>=5,<6"
  2. Add this to settings.toml:
       [[control]]
       kind = "homekit"
  3. Stop Muter, run ./muter pair, and leave it open. On iPhone, open the Home app, choose Add Accessory, and scan
     the code. In Home Assistant, open Settings > Devices & services, add the Muter it found under HomeKit Device, and
     type the number below the code.
  4. Press Enter, and start Muter.

Only one of them can pair with it. To use both, or Google Home or Alexa, pair with Home Assistant and share the switch
from there. To pair with another one, first remove Muter from the old one while Muter runs. If the old one is gone, move
homekit.state out of the settings folder. It sits beside the active settings file.

The switch is called "Muter". To change that, set name at the top of settings.toml before you pair.

While this is in the settings, Muter announces the switch on your network.
"""
import asyncio

from parts import Control
from pairing_keys import Keys


class HomeKit(Control):
    kind, name = "homekit", "the HomeKit switch"
    requires, install = ("HAP-python",), '"HAP-python[QRCode]>=5,<6"'
    about = "switch in Apple Home or Home Assistant (Google Home or Alexa via Home Assistant)"

    @classmethod
    def setup(cls, asker, settings):
        asker.note("For pairing, use HomeKit Device in Home Assistant or the Home app on iPhone.")
        return settings

    def __init__(self, port=51826):
        self.port, self.on, self.switch = port, False, None
        self.file = Keys.path().with_name("homekit.state")

    @property
    def how(self):
        return f"turn on the {self.muter_name} switch"

    def accessory(self, flipped):
        """HAP-python's driver for the switch, not started yet. It calls flipped(on) when someone flips the switch."""
        from pyhap.accessory import Accessory
        from pyhap.accessory_driver import AccessoryDriver
        from pyhap.const import CATEGORY_SWITCH
        driver = AccessoryDriver(port=self.port, persist_file=str(self.file), loop=asyncio.get_running_loop())
        accessory = Accessory(driver, self.muter_name)
        accessory.category = CATEGORY_SWITCH
        self.switch = accessory.add_preload_service("Switch").configure_char("On", setter_callback=flipped)
        self.switch.set_value(self.on)
        driver.add_accessory(accessory)
        return driver

    async def run(self, send):
        driver = self.accessory(lambda on: send("on" if on else "off"))
        if not driver.state.paired:
            raise OSError("pair with it first: ./muter pair")
        await driver.async_start()
        try:
            await asyncio.Event().wait()
        finally:
            await driver.async_stop()

    def changed(self, status):
        self.on = status.on
        if self.switch:
            self.switch.set_value(status.on)

    async def pair(self, ask):
        driver = self.accessory(lambda on: None)
        if driver.state.paired:
            print("Already paired. To change controllers, remove the switch from Apple Home or Home Assistant "
                  "first. ./muter list homekit explains how.")
            return
        print("Choose one controller. In Home Assistant, open Settings > Devices & services and configure "
              f"{self.muter_name} under HomeKit Device with the numeric code. In Apple Home, use Add Accessory and "
              "scan the QR code.")
        await driver.async_start()  # this shows the code
        try:
            await ask(f"Once the controller has added the {self.muter_name} switch, press Enter: ")
        finally:
            await driver.async_stop()
        print("Paired." if driver.state.paired else "It wasn't added. Try again.")
