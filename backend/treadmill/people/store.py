"""Patients: the records the console keeps between sessions.

Until now a session stored whatever name was typed into a box. That is enough to
label one recording and useless for everything else — you cannot look a patient
up or see whether they improved.

This is the store that fixes it. SQLite, on the appliance, because the machine is
offline by design and a clinic's records should not depend on somebody's network
being up.

**Everything here is patient-identifying data.** The file it writes is the reason
full-disk encryption stops being optional: anyone who walks off with the drive
can read it.
"""

from __future__ import annotations

import secrets
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from treadmill import db as db_module


@dataclass(frozen=True, slots=True)
class Patient:
    id: str
    name: str
    age: int | None = None
    height_cm: float | None = None
    weight_kg: float | None = None
    diagnosis: str = ""
    therapist_id: str = ""
    notes: str = ""
    created_at: str = ""
    updated_at: str = ""
    #: Filled in on the way out for the patient list; never stored.
    session_count: int = 0
    last_session_at: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class PeopleError(ValueError):
    """Something the operator asked for cannot be done, with a reason to show."""


def _now() -> str:
    import datetime as dt
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


class PeopleStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as db:
            db_module.migrate(db, MIGRATIONS, "people")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            db = db_module.connect(self.path)
            try:
                yield db
                db.commit()
            finally:
                db.close()

    # ---- patients ---------------------------------------------------------

    def next_patient_id(self) -> str:
        """PT-0001 upwards. Short enough to read out over a phone."""
        with self._connect() as db:
            row = db.execute(
                "SELECT id FROM patients WHERE id LIKE 'PT-%' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return "PT-0001"
        try:
            return f"PT-{int(str(row['id']).split('-')[1]) + 1:04d}"
        except (IndexError, ValueError):
            return f"PT-{secrets.randbelow(9000) + 1000}"

    def add_patient(self, **fields: Any) -> Patient:
        name = str(fields.get("name", "")).strip()
        if not name:
            raise PeopleError("A patient needs a name.")
        patient_id = str(fields.get("id") or "").strip() or self.next_patient_id()
        now = _now()
        patient = Patient(
            id=patient_id,
            name=name,
            age=fields.get("age"),
            height_cm=fields.get("height_cm"),
            weight_kg=fields.get("weight_kg"),
            diagnosis=str(fields.get("diagnosis", "")),
            therapist_id=str(fields.get("therapist_id", "")),
            notes=str(fields.get("notes", "")),
            created_at=now,
            updated_at=now,
        )
        with self._connect() as db:
            if db.execute("SELECT 1 FROM patients WHERE id = ?", (patient.id,)).fetchone():
                raise PeopleError(f"Patient {patient.id} already exists.")
            db.execute(
                "INSERT INTO patients (id, name, age, height_cm, weight_kg, diagnosis,"
                " therapist_id, notes, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (patient.id, patient.name, patient.age, patient.height_cm, patient.weight_kg,
                 patient.diagnosis, patient.therapist_id, patient.notes,
                 patient.created_at, patient.updated_at),
            )
        return patient

    def update_patient(self, patient_id: str, **fields: Any) -> Patient:
        existing = self.patient(patient_id)
        if existing is None:
            raise PeopleError(f"No patient {patient_id}.")
        allowed = ("name", "age", "height_cm", "weight_kg", "diagnosis", "therapist_id", "notes")
        changes = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not changes:
            return existing
        sets = ", ".join(f"{k} = ?" for k in changes)
        with self._connect() as db:
            db.execute(f"UPDATE patients SET {sets}, updated_at = ? WHERE id = ?",
                       (*changes.values(), _now(), patient_id))
        found = self.patient(patient_id)
        assert found is not None
        return found

    def patient(self, patient_id: str) -> Patient | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM patients WHERE id = ?", (patient_id,)).fetchone()
        return _patient_from(row) if row else None

    def search_patients(self, query: str = "", limit: int = 50) -> list[Patient]:
        """By name or id. The therapist has a name in their head, not an id."""
        like = f"%{query.strip()}%"
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM patients WHERE (? = '' OR name LIKE ? COLLATE NOCASE"
                " OR id LIKE ? COLLATE NOCASE) ORDER BY updated_at DESC LIMIT ?",
                (query.strip(), like, like, limit),
            ).fetchall()
        return [_patient_from(r) for r in rows]

    def recent_patients(self, limit: int = 8) -> list[Patient]:
        """What the home screen shows: who was here lately, most recent first."""
        return self.search_patients("", limit)

    def count(self) -> int:
        with self._connect() as db:
            return int(db.execute("SELECT COUNT(*) AS n FROM patients").fetchone()["n"])


def _patient_from(row: sqlite3.Row) -> Patient:
    return Patient(
        id=row["id"], name=row["name"], age=row["age"], height_cm=row["height_cm"],
        weight_kg=row["weight_kg"], diagnosis=row["diagnosis"],
        therapist_id=row["therapist_id"], notes=row["notes"],
        created_at=row["created_at"], updated_at=row["updated_at"],
    )


#: Numbered schema steps. Step 1 is the schema as it shipped, written so it is
#: safe against machines that already have these tables but no version stamp.
#: Never edit a step once it has left the building -- add a new one. (The staff
#: table in step 1 is no longer used: the console has no staff accounts now,
#: only the settings PIN. It is left in place rather than dropped.)
MIGRATIONS: list[tuple[int, str]] = [
    (1, """
CREATE TABLE IF NOT EXISTS patients (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    age          INTEGER,
    height_cm    REAL,
    weight_kg    REAL,
    diagnosis    TEXT DEFAULT '',
    therapist_id TEXT DEFAULT '',
    notes        TEXT DEFAULT '',
    created_at   TEXT,
    updated_at   TEXT
);
CREATE INDEX IF NOT EXISTS patients_by_name ON patients (name);
CREATE INDEX IF NOT EXISTS patients_by_updated ON patients (updated_at DESC);

CREATE TABLE IF NOT EXISTS staff (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    role       TEXT NOT NULL,
    pin_hash   BLOB NOT NULL,
    pin_salt   BLOB NOT NULL,
    created_at TEXT
);
"""),
]
