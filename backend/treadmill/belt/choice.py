"""Which treadmill this console is pinned to, chosen on the Service screen.

A clinic with two machines in Bluetooth range must never have the console
connect to the one in the next room, so the choice is kept on disk and outlives
restarts and upgrades. It used to live only in `/etc/treadmill/treadmill.env`
(`--treadmill-address`), which meant an SSH session to change it. That flag still
works as the starting value; a choice made on screen replaces it.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from treadmill.logs import get_logger, log_event

log = get_logger("ble")

#: A Bluetooth address (BlueZ), a CoreBluetooth UUID (macOS), or the simulator's.
ADDRESS = re.compile(r"^[0-9A-Za-z:\-]{4,64}$")


@dataclass(frozen=True)
class TreadmillChoice:
    address: str | None = None
    name: str = ""
    set_at: str | None = None


def valid_address(address: str) -> bool:
    return bool(ADDRESS.match(address))


class TreadmillChoiceStore:
    """The saved choice. The wrist band reuses it with `what="band"`."""

    def __init__(self, path: Path, what: str = "treadmill") -> None:
        self.path = path
        self.what = what
        self.choice = self._load()

    def _load(self) -> TreadmillChoice:
        try:
            raw = json.loads(self.path.read_text())
            address = raw.get("address")
            if address is not None and not (isinstance(address, str) and valid_address(address)):
                raise ValueError(f"not an address: {address!r}")
            return TreadmillChoice(address, str(raw.get("name") or ""), raw.get("set_at"))
        except FileNotFoundError:
            return TreadmillChoice()
        except (OSError, ValueError, AttributeError) as error:
            log_event(log, logging.WARNING, "ble.choice_unreadable",
                      f"The saved {self.what} choice could not be read ({error}); ignoring it")
            return TreadmillChoice()

    @property
    def saved(self) -> bool:
        return self.choice.set_at is not None

    def save(self, address: str | None, name: str = "") -> TreadmillChoice:
        if address is not None and not valid_address(address):
            raise ValueError("That is not a Bluetooth address.")
        choice = TreadmillChoice(address, name.strip()[:80],
                                 dt.datetime.now().astimezone().isoformat(timespec="seconds"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(choice), indent=2))
        tmp.replace(self.path)
        self.choice = choice
        log_event(log, logging.INFO, "ble.choice_saved",
                  f"{self.what.capitalize()} pinned to {name or address}" if address
                  else f"{self.what.capitalize()}: none chosen",
                  address=address)
        return choice
