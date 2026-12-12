"""The deck's load-cell geometry: how far apart the four cells are.

The four corner readings give the centre of pressure only as a fraction --
how far toward the right, how far toward the front, from -1 to +1. Turning
that into centimetres takes the distance between the cells' centres, left to
right and front to back. It is a property of the machine, not of a patient,
so it is set once in Settings and used for everyone.

It is the distance between the cells, not the size of the deck: the cells
sit under the frame's feet, usually inside the deck's outer edge.

A wrong value does not bend the shape of anything -- symmetry and left/right
shares are ratios and stay right -- it scales every centimetre figure by the
same factor. Each session records the value it was recorded with, so a later
correction never silently changes an old report.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

from treadmill.logs import get_logger, log_event

log = get_logger("deck")

#: What the code used before this was a setting: measured on the first unit.
DEFAULT_LENGTH_M = 0.78
DEFAULT_WIDTH_M = 0.46

#: Anything outside these is a typing mistake, not a treadmill.
LENGTH_RANGE_M = (0.30, 2.50)
WIDTH_RANGE_M = (0.20, 1.50)


@dataclass(frozen=True)
class DeckGeometry:
    #: Front cells to back cells, centre to centre, metres.
    length_m: float = DEFAULT_LENGTH_M
    #: Left cells to right cells, centre to centre, metres.
    width_m: float = DEFAULT_WIDTH_M
    #: When it was last set, ISO time; None while it is still the default.
    set_at: str | None = None

    @property
    def is_default(self) -> bool:
        return self.set_at is None

    def to_dict(self) -> dict[str, object]:
        return asdict(self) | {
            "length_cm": round(self.length_m * 100, 1),
            "width_cm": round(self.width_m * 100, 1),
            "is_default": self.is_default,
        }


def validate(length_m: float, width_m: float) -> None:
    lo, hi = LENGTH_RANGE_M
    if not lo <= length_m <= hi:
        raise ValueError(f"Front-to-back distance must be {lo * 100:.0f}–{hi * 100:.0f} cm.")
    lo, hi = WIDTH_RANGE_M
    if not lo <= width_m <= hi:
        raise ValueError(f"Left-to-right distance must be {lo * 100:.0f}–{hi * 100:.0f} cm.")


class DeckStore:
    """Keeps the geometry in one small JSON file in the data directory."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.geometry = self._load()

    def _load(self) -> DeckGeometry:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            geometry = DeckGeometry(float(data["length_m"]), float(data["width_m"]),
                                    data.get("set_at"))
            validate(geometry.length_m, geometry.width_m)
            return geometry
        except FileNotFoundError:
            return DeckGeometry()
        except (OSError, ValueError, KeyError, TypeError) as error:
            log_event(log, logging.WARNING, "deck.unreadable",
                      f"Deck geometry unreadable, using the default: {error}")
            return DeckGeometry()

    def set(self, length_m: float, width_m: float) -> DeckGeometry:
        validate(length_m, width_m)
        geometry = DeckGeometry(round(length_m, 4), round(width_m, 4),
                                dt.datetime.now(dt.UTC).isoformat(timespec="seconds"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(geometry), indent=2), encoding="utf-8")
        tmp.replace(self.path)
        self.geometry = geometry
        log_event(log, logging.INFO, "deck.set",
                  f"Deck load-cell spacing set to {length_m * 100:.1f} × {width_m * 100:.1f} cm",
                  length_m=geometry.length_m, width_m=geometry.width_m)
        return geometry
