"""Shows two pictures at once, for a table with a [pip] or [split] section. KEYS, below, explains those sections."""
import asyncio
import dataclasses

from parts import Uncertain

# For the few TVs that can show two pictures. "The ad" is the input being watched.
KEYS = {
    # A small picture in a corner of the big one
    "pip": {
        "places",       # the command for each corner: bottom-right, top-right, top-left, bottom-left
        "on",           # or one command, if the TV chooses the corner
        "off",          # back to one picture
        "swap",         # swaps the two pictures
        "small",        # what the small picture shows at first: other, or watched [other]
        "shows",        # the inputs that can be the other picture
        "source",       # the command or commands to choose it, with {source}
        "source_when",  # whether to choose it before or after the two show [before]
        "sizes",        # the commands for small, medium, and large
        "timeout"},     # seconds to wait for these commands, if longer than [link]'s
    # Two pictures beside each other
    "split": {
        "side-by-side",  # the command to show them
        "ad",           # the side the ad is on at first: left or right [left]
        "sizes",        # the commands for equal, ad-big, and ad-small
        "off", "swap", "shows", "source", "source_when", "timeout"},  # as in [pip]
}
CORNERS = ("bottom-right", "top-right", "top-left", "bottom-left")


def check(table, fail):
    """Calls fail(problem) if a section can't work."""
    pip, split = table.get("pip"), table.get("split")
    if pip:
        if not (pip.get("places") or pip.get("on")) or "off" not in pip:
            fail("[pip] needs places (or on) and off")
        unknown = set(pip.get("places", {})) - set(CORNERS)
        if unknown:
            fail(f"[pip] places are {', '.join(CORNERS)}, not {', '.join(sorted(unknown))}")
        if pip.get("small", "other") not in ("other", "watched"):
            fail("[pip] small is other or watched")
    if split:
        if "side-by-side" not in split and not split.get("sizes") or "off" not in split:
            fail("[split] needs side-by-side (or sizes) and off")
        if split.get("ad", "left") not in ("left", "right"):
            fail("[split] ad is left or right")
    for part in KEYS:
        if (table.get(part) or {}).get("source_when", "before") not in ("before", "after"):
            fail(f"[{part}] source_when is before or after")


class ScreenLayout:
    """What a table with two pictures adds to its driver."""
    swapped = None  # whether the two pictures are swapped, once Muter has shown them
    unsure = False  # whether that's a guess, because the TV didn't answer

    def work_out_abilities(self):
        abilities, inputs = super().work_out_abilities(), frozenset(self.inputs())
        screen = dict(abilities.screen)
        if "pip" in self.table:
            pip = self.table["pip"]
            # The small picture shows another input at first, so the ad can be small only if the two can be swapped.
            usable = pip.get("small", "other") == "watched" or "swap" in pip
            screen["pip"] = dict(places=frozenset(pip.get("places", {})), sizes=tuple(pip.get("sizes", {})),
                                  shows=frozenset(pip.get("shows", inputs)) if usable else frozenset())
        if "split" in self.table:
            split = self.table["split"]
            places = {"left", "right"} if "swap" in split else {split.get("ad", "left")}
            screen["split"] = dict(places=frozenset(places), sizes=tuple(split.get("sizes", {})),
                                    shows=frozenset(split.get("shows", inputs)))
        return dataclasses.replace(abilities, screen=screen)

    async def set_layout(self, layout):
        """Shows two pictures, or goes back to one. `layout` is a dict:

          kind   "pip" or "split"
          ad     where the ad goes, or "" for the TV's own place
          show   the input beside it
          size   the ad's size
          back   the input being watched, or "" if the settings don't say
          on     False to go back to one picture. The layout may be only partly shown, or from before this Muter started

        If it fails partway, it's called again."""
        commands, swap = self.layout_commands(layout)
        if layout["on"]:
            if self.swapped is None:
                self.swapped = False
            for command in commands:
                await self.send_layout(layout, command)
            await self.swap_pictures(layout, swap)
        else:
            if self.swapped is None:  # it was shown before this Muter started
                self.swapped, self.unsure = swap, True
            await self.swap_pictures(layout, False)
            await self.send_layout(layout, self.table[layout["kind"]]["off"])
            if self.unsure and layout.get("back"):
                await self.set_input(layout["back"])  # the one picture left may be the wrong one
            self.unsure = False

    async def send_layout(self, layout, command):
        """Sends a command that may take longer than most, so a table can give its own timeout for it."""
        await self.send(command, wait=self.table[layout["kind"]].get("timeout"))

    def layout_commands(self, layout):
        """The commands that show a layout, in order, and whether the two pictures are swapped afterwards. They are if
        the TV puts the input being watched, which has the ad, in the wrong place. The other picture is chosen first
        if the TV can do that, or else once both show."""
        part, ad, size = self.table[layout["kind"]], layout["ad"], layout["size"]
        sizes = part.get("sizes", {})
        if layout["kind"] == "pip":
            show = part.get("places", {}).get(ad) or part.get("on") or next(iter(part["places"].values()))
            swap = part.get("small", "other") == "other"
            size = sizes.get(size)
        else:
            swap = bool(ad) and ad != part.get("ad", "left")
            # A size is the main picture's, which has the ad until the two are swapped.
            wanted = {"ad-big": "ad-small", "ad-small": "ad-big"}.get(size, size) if swap else size
            show = sizes.get(wanted) or part.get("side-by-side") or next(iter(sizes.values()))
            size = None
        choose = part.get("source", {}).get(layout["show"])
        commands = [show, choose] if part.get("source_when", "before") == "after" else [choose, show]
        return [command for command in (*commands, size) if command], swap

    async def swap_pictures(self, layout, on):
        """The TV can't say whether they're swapped, so Muter keeps count. A swap with no answer is sent again next
        time, since a TV can miss a command while someone uses its remote."""
        if bool(self.swapped) != on:
            try:
                await self.send_layout(layout, self.table[layout["kind"]]["swap"])
            except Uncertain:
                self.unsure = True
                raise
            except asyncio.CancelledError:  # it was sent, and only the wait for its answer was cancelled
                self.swapped, self.unsure = on, True
                raise
        self.swapped = on
