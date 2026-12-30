"""Asks questions at the keyboard, for ./muter setup and the parts it sets up (Part.setup in parts.py)."""


class Asker:
    """`ask` shows a question and returns what's typed, and `say` prints a line. `found` lists the devices found on
    the network and plugged in, each a Found (drivers/discover.py)."""

    def __init__(self, ask, say=print, found=()):
        self.ask, self.say, self.found = ask, say, list(found)
        self.notes = []

    def note(self, note):
        """Adds something to do or know. It's printed at the end, and written at the top of the settings."""
        if note not in self.notes:
            self.notes.append(note)

    def choose(self, question, options, default=1):
        """Returns the chosen option, counting from 0. `default` counts from 1, as shown. With None, there's no
        default."""
        self.say(f"\n{question}")
        for number, option in enumerate(options, 1):
            self.say(f"  {number}. {option}")
        while True:
            answer = self.ask("Number: " if default is None else f"Number [{default}]: ").strip()
            if not answer and default is not None:
                return default - 1
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                return int(answer) - 1
            self.say(f"Type a number from 1 to {len(options)}.")

    def yes(self, question, default=False):
        answer = self.ask(f"{question} ({'Y/n' if default else 'y/N'}): ").strip().lower()
        return default if not answer else answer.startswith("y")

    def text(self, question, default=""):
        answer = self.ask(f"{question}{f' [{default}]' if default else ''}: ").strip()
        return answer or default

    def serial_port(self):
        ports = [f for f in self.found if f.how == "serial"]
        if ports:
            index = self.choose("Which serial port?", [f.name for f in ports] + ["Another"], default=None)
            if index < len(ports):
                return ports[index].settings["port"]
        port = self.text("The serial adapter's path, from ls /dev/serial/by-id (Enter to add it later)")
        if not port:
            self.note("Set port to the serial adapter's path, from ls /dev/serial/by-id")
        return port
