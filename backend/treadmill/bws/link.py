"""How a pump command reaches the board.

The pump rides the same link as the load cells on the same CH32X035, so there is
no second device to open -- only a payload to hand to whoever owns the USB
handle. Both the real source and the simulated board expose `queue_payload`, so
one class covers the rig and the bench.

There is no acknowledgement of any kind. `TRIAC_SET_POWER` is written into the
link's outbound ring and that is the last anyone hears of it; the only evidence
it arrived is the pressure starting to move. Treat every send as a request.
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

from treadmill.device.base import DeviceUnavailable
from treadmill.protocol import frames


class BwsUnavailable(DeviceUnavailable):
    """No board to send to -- unplugged, or not running the link protocol."""


class BwsLink(Protocol):
    name: str

    async def set_power(self, percent: int) -> None:
        """Commands the triac. Raises `BwsUnavailable` if it cannot."""
        ...

    def send_stats(self) -> dict[str, int]:
        """How the last commands fared on the way out. Best effort.

        The board acknowledges nothing, so this is the furthest the host can
        see: whether the payload was accepted into the link's window, and
        whether anything is still sitting in the queue behind it. It does not
        prove the board acted -- only pressure moving does that.
        """
        ...


class UsbBwsLink:
    """Queues `TRIAC_SET_POWER` onto the load-cell board's link."""

    name = "usb"

    def __init__(self, source: Any) -> None:
        self._source = source

    async def set_power(self, percent: int) -> None:
        queue = getattr(self._source, "queue_payload", None)
        if queue is None:
            raise BwsUnavailable(
                "This packet source cannot send commands to the board.")
        payload = frames.set_triac_power(percent)
        try:
            # Hands over under a lock and returns; nothing here blocks on USB,
            # but the lock is another thread's, so it does not hold the loop.
            await asyncio.to_thread(queue, payload)
        except DeviceUnavailable as error:
            raise BwsUnavailable(str(error)) from error

    def send_stats(self) -> dict[str, int]:
        return {
            "refused": int(getattr(self._source, "link_tx_refused", 0)),
            "queued": int(getattr(self._source, "outbound_depth", 0)),
        }
