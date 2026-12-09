"""Evaluation of the invoice prompts with fictitious cases and a scripted model."""
from __future__ import annotations

import json
from datetime import datetime

import pytest

from mail_invoices import evaluation as ev
from mail_invoices.folders import ConfirmedExample, IncomingMessage
from mail_invoices.model_cases import (
    SYNTHETIC_DIR, CaseError, FieldCase, FolderCase, case_to_dict, load_cases, write_case,
)
from shared.local_model import LocalModelError

TEXT = (
    "FACTURA ELECTRONICA DE VENTA No. FE-1001\nFerreteria Ficticia SAS NIT 900000001\n"
    "Fecha de emision: 2026-03-15\nTotal a pagar: $ 1.250.000,00 COP"
)
FIELDS = FieldCase(
    "campos-1", "synthetic", "", TEXT,
    {"number": "FE-1001", "legal_name": "Ferretería Ficticia SAS", "issued": "2026-03-15",
     "amount": "1250000.00", "currency": "COP"},
)
MESSAGE = IncomingMessage("facturas@eps.example", "Factura FE-7", "EPS Ficticia", "Su factura de salud", (
    {"supplier": "EPS Ficticia", "descriptions": "Consulta", "evidence": ""},
))
FOLDER = FolderCase("carpeta-1", "synthetic", "", ("Hogar", "Salud"), MESSAGE, (), "Salud")


class FakeModel:
    def __init__(self, answer=None, folder="Salud"):
        self.answer = answer if answer is not None else {
            "number": "FE-1001", "legal_name": "Ferreteria Ficticia SAS", "issued": "2026-03-15",
            "amount": "1.250.000,00", "currency": "COP",
        }
        self.folder = folder
        self.calls = []

    def complete_json(self, system, user):
        self.calls.append(user)
        if "<documento>" in user:
            return self.answer
        return {"folder": self.folder, "reason": "Contenido"}


def test_every_field_found_in_the_text_and_approved_passes():
    score = ev.score_fields(FIELDS, FakeModel())
    assert score.passed and set(score.outcomes) == set(FIELDS.expected)


@pytest.mark.parametrize("answer,outcomes", [
    ({"number": "FE-1002"}, {"number": "rejected"}),  # not in the text: the app discards it
    ({"number": "FE 1001"}, {"number": "rejected"}),  # not a valid invoice number
    ({"number": None, "amount": ""}, {"number": "missing", "amount": "missing"}),
    ({"legal_name": "FERRETERIA FICTICIA SAS"}, {}),
    ({"issued": "2026-03-16"}, {"issued": "rejected"}),
    ({"amount": "1.250.000,00"}, {}),
])
def test_each_field_is_judged_like_the_app(answer, outcomes):
    full = {**FakeModel().answer, **answer}
    score = ev.score_fields(FIELDS, FakeModel(full))
    assert {field: outcome for field, outcome in score.outcomes.items() if outcome != "ok"} == outcomes


def test_a_value_found_in_the_text_but_not_approved_is_another_value():
    case = FieldCase("c", "synthetic", "", TEXT + "\nRemision 900000001", {"number": "FE-1001"})
    assert ev.score_fields(case, FakeModel({"number": "900000001"})).outcomes == {"number": "wrong"}
    other = FieldCase("d", "synthetic", "", TEXT, {"amount": "99.00", "issued": "2026-01-01", "legal_name": "Otra SAS"})
    outcomes = ev.score_fields(other, FakeModel()).outcomes
    assert outcomes == {"legal_name": "wrong", "issued": "wrong", "amount": "wrong"}


def test_the_supplier_name_is_compared_without_punctuation():
    case = FieldCase("e", "synthetic", "", "Factura de Almacenes Ficticios S.A. por 10", {"legal_name": "ALMACENES FICTICIOS S.A"})
    assert ev.score_fields(case, FakeModel({"legal_name": "Almacenes Ficticios S.A."})).passed


def test_an_answer_that_is_not_an_object_counts_as_missing():
    assert set(ev.score_fields(FIELDS, FakeModel([])).outcomes.values()) == {"missing"}


def test_folder_case_leaves_out_the_decision_on_the_same_message():
    own = ConfirmedExample(MESSAGE, "Hogar")
    score = ev.score_folder(FOLDER, FakeModel(), [own])
    assert score.passed and score.used_model
    sibling = ConfirmedExample(IncomingMessage("otro@eps.example", "Otra", "EPS Ficticia"), "Salud")
    score = ev.score_folder(FOLDER, FakeModel(folder="Hogar"), [sibling])
    assert score.passed and not score.used_model  # the person's decisions settle it


def test_the_own_decision_is_left_out_even_when_the_batch_filled_the_supplier():
    # Capture reads a PDF without the model; the batch saved the decision after Ollama named the supplier.
    captured = IncomingMessage("luz@empresa.example", "Factura FE-9", "", "Su factura", (
        {"supplier": "", "descriptions": "", "evidence": "Factura FE-9 Empresa Luz SAS"},
    ))
    decided = IncomingMessage("luz@empresa.example", "Factura FE-9", "Empresa Luz SAS", "Su factura", (
        {"supplier": "Empresa Luz SAS", "descriptions": "", "evidence": "Factura FE-9 Empresa Luz SAS"},
    ))
    case = FolderCase("carpeta-luz", "real", "", ("Hogar", "Salud"), captured, (), "Hogar")
    model = FakeModel(folder="Salud")
    score = ev.score_folder(case, model, [ConfirmedExample(decided, "Hogar")])
    assert not score.passed and "Empresa Luz SAS" not in model.calls[0].split("correo_nuevo")[0]


def test_evaluate_uses_decisions_only_for_real_cases_and_stops_on_ollama_failure():
    sibling = ConfirmedExample(IncomingMessage("otro@eps.example", "Otra", "EPS Ficticia"), "Hogar")
    real = FolderCase("carpeta-2", "real", "", ("Hogar", "Salud"), MESSAGE, (), "Salud")
    report = ev.evaluate([FIELDS, FOLDER, real], FakeModel(), "todos", "m", [sibling])
    assert [score.passed for score in report.folders] == [True, False]
    assert len(report.fields) == 1 and report.prompt_hash == ev.prompt_version()

    class Down:
        def complete_json(self, system, user):
            raise LocalModelError("Ollama caido")

    with pytest.raises(LocalModelError):
        ev.evaluate([FIELDS], Down(), "todos", "m")


def test_report_shows_rates_and_failures_without_invoice_text(tmp_path):
    folder_miss = FolderCase("carpeta-3", "synthetic", "", ("Hogar", "Salud"), MESSAGE, (), None)
    report = ev.evaluate([FIELDS, FOLDER, folder_miss], FakeModel({"number": "FE-1002"}), "sinteticos", "m")
    text = ev.format_report(report, None)
    assert "Campos de factura: 1 casos, 0 aprobados" in text and "number: descartado" in text
    assert "legal_name: sin respuesta" in text
    assert "Carpeta sugerida: 2 casos, 1 aprobados (con modelo: 1 de 2; por tus decisiones: 0 de 0)" in text
    assert "Falla carpeta-3: esperado ninguna, obtenido Salud" in text
    assert "Ferreteria" not in text and "FE-1002" not in text
    path = ev.save_report(tmp_path, report, datetime(2026, 12, 9, 10, 0, 0))
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert path.name == "20261209-100000-sinteticos.json" and saved["accuracy"]["number"] == "0%"
    assert [item["passed"] for item in saved["folders"]] == [True, False]
    assert ev.previous_report(tmp_path, "sinteticos") == saved
    better = ev.evaluate([FIELDS, FOLDER, folder_miss], FakeModel(folder=None), "sinteticos", "m")
    comparison = ev.format_report(better, saved)
    assert "campos-1: pasó a aprobar" in comparison and "carpeta-1: pasó a fallar" in comparison
    assert "carpeta-3: pasó a aprobar" in comparison
    assert "Sin cambios en los casos." in ev.format_report(report, saved)


def test_previous_report_skips_unreadable_files(tmp_path):
    assert ev.previous_report(tmp_path / "nada", "reales") is None
    (tmp_path / "20261130-000000-sinteticos.json").write_text("[]", encoding="utf-8")
    assert ev.previous_report(tmp_path, "sinteticos") is None
    (tmp_path / "20261201-000000-reales.json").write_text("{}", encoding="utf-8")
    (tmp_path / "20261202-000000-reales.json").write_text("no json", encoding="utf-8")
    (tmp_path / "20261203-000000-reales.json").write_text("[]", encoding="utf-8")
    assert ev.previous_report(tmp_path, "reales") == {}


def test_an_empty_report_has_no_rates():
    report = ev.Report("reales", "m", "h", [], [], 0.0)
    assert ev.field_accuracy([]) == {field: "-" for field in ("number", "legal_name", "issued", "amount", "currency")}
    assert ev.format_report(report, None).count("\n") == 0


# ---------------------------------------------------------------- case files


def test_cases_are_written_once_and_read_back(tmp_path):
    example = ConfirmedExample(MESSAGE, "Hogar")
    folder = FolderCase("carpeta-9", "real", "nota", ("Hogar", "Salud"), MESSAGE, (example,), None)
    for case in (FIELDS, folder):
        assert write_case(tmp_path, case)
        assert not write_case(tmp_path, case)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["campos-campos-1.json", "carpeta-carpeta-9.json"]
    assert load_cases(tmp_path) == [FIELDS, folder]
    assert load_cases(tmp_path / "nada") == []


def test_the_synthetic_cases_are_valid():
    cases = load_cases(SYNTHETIC_DIR)
    assert any(isinstance(case, FieldCase) for case in cases) and any(isinstance(case, FolderCase) for case in cases)
    assert all(case.origin == "synthetic" for case in cases)


def _broken(base: dict, **changes) -> dict:
    data = json.loads(json.dumps(base))
    for key, value in changes.items():
        if value is ...:
            data.pop(key)
        else:
            data[key] = value
    return data


FIELD_FILE = case_to_dict(FIELDS)
FOLDER_FILE = case_to_dict(FOLDER)
MESSAGE_FILE = FOLDER_FILE["message"]


@pytest.mark.parametrize("data,reason", [
    ([], "faltan claves"),
    (_broken(FIELD_FILE, origin="otro"), "origin"),
    (_broken(FIELD_FILE, id=3), "id debe ser texto"),
    (_broken(FIELD_FILE, extra=1), "claves desconocidas"),
    (_broken(FIELD_FILE, expected={}), "expected debe traer"),
    (_broken(FIELD_FILE, expected={"otro": "x"}), "expected debe traer"),
    (_broken(FIELD_FILE, expected={"issued": "ayer"}), "issued o expected.amount"),
    (_broken(FIELD_FILE, expected={"amount": "mucho"}), "issued o expected.amount"),
    (_broken(FIELD_FILE, expected={"amount": "NaN"}), "issued o expected.amount"),
    (_broken(FIELD_FILE, expected={"currency": "USD"}), "currency"),
    (_broken(FIELD_FILE, text=None), "text debe ser texto"),
    (_broken(FIELD_FILE, kind="otro"), "kind"),
    (_broken(FOLDER_FILE, extra=1), "claves desconocidas"),
    (_broken(FOLDER_FILE, folders=[]), "folders"),
    (_broken(FOLDER_FILE, examples=[{"folder": "Salud"}]), "examples"),
    (_broken(FOLDER_FILE, expected={"folder": "Salud", "x": 1}), "solo folder"),
    (_broken(FOLDER_FILE, expected={"folder": "Otra"}), "una de folders"),
    (_broken(FOLDER_FILE, message={"sender": "x"}), "message debe traer"),
    (_broken(FOLDER_FILE, message={**MESSAGE_FILE, "invoices": [{"supplier": "x"}]}), "message.invoices"),
    (_broken(FOLDER_FILE, message={**MESSAGE_FILE, "body": 1}), "message.body"),
])
def test_an_invalid_case_file_stops_with_its_name(tmp_path, data, reason):
    (tmp_path / "caso.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(CaseError, match=f"caso.json.*{reason}"):
        load_cases(tmp_path)


def test_an_unreadable_case_file_stops_with_its_name(tmp_path):
    (tmp_path / "roto.json").write_text("{", encoding="utf-8")
    with pytest.raises(CaseError, match="roto.json.*JSON"):
        load_cases(tmp_path)
