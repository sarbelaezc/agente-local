from __future__ import annotations

from shared.run_log import console, report_stop, run_log


def test_a_console_line_reaches_the_terminal_but_never_the_log(tmp_path, capsys):
    with run_log(tmp_path, "serve") as path:
        console("Código: 1234 5678")
        print("visible y guardado")
    assert "Código: 1234 5678" in capsys.readouterr().err
    text = path.read_text(encoding="utf-8")
    assert "1234 5678" not in text and "visible y guardado" in text


def test_a_stop_names_the_last_frames_of_the_given_packages_only(capsys):
    try:
        raise ValueError("sin datos")
    except ValueError as exc:
        report_stop(exc, {"monthly_close"})  # this test's frame lives in tests/shared
        report_stop(exc, {"shared"})
    err = capsys.readouterr().err.splitlines()
    assert err[0] == "Detenido: sin datos" and err[1] == "Detenido: sin datos"
    assert err[2].startswith("Punto de parada: test_run_log.py:")
