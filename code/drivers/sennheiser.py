"""Sennheiser AMBEO soundbars, over the network. Set host to the soundbar's address.

The commands are from github.com/faizpuru/ha-ambeo_soundbar
"""
import json
import urllib.parse

from drivers.soundbar import PlayerData


class Ambeo(PlayerData):
    """Muter uses the API's 0 to 100. The Max shows half of that on its display."""
    kind = "ambeo"
    label = "the AMBEO soundbar"
    about = "Sennheiser AMBEO soundbars, over the network"
    role = "audio"
    brands = ("sennheiser", "ambeo")

    async def put(self, change):
        query = urllib.parse.urlencode({**change, "value": json.dumps(change["value"], separators=(",", ":"))})
        return await self.get(f"http://{self.host}/api/setData?{query}", f"setting {change['path']}")
