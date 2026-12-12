"""The machine's settings PIN: the one lock on this console.

Running sessions, assessments and reading patient records need no sign-in.
Treadmill settings do -- calibration is every weight the machine reports -- so
they sit behind one PIN for the machine. There are no names and no roles.

The first time Settings is opened there is no PIN yet, and whoever opens it
sets one. A forgotten PIN is cleared from the mini PC with
``treadmill settings-pin --clear``, which needs somebody at the machine.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

from treadmill.people.store import PeopleError

#: A PIN stops casual misuse; it is not meant to withstand somebody with the
#: disk in their hand. Short enough to tap.
MIN_PIN_LENGTH = 4
MAX_PIN_LENGTH = 8
#: Wrong attempts before guessing is locked out, and for how long: slows a
#: guesser to a crawl without locking a clinic out of its own machine for long.
#: In memory only; a restart is not a way in, because waiting is quicker.
MAX_ATTEMPTS = 5
LOCKOUT_S = 120


def _hash_pin(pin: str, salt: bytes) -> bytes:
    # scrypt is memory-hard and in the standard library.
    return hashlib.scrypt(pin.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def _check_pin(pin: str) -> None:
    if not pin.isdigit():
        raise PeopleError("A PIN is digits only.")
    if not MIN_PIN_LENGTH <= len(pin) <= MAX_PIN_LENGTH:
        raise PeopleError(f"A PIN is {MIN_PIN_LENGTH} to {MAX_PIN_LENGTH} digits.")
    if len(set(pin)) == 1:
        raise PeopleError("That PIN is too easy to guess.")


class WrongPin(PeopleError):
    """The PIN given is not the settings PIN, or guessing is locked out for now."""


class SettingsPin:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._attempts: list[float] = []

    def _read(self) -> dict[str, str] | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("hash") and data.get("salt") else None

    def is_set(self) -> bool:
        return self._read() is not None

    def locked_out_for(self) -> float:
        now = time.monotonic()
        self._attempts = [t for t in self._attempts if now - t < LOCKOUT_S]
        if len(self._attempts) < MAX_ATTEMPTS:
            return 0.0
        return max(0.0, LOCKOUT_S - (now - self._attempts[0]))

    def check(self, pin: str) -> None:
        """Returns quietly when the PIN is right; raises with something to show otherwise."""
        with self._lock:
            wait = self.locked_out_for()
            if wait > 0:
                raise WrongPin(f"Too many wrong PINs. Try again in {int(wait) + 1} seconds.")
            data = self._read()
            if data is None:
                raise WrongPin("No settings PIN is set yet.")
            if not hmac.compare_digest(_hash_pin(pin, bytes.fromhex(data["salt"])),
                                       bytes.fromhex(data["hash"])):
                self._attempts.append(time.monotonic())
                left = MAX_ATTEMPTS - len(self._attempts)
                raise WrongPin(
                    "That PIN is not right." + (f" {left} attempts left." if 0 < left <= 2 else ""))
            self._attempts.clear()

    def set(self, pin: str, current: str | None = None) -> None:
        """Sets the PIN. Changing one needs the current PIN; the first one does not."""
        if self.is_set():
            self.check(current or "")
        _check_pin(pin)
        salt = secrets.token_bytes(16)
        data = {"salt": salt.hex(), "hash": _hash_pin(pin, salt).hex(),
                "set_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    def clear(self) -> bool:
        """Forgets the PIN, so the next visit to Settings sets a new one."""
        try:
            self.path.unlink()
        except FileNotFoundError:
            return False
        return True
