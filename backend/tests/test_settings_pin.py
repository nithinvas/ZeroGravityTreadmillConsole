"""One PIN for the machine, only for Settings."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from treadmill import cli
from treadmill.api.app import create_app
from treadmill.belt.controller import TreadmillController
from treadmill.belt.link import SimulatedTreadmill
from treadmill.device.simulator import SimulatedBoard
from treadmill.logs import setup_logging
from treadmill.people.settings_pin import SettingsPin, WrongPin
from treadmill.people.store import PeopleError
from treadmill.service import Console, ConsoleConfig


def test_the_first_pin_is_set_freely_and_changing_it_needs_the_old_one(tmp_path: Path) -> None:
    pin = SettingsPin(tmp_path / "settings-pin.json")
    assert not pin.is_set()
    with pytest.raises(WrongPin):
        pin.check("4417")
    pin.set("4417")
    pin.check("4417")
    with pytest.raises(WrongPin):
        pin.set("5528", current="0000")
    pin.set("5528", current="4417")
    pin.check("5528")
    assert "4417" not in (tmp_path / "settings-pin.json").read_text()


@pytest.mark.parametrize("weak", ["12", "1111", "12ab", "123456789"])
def test_a_weak_pin_is_refused(tmp_path: Path, weak: str) -> None:
    with pytest.raises(PeopleError):
        SettingsPin(tmp_path / "p.json").set(weak)


def test_guessing_is_locked_out(tmp_path: Path) -> None:
    pin = SettingsPin(tmp_path / "p.json")
    pin.set("4417")
    for _ in range(5):
        with pytest.raises(WrongPin):
            pin.check("0000")
    with pytest.raises(WrongPin, match="Too many"):
        pin.check("4417")


def test_through_the_api(tmp_path: Path) -> None:
    setup_logging(None, console=False)
    console = Console(SimulatedBoard(rate_hz=500.0), ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=500.0),
                      TreadmillController(SimulatedTreadmill(broadcast_s=0.2)))
    with TestClient(create_app(console)) as c:
        assert c.get("/api/settings-pin").json() == {"set": False}
        assert c.post("/api/settings-pin", json={"pin": "1111"}).status_code == 400
        assert c.post("/api/settings-pin", json={"pin": "4417"}).status_code == 200
        assert c.get("/api/settings-pin").json() == {"set": True}
        assert c.post("/api/settings-pin/check", json={"pin": "0000"}).status_code == 401
        assert c.post("/api/settings-pin/check", json={"pin": "4417"}).status_code == 200
        # Somebody without the PIN cannot replace it.
        assert c.post("/api/settings-pin", json={"pin": "5528"}).status_code == 401
        assert c.post("/api/settings-pin", json={"pin": "5528", "current": "4417"}).status_code == 200


def test_a_forgotten_pin_is_cleared_at_the_machine(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    SettingsPin(tmp_path / "settings-pin.json").set("4417")
    assert cli.main(["settings-pin", "--clear", "--data-dir", str(tmp_path)]) == 0
    assert "cleared" in capsys.readouterr().out
    assert not SettingsPin(tmp_path / "settings-pin.json").is_set()
