"""Every pressure packet the board sends, kept where a technician can read it.

Exists because the sensor drops out -- 0.3 s to 50 s at a time on the rig, and
once for good until the board was unplugged -- and the argument about why
needs the numbers themselves, not a summary of them: what the last reading was
before it went quiet, how long the board's own clock says the gap was, and
whether anything odd came back afterwards.

Two copies of the same rows:

* **In memory**, the last few minutes, for the live view in Settings.
* **On disk**, one CSV per day, so a dropout can be looked at after the fact
  and sent to the firmware team. Old days are deleted after `KEEP_DAYS`.

Nothing here judges a reading -- the pump controller does, and a row says
whether it threw the reading away as impossible. Otherwise a row is what
arrived, plus two facts worked out from the board's clock: whether it is a new measurement or the same one
again (the sensor updates about 4 times a second; the board sends 20), and how
far the board's clock moved since the previous new measurement.

`record` is called on the USB reader thread, the readers on the event loop, so
everything shared goes through one lock.
"""

from __future__ import annotations

import csv
import datetime as dt
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from treadmill.processor import PressureSample

#: Rows kept in memory: about two and a half minutes at 20 packets a second.
KEEP_ROWS = 3000
#: Days of CSV kept on disk. A day of clinic is a few tens of megabytes.
KEEP_DAYS = 14
#: How often the CSV is flushed. A crash loses at most this much.
FLUSH_S = 1.0

COLUMNS = ("seq", "time", "board_ms", "absolute_psi", "gauge_psi", "new", "gap_ms", "ignored")


class PressureLog:
    def __init__(self, directory: Path | None, keep: int = KEEP_ROWS,
                 wall: Callable[[], float] = time.time) -> None:
        self.directory = directory
        self._wall = wall
        self._rows: deque[dict[str, Any]] = deque(maxlen=keep)
        self._lock = threading.Lock()
        self._seq = 0
        self._last_board_ms: int | None = None
        self._last_new_board_ms: int | None = None
        self._last_at: float | None = None
        self._file: TextIO | None = None
        self._writer: Any = None
        self._file_day: str | None = None
        self._flushed_at = 0.0

    # ---- in -------------------------------------------------------------

    def record(self, sample: PressureSample, ambient_psi: float | None,
               ignored: bool = False) -> None:
        """`ignored`: the pump controller threw this reading away as impossible."""
        now = self._wall()
        with self._lock:
            self._seq += 1
            new = sample.device_ms != self._last_board_ms
            gap_ms = None
            if new and self._last_new_board_ms is not None:
                gap_ms = sample.device_ms - self._last_new_board_ms
                if gap_ms < 0:
                    gap_ms = None       # the board restarted; its clock began again
            self._last_board_ms = sample.device_ms
            if new:
                self._last_new_board_ms = sample.device_ms
            self._last_at = now
            row = {
                "seq": self._seq,
                "at": round(now, 3),
                "board_ms": sample.device_ms,
                "absolute_psi": round(sample.psi, 4),
                "gauge_psi": None if ambient_psi is None else round(sample.psi - ambient_psi, 4),
                "new": new,
                "gap_ms": gap_ms,
                "ignored": ignored,
            }
            self._rows.append(row)
            self._write(row, now)

    def link_lost(self) -> None:
        """The board went away: its clock will start again from zero."""
        with self._lock:
            self._last_board_ms = None
            self._last_new_board_ms = None

    # ---- out ------------------------------------------------------------

    def since(self, after: int = 0, limit: int = 500) -> dict[str, Any]:
        """Rows newer than `after`, oldest first, and how quiet it is now."""
        now = self._wall()
        with self._lock:
            rows = [r for r in self._rows if r["seq"] > after]
            last_at = self._last_at
            last_seq = self._seq
        if len(rows) > limit:
            rows = rows[-limit:]
        return {
            "rows": rows,
            "last_seq": last_seq,
            "now": round(now, 3),
            "silent_s": None if last_at is None else round(now - last_at, 1),
            "files": self.files(),
        }

    def files(self) -> list[dict[str, Any]]:
        if self.directory is None or not self.directory.is_dir():
            return []
        return [{"day": p.stem.removeprefix("pressure-"), "bytes": p.stat().st_size}
                for p in sorted(self.directory.glob("pressure-*.csv"), reverse=True)]

    def path_for(self, day: str) -> Path | None:
        """The CSV for a day like 20261127, if there is one. Never anything else."""
        if self.directory is None or not (len(day) == 8 and day.isdigit()):
            return None
        path = self.directory / f"pressure-{day}.csv"
        return path if path.is_file() else None

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                self._file.close()
                self._file = None

    # ---- disk -----------------------------------------------------------

    def _write(self, row: dict[str, Any], now: float) -> None:
        if self.directory is None:
            return
        try:
            day = dt.datetime.fromtimestamp(now).strftime("%Y%m%d")
            if day != self._file_day:
                self._open(day)
            assert self._writer is not None and self._file is not None
            self._writer.writerow((
                row["seq"],
                dt.datetime.fromtimestamp(now).isoformat(timespec="milliseconds"),
                row["board_ms"], row["absolute_psi"],
                "" if row["gauge_psi"] is None else row["gauge_psi"],
                1 if row["new"] else 0,
                "" if row["gap_ms"] is None else row["gap_ms"],
                1 if row["ignored"] else 0,
            ))
            if now - self._flushed_at >= FLUSH_S:
                self._file.flush()
                self._flushed_at = now
        except OSError:
            # A full or read-only disk must never cost a pressure reading.
            self._file = None
            self._file_day = None

    def _open(self, day: str) -> None:
        assert self.directory is not None
        if self._file is not None:
            self._file.close()
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"pressure-{day}.csv"
        fresh = not path.exists()
        self._file = open(path, "a", newline="", encoding="utf-8")  # noqa: SIM115
        self._writer = csv.writer(self._file)
        if fresh:
            self._writer.writerow(COLUMNS)
        self._file_day = day
        self._prune(day)

    def _prune(self, today: str) -> None:
        assert self.directory is not None
        cutoff = (dt.datetime.strptime(today, "%Y%m%d")
                  - dt.timedelta(days=KEEP_DAYS)).strftime("%Y%m%d")
        for p in self.directory.glob("pressure-*.csv"):
            if p.stem.removeprefix("pressure-") < cutoff:
                p.unlink(missing_ok=True)
