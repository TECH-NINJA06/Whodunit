import pytest
from pydantic import ValidationError

from conftest import MANOR_PATH
from whodunit.cli import main
from whodunit.world.loader import InvalidWorldError, dump_world, load_world, save_world


def test_loads_from_path():
    world = load_world(MANOR_PATH)
    assert world.case.id == "c_manor_minimal"


def test_invalid_world_raises_with_every_violation(manor_data):
    manor_data["case"]["killer_id"] = "doctor"
    manor_data["events"][2]["witnesses"] = ["cook"]
    with pytest.raises(InvalidWorldError) as info:
        load_world(manor_data)
    codes = {v.code for v in info.value.violations}
    assert {"killer_absent_from_crime", "witness_cannot_see"} <= codes


def test_check_false_returns_unchecked_world(manor_data):
    manor_data["case"]["killer_id"] = "doctor"
    assert load_world(manor_data, check=False).case.killer_id == "doctor"


def test_schema_errors_are_pydantic_errors(manor_data):
    del manor_data["case"]
    with pytest.raises(ValidationError):
        load_world(manor_data)


def test_save_and_reload_round_trip(manor, tmp_path):
    path = tmp_path / "case.json"
    save_world(manor, path)
    assert load_world(path) == manor
    assert dump_world(load_world(path)) == dump_world(manor)


def test_cli_validate_ok(capsys):
    assert main(["validate", str(MANOR_PATH)]) == 0
    assert "OK" in capsys.readouterr().out


def test_cli_validate_reports_violations(manor_data, tmp_path, capsys):
    manor_data["case"]["killer_id"] = "doctor"
    path = tmp_path / "bad.json"
    path.write_text(__import__("json").dumps(manor_data), encoding="utf-8")
    assert main(["validate", str(path)]) == 1
    assert "killer_absent_from_crime" in capsys.readouterr().out


def test_cli_validate_missing_file():
    assert main(["validate", "does/not/exist.json"]) == 2
