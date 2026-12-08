import json
from dataclasses import replace

import pytest

from monthly_close.model_cases import SYNTHETIC_DIR, CaseError, case_preferences, load_cases, write_case


def test_synthetic_cases_load_with_the_shared_context():
    cases = load_cases(SYNTHETIC_DIR)
    assert len(cases) >= 2 and all(c.origin == "synthetic" and c.confirmed for c in cases)
    assert all(case_preferences(c).approved_senders == [c.mail.sender] for c in cases)
    assert all(c.mail.sender.endswith("@example.test") for c in cases)


def test_a_case_round_trips_and_is_never_overwritten(tmp_path):
    case = load_cases(SYNTHETIC_DIR)[0]
    assert write_case(tmp_path, case) is True
    assert write_case(tmp_path, replace(case, note="otra")) is False
    assert load_cases(tmp_path) == [case]


def _case(**changes) -> str:
    raw = {
        "id": "x", "origin": "real", "confirmed": False, "note": "", "owner": "",
        "mail": {"sender": "a@example.test", "subject": "s", "received": "r", "body": "CUERPO"},
        "context": {}, "expected": {"outcome": "events", "events": []},
    }
    raw.update(changes)
    return json.dumps(raw)


@pytest.mark.parametrize("broken", [
    "{no json CUERPO",
    '{"id": "x", "body": "CUERPO"}',
    _case(confirmed="si"),
    _case(expected={"outcome": "otro", "events": []}),
    _case(expected={"outcome": "queued", "events": []}),
])
def test_a_broken_case_names_its_file_without_the_body(tmp_path, broken):
    (tmp_path / "roto.json").write_text(broken, encoding="utf-8")
    with pytest.raises(CaseError, match="roto.json") as error:
        load_cases(tmp_path)
    assert "CUERPO" not in str(error.value)


def test_a_missing_folder_has_no_cases(tmp_path):
    assert load_cases(tmp_path / "no-existe") == []
