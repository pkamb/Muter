"""Drivers for [[device]] entries. Each can report device state, change it, or both.

  tables/*.toml   devices that take short commands over a serial cable or a plain network connection. Each table
                  describes one family of devices, and table.py makes a driver from it
  *.py            Python drivers and shared helpers. Import optional libraries inside the methods that need them
"""
