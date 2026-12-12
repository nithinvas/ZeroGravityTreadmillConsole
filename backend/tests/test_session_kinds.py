"""Diagnostic tests are sessions of their own kind, listed and compared apart from therapy."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from treadmill.api.app import create_app
from treadmill.belt.controller import TreadmillController
from treadmill.belt.link import SimulatedTreadmill
from treadmill.device.simulator import CELL_COUNTS_PER_KG, ZERO_OFFSETS, SimulatedBoard
from treadmill.logs import setup_logging
from treadmill.service import Console, ConsoleConfig
from treadmill.sessions.index import SessionIndex
from treadmill.sessions.manager import SessionDetails


def console_for(tmp_path: Path) -> Console:
    setup_logging(None, console=False)
    return Console(SimulatedBoard(rate_hz=500.0, cadence_spm=110.0),
                   ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=500.0),
                   TreadmillController(SimulatedTreadmill(broadcast_s=0.2)))


def run(c: TestClient, **details: object) -> str:
    sid = c.post("/api/sessions", json={"without_treadmill": True, **details}).json()["id"]
    c.post("/api/sessions/current/stop", json={})
    return str(sid)


def test_a_session_is_therapy_unless_it_says_otherwise() -> None:
    assert SessionDetails(patient_name="A").kind == "therapy"
    assert SessionDetails(patient_name="A", kind="cop-test").kind == "cop-test"
    with pytest.raises(ValueError):
        SessionDetails(patient_name="A", kind="guesswork")


def test_the_list_filters_by_kind_and_finds_quick_sessions(tmp_path: Path) -> None:
    with TestClient(create_app(console_for(tmp_path))) as c:
        c.post("/api/calibration", json={"zeros": list(ZERO_OFFSETS),
                                         "counts_per_kg": list(CELL_COUNTS_PER_KG)})
        patient = c.post("/api/patients", json={"name": "Asha Rao"}).json()
        therapy = run(c, patient_name="Asha Rao", patient_id=patient["id"])
        test = run(c, patient_name="Asha Rao", patient_id=patient["id"], kind="cop-test")
        quick = run(c, patient_name="Walk-in")
        live = c.get("/api/status").json()

        ids = lambda **q: {r["id"] for r in c.get("/api/sessions", params=q).json()}  # noqa: E731
        assert ids(kind="therapy") == {therapy, quick}
        assert ids(kind="cop-test") == {test}
        assert ids(quick=True) == {quick}
        assert c.get(f"/api/sessions/{test}").json()["meta"]["details"]["kind"] == "cop-test"
        assert c.post("/api/sessions", json={"without_treadmill": True, "patient_name": "X",
                                             "kind": "guesswork"}).status_code == 400
        # The advisor reads therapy only: the test is not a session to compare.
        advice = c.get(f"/api/patients/{patient['id']}/advisor").json()
    assert {s["id"] for s in advice["sessions"]} == {therapy}
    assert live["session"] is None


def test_an_old_index_gains_the_kind_and_reads_as_therapy(tmp_path: Path) -> None:
    path = tmp_path / "sessions.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE sessions (id TEXT, folder TEXT, started_at TEXT, patient_id TEXT,"
               " patient_name TEXT, tester TEXT, issue TEXT, notes TEXT, activity TEXT, status TEXT,"
               " PRIMARY KEY (id))")
    db.execute("INSERT INTO sessions (id, started_at, patient_id) VALUES ('old', '2026-01-01', 'P1')")
    db.execute("PRAGMA user_version = 1")
    db.commit()
    db.close()
    index = SessionIndex(path)
    assert [r["id"] for r in index.search(kind="therapy")] == ["old"]
    assert index.search(kind="cop-test") == []


def test_cancelling_stops_the_belt_and_keeps_the_test_out_of_the_record(tmp_path: Path) -> None:
    console = console_for(tmp_path)
    with TestClient(create_app(console)) as c:
        c.post("/api/calibration", json={"zeros": list(ZERO_OFFSETS),
                                         "counts_per_kg": list(CELL_COUNTS_PER_KG)})
        patient = c.post("/api/patients", json={"name": "Asha Rao"}).json()
        kept = run(c, patient_name="Asha Rao", patient_id=patient["id"], kind="cop-test")
        sid = c.post("/api/sessions", json={"patient_name": "Asha Rao", "patient_id": patient["id"],
                                            "kind": "cop-test"}).json()["id"]
        assert c.post("/api/sessions/current/cop-test/start").status_code == 200
        cancelled = c.post("/api/sessions/current/cancel")
        assert cancelled.status_code == 200 and cancelled.json()["meta"]["status"] == "cancelled"
        assert c.get("/api/status").json()["session"] is None
        assert not console.treadmill.snapshot()["running"]
        assert c.post("/api/sessions/current/cancel").status_code == 409
        history = {s["id"] for s in c.get(f"/api/patients/{patient['id']}").json()["sessions"]}
        listed = {r["id"] for r in c.get("/api/sessions").json()}
        # Kept on disk for a technician, with no COP result saved.
        report = c.get(f"/api/sessions/{sid}").json()
    assert history == {kept} and sid not in listed
    assert report["meta"]["status"] == "cancelled" and report["cop_tests"] == []
