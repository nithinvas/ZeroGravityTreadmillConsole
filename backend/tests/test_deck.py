"""The deck's load-cell spacing: a machine setting, used for the centre of pressure."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_decompose import walker
from tests.test_operation import PROFILE, RATE
from treadmill.deck import DEFAULT_LENGTH_M, DEFAULT_WIDTH_M, DeckStore
from treadmill.gait.decompose import StreamingDecomposer, decompose


def test_a_new_machine_uses_the_default_and_says_so(tmp_path: Path) -> None:
    g = DeckStore(tmp_path / "deck.json").geometry
    assert (g.length_m, g.width_m) == (DEFAULT_LENGTH_M, DEFAULT_WIDTH_M)
    assert g.is_default and g.to_dict()["length_cm"] == 78.0


def test_a_setting_is_kept_across_restarts(tmp_path: Path) -> None:
    DeckStore(tmp_path / "deck.json").set(0.72, 0.41)
    g = DeckStore(tmp_path / "deck.json").geometry
    assert (g.length_m, g.width_m) == (0.72, 0.41)
    assert not g.is_default and g.set_at


@pytest.mark.parametrize("length,width", [(0.1, 0.4), (3.0, 0.4), (0.7, 0.05), (0.7, 2.0)])
def test_typing_mistakes_are_refused(tmp_path: Path, length: float, width: float) -> None:
    store = DeckStore(tmp_path / "deck.json")
    with pytest.raises(ValueError):
        store.set(length, width)
    assert store.geometry.is_default


def test_a_damaged_file_falls_back_to_the_default(tmp_path: Path) -> None:
    (tmp_path / "deck.json").write_text("{not json", encoding="utf-8")
    assert DeckStore(tmp_path / "deck.json").geometry.is_default
    (tmp_path / "deck.json").write_text(json.dumps({"length_m": 9, "width_m": 0.4}), encoding="utf-8")
    assert DeckStore(tmp_path / "deck.json").geometry.is_default


def test_the_spacing_reaches_the_foot_split() -> None:
    # The split weighs the two axes by how far apart the feet are on each, so
    # the spacing matters to it as well as to every centimetre figure.
    t, cells, _ = walker()
    a = decompose(t, cells)
    same = decompose(t, cells, deck_length_m=DEFAULT_LENGTH_M, deck_width_m=DEFAULT_WIDTH_M)
    other = decompose(t, cells, deck_length_m=0.60, deck_width_m=0.40)
    assert [s.left_kg for s in a.samples] == [s.left_kg for s in same.samples]
    assert [s.left_kg for s in a.samples] != [s.left_kg for s in other.samples]
    feet = StreamingDecomposer(deck_length_m=0.60, deck_width_m=0.40)
    assert feet.deck == {"deck_length_m": 0.60, "deck_width_m": 0.40}


def test_the_api_sets_it_records_it_with_each_session_and_refuses_mid_session(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from treadmill.api.app import create_app
    from treadmill.device.simulator import SimulatedBoard
    from treadmill.logs import setup_logging
    from treadmill.service import Console, ConsoleConfig

    setup_logging(tmp_path / "logs", console=False)
    console = Console(SimulatedBoard(rate_hz=RATE), ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=RATE))
    console.profile = PROFILE
    with TestClient(create_app(console)) as c:
        assert c.get("/api/deck").json()["is_default"] is True
        r = c.post("/api/deck", json={"length_cm": 70, "width_cm": 42})
        assert r.status_code == 200 and r.json()["length_cm"] == 70.0
        assert c.post("/api/deck", json={"length_cm": 5, "width_cm": 42}).status_code == 400
        r = c.post("/api/sessions", json={"patient_name": "Asha", "without_treadmill": True, "body_weight_kg": 70})
        assert r.status_code == 200, r.text
        session = console.sessions.active
        assert session is not None and session.feet.deck == {"deck_length_m": 0.70, "deck_width_m": 0.42}
        assert c.post("/api/deck", json={"length_cm": 75, "width_cm": 42}).status_code == 409
        meta = json.loads((session.directory / "session.json").read_text())
        assert meta["deck"] == {"length_m": 0.70, "width_m": 0.42}
        c.post("/api/sessions/current/stop", json={})
