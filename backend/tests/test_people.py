"""Patients: the records the console keeps between sessions."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from treadmill.api.app import create_app
from treadmill.device.simulator import CELL_COUNTS_PER_KG, ZERO_OFFSETS, SimulatedBoard
from treadmill.logs import setup_logging
from treadmill.people.store import PeopleError, PeopleStore
from treadmill.service import Console, ConsoleConfig

RATE = 976.5625


@pytest.fixture
def store(tmp_path: Path) -> PeopleStore:
    return PeopleStore(tmp_path / "people.sqlite")


# ---- patients ----------------------------------------------------------------


def test_patients_get_a_readable_id(store: PeopleStore) -> None:
    # Short enough for a therapist to read out over a phone.
    first = store.add_patient(name="Asha Rao")
    second = store.add_patient(name="Ravi Kumar")
    assert first.id == "PT-0001"
    assert second.id == "PT-0002"


def test_a_patient_needs_a_name(store: PeopleStore) -> None:
    with pytest.raises(PeopleError, match="needs a name"):
        store.add_patient(name="   ")


def test_a_patient_is_found_by_name_or_id(store: PeopleStore) -> None:
    store.add_patient(name="Asha Rao", diagnosis="Neurological Rehab")
    store.add_patient(name="Ravi Kumar")

    assert [p.name for p in store.search_patients("asha")] == ["Asha Rao"]
    assert [p.name for p in store.search_patients("PT-0002")] == ["Ravi Kumar"]
    assert len(store.search_patients("")) == 2


def test_a_patient_survives_being_edited(store: PeopleStore) -> None:
    p = store.add_patient(name="Asha Rao", weight_kg=58.0)
    updated = store.update_patient(p.id, weight_kg=59.5, diagnosis="Hip Fracture Recovery")
    assert updated.weight_kg == 59.5
    assert updated.diagnosis == "Hip Fracture Recovery"
    assert updated.name == "Asha Rao"       # untouched fields stay
    assert updated.created_at == p.created_at


def test_two_patients_cannot_share_an_id(store: PeopleStore) -> None:
    store.add_patient(name="Asha Rao", id="PT-0001")
    with pytest.raises(PeopleError, match="already exists"):
        store.add_patient(name="Someone Else", id="PT-0001")


def test_the_home_screen_shows_the_most_recent_first(store: PeopleStore) -> None:
    store.add_patient(name="First")
    time.sleep(1.01)                          # created_at has second resolution
    store.add_patient(name="Second")
    assert [p.name for p in store.recent_patients()][0] == "Second"


def test_the_store_survives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "people.sqlite"
    first = PeopleStore(path)
    p = first.add_patient(name="Asha Rao", weight_kg=58.0)

    reopened = PeopleStore(path)
    assert reopened.patient(p.id) is not None
    assert reopened.count() == 1


# ---- through the API ---------------------------------------------------------


def test_patients_through_the_api(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from treadmill.api.app import create_app
    from treadmill.device.simulator import SimulatedBoard
    from treadmill.logs import setup_logging
    from treadmill.service import Console, ConsoleConfig

    setup_logging(None, console=False)
    console = Console(SimulatedBoard(rate_hz=500.0), ConsoleConfig(tmp_path, 500.0))
    with TestClient(create_app(console)) as c:
        # The staff accounts are gone: nothing answers there any more.
        assert c.get("/api/staff").status_code in (404, 405)
        assert c.post("/api/sign-in", json={"staff_id": "x", "pin": "4417"}).status_code in (404, 405)

        made = c.post("/api/patients", json={
            "name": "Asha Rao", "age": 45, "height_cm": 158, "weight_kg": 58,
            "diagnosis": "Neurological Rehab",
        }).json()
        assert made["id"] == "PT-0001"

        assert [p["name"] for p in c.get("/api/patients", params={"q": "asha"}).json()] == ["Asha Rao"]
        assert c.get("/api/patients/recent").json()[0]["id"] == "PT-0001"

        full = c.get(f"/api/patients/{made['id']}").json()
        assert full["name"] == "Asha Rao"
        assert full["sessions"] == []          # nothing recorded for them yet

        edited = c.patch(f"/api/patients/{made['id']}", json={"weight_kg": 59.5})
        assert edited.json()["weight_kg"] == 59.5
        assert edited.json()["name"] == "Asha Rao"

        assert c.get("/api/patients/PT-9999").status_code == 404












def test_the_patient_list_says_how_often_each_has_been_here(tmp_path: Path) -> None:
    """`Patient` has carried these two fields since it was written -- "filled in
    on the way out for the patient list; never stored" -- and nothing filled
    them. A list of names and ages tells a therapist nothing they did not know
    walking up to the machine.
    """
    setup_logging(None, console=False)
    console = Console(SimulatedBoard(rate_hz=RATE), ConsoleConfig(data_dir=tmp_path,
                                                                  nominal_rate_hz=RATE))
    with TestClient(create_app(console)) as c:
        c.post("/api/calibration", json={"zeros": list(ZERO_OFFSETS),
                                         "counts_per_kg": list(CELL_COUNTS_PER_KG)})
        seen = c.post("/api/patients", json={"name": "Asha Rao"}).json()
        never = c.post("/api/patients", json={"name": "Ramesh Kumar"}).json()
        time.sleep(1.0)

        for _ in range(2):
            assert c.post("/api/sessions", json={"patient_name": seen["name"],
                                                 "patient_id": seen["id"],
                                                 "without_treadmill": True}).status_code == 200
            c.post("/api/sessions/current/stop", json={})

        listed = {p["id"]: p for p in c.get("/api/patients").json()}

    assert listed[seen["id"]]["session_count"] == 2
    assert listed[seen["id"]]["last_session_at"]
    # Somebody who has never been on the machine says so, rather than nothing.
    assert listed[never["id"]]["session_count"] == 0
    assert listed[never["id"]]["last_session_at"] is None


def test_a_patient_is_found_by_name_or_by_the_id_on_their_card(tmp_path: Path) -> None:
    setup_logging(None, console=False)
    console = Console(SimulatedBoard(rate_hz=RATE), ConsoleConfig(data_dir=tmp_path,
                                                                  nominal_rate_hz=RATE))
    with TestClient(create_app(console)) as c:
        asha = c.post("/api/patients", json={"name": "Asha Rao"}).json()
        c.post("/api/patients", json={"name": "Ramesh Kumar"})

        by_name = c.get("/api/patients", params={"q": "asha"}).json()
        by_id = c.get("/api/patients", params={"q": asha["id"]}).json()
        nobody = c.get("/api/patients", params={"q": "zzzz"}).json()

    assert [p["name"] for p in by_name] == ["Asha Rao"]
    assert [p["id"] for p in by_id] == [asha["id"]]
    assert nobody == []
