"""O PC coletor não pode dormir no meio do turno (incidente de 01/01/2027)."""
from pathlib import Path

import pytest

from utils import keep_awake as ka

RAIZ = Path(__file__).resolve().parent.parent


@pytest.fixture
def windows(monkeypatch):
    chamadas, saidas = [], []
    monkeypatch.setattr(ka.sys, "platform", "win32")
    monkeypatch.setattr(ka, "_definir_estado", lambda f: chamadas.append(f) or True)
    monkeypatch.setattr(ka.atexit, "register", saidas.append)
    return chamadas, saidas


def test_pede_e_libera_no_fim(windows):
    chamadas, saidas = windows
    assert ka.manter_acordado() is True
    assert chamadas == [0x80000001]
    saidas[0]()
    assert chamadas[1:] == [0x00000001, 0x80000000]


def test_falha_nao_derruba(windows, monkeypatch):
    def _quebra(_flags):
        raise OSError("sem kernel32")

    monkeypatch.setattr(ka, "_definir_estado", _quebra)
    assert ka.manter_acordado() is False


def test_recusa_do_windows_e_informada(windows, monkeypatch):
    avisos = []
    monkeypatch.setattr(ka, "_definir_estado", lambda _f: False)
    monkeypatch.setattr(ka.logger, "warning", avisos.append)
    assert ka.manter_acordado() is False
    assert "recusou" in avisos[0]
    assert windows[1] == []


def test_fora_do_windows_nao_faz_nada(windows, monkeypatch):
    monkeypatch.setattr(ka.sys, "platform", "linux")
    assert ka.manter_acordado() is False
    assert windows == ([], [])


@pytest.mark.skipif(ka.sys.platform != "win32", reason="API só existe no Windows")
def test_api_real_do_windows():
    assert ka.manter_acordado() is True


@pytest.mark.parametrize("programa", [
    "main.py",
    "scripts/upload_csv.py",
    "scripts/collect_bestsellers.py",
    "scripts/build_seller_offer_daily.py",
    "scripts/history_cli.py",
])
def test_todo_estagio_do_turno_pede(programa):
    assert "manter_acordado()" in (RAIZ / programa).read_text(encoding="utf-8")
