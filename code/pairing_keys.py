"""Keeps the keys and tokens that devices hand out when they're paired, in keys.json beside settings.toml."""
import json
import logging
from pathlib import Path

from paths import settings_path, write_private

log = logging.getLogger("muter")


class Keys:
    """The contents of keys.json, which only its owner can read. Never commit it."""

    @staticmethod
    def path():
        return settings_path().with_name("keys.json")

    @classmethod
    def all(cls):
        try:
            return json.loads(cls.path().read_text())
        except FileNotFoundError:
            return {}
        except ValueError:
            log.warning("%s is damaged, so pair your devices again with ./muter pair",
                        cls.path())
            return {}

    @classmethod
    def get(cls, name):
        return cls.all().get(name)

    @classmethod
    def set(cls, name, value):
        keys = cls.all()
        keys[name] = value
        write_private(cls.path(), json.dumps(keys, indent=2).encode())

    @staticmethod
    def protect(path):
        """Makes a file readable only by its owner."""
        Path(path).chmod(0o600)
