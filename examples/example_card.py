"""Use mpv to show family photos, homemade parody ads, or public domain vintage ads.
For picture-in-picture on a TV that supports it, set kind = "pip" and show = "muter"
under [screen]. Set muter_input to the TV input connected to the Raspberry Pi.

  [card]
  kind = "example-player"
  command = "mpv --fullscreen --loop-playlist --shuffle /home/pi/cards"
"""
import shlex
import subprocess

from screen import Card


class Player(Card):
    kind = "example-player"
    name = "the player"
    about = "Run a media player to display the break card"

    def __init__(self, command):
        self.command = shlex.split(command)
        self.playing = None

    def changed(self, status):
        if status.hiding and not self.playing:
            self.playing = subprocess.Popen(self.command)
        elif not status.hiding:
            self.close()

    def close(self):
        if self.playing:
            self.playing.terminate()
            self.playing.wait()
            self.playing = None
