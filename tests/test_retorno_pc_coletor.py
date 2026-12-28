"""Regressões da parada do PC coletor de 17–28/12/2026 e dos turnos longos."""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

import main
from scripts.build_seller_offer_daily import ajustar_dias
from scripts.disparar_amazon import ja_em_andamento, repo_do_remote
from scripts.poda_atrasada import poda_atrasada
from utils import dealer_health as dh
from utils import text

DIA = date(2026, 12, 29)
RAIZ = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _ambiente(monkeypatch):
    for nome in ("RAC_TURNO", "RAC_DATA", "RAC_JOB_ID", "RAC_DEALER_PAUSA"):
        monkeypatch.delenv(nome, raising=False)


class TestTurnoDoInicio:
    @pytest.mark.parametrize("inicio,fim,turno", [
        (datetime(2026, 12, 29, 8, 0), datetime(2026, 12, 29, 12, 18), "Abertura"),
        (datetime(2026, 12, 29, 20, 0), datetime(2026, 12, 30, 0, 27), "Fechamento"),
    ])
    def test_linha_tardia_fica_no_turno_e_no_dia_do_inicio(
        self, monkeypatch, inicio, fim, turno
    ):
        monkeypatch.setattr(text, "now_brt", lambda: inicio)
        with main._turno_do_inicio():
            assert text.get_turno(fim) == turno
            assert text.data_coleta(fim) == DIA
        assert "RAC_TURNO" not in os.environ and "RAC_DATA" not in os.environ

    def test_override_do_actions_tem_precedencia_e_sobrevive(self, monkeypatch):
        monkeypatch.setenv("RAC_TURNO", "Tarde")
        monkeypatch.setenv("RAC_DATA", "2026-12-28")
        monkeypatch.setattr(text, "now_brt", lambda: datetime(2026, 12, 29, 2, 0))
        with main._turno_do_inicio():
            assert text.get_turno() == "Tarde"
            assert text.data_coleta() == date(2026, 12, 28)
        assert os.environ["RAC_TURNO"] == "Tarde"

    def test_ambiente_volta_mesmo_com_excecao(self):
        with pytest.raises(RuntimeError):
            with main._turno_do_inicio():
                raise RuntimeError
        assert "RAC_TURNO" not in os.environ


class TestPausaDeDealers:
    def _estado(self, zeros, tentativa=DIA):
        return {"Zenir": {"zeros": zeros, "ultima_tentativa": tentativa.isoformat()}}

    def test_cronico_ja_tentado_hoje_pausa(self):
        assert dh.separar(["Dufrio", "Zenir"], self._estado(dh.LIMITE_ZEROS), DIA) == (
            ["Dufrio"], ["Zenir"])

    def test_cronico_volta_a_ser_tentado_no_dia_seguinte(self):
        estado = self._estado(dh.LIMITE_ZEROS, DIA - timedelta(days=1))
        assert dh.separar(["Zenir"], estado, DIA) == (["Zenir"], [])

    def test_abaixo_do_limite_nunca_pausa(self):
        assert dh.separar(["Zenir"], self._estado(dh.LIMITE_ZEROS - 1), DIA)[1] == []

    def test_dado_zera_a_contagem(self):
        novo = dh.registrar(self._estado(9), ["Zenir", "Dufrio"], {"Zenir"}, DIA)
        assert novo["Zenir"]["zeros"] == 0 and novo["Dufrio"]["zeros"] == 1

    def test_pane_geral_nao_conta_contra_os_sites(self):
        assert dh.registrar({}, ["Zenir", "Dufrio"], set(), DIA) == {}

    def test_arquivo_corrompido_tenta_todos(self, tmp_path):
        arquivo = tmp_path / "s.json"
        arquivo.write_text("{quebrado", encoding="utf-8")
        assert dh.carregar(arquivo) == {}
        dh.salvar(self._estado(3), arquivo)
        assert dh.carregar(arquivo) == self._estado(3)

    def test_so_em_run_agendado(self, monkeypatch):
        assert not dh.pausa_ligada()
        monkeypatch.setenv("RAC_JOB_ID", "local_manha")
        assert dh.pausa_ligada()
        monkeypatch.setenv("RAC_DEALER_PAUSA", "0")
        assert not dh.pausa_ligada()

    def test_main_pula_pausado_e_nao_o_chama_de_zerado(self, monkeypatch, tmp_path):
        monkeypatch.setenv("RAC_JOB_ID", "local_tarde")
        monkeypatch.setattr(main, "_DEALERS_EM_PAUSA", [])
        monkeypatch.setattr(dh, "carregar", lambda: self._estado(dh.LIMITE_ZEROS))
        assert "Zenir" not in main._dealers_do_turno(DIA)["Dealers"]
        assert main._DEALERS_EM_PAUSA == ["Zenir"]
        zeradas = main._plataformas_zeradas(["dealers"], set())
        assert "Zenir" not in zeradas and "Carrefour" in zeradas


class TestFatoDoSeller:
    PADRAO = [DIA - timedelta(days=i) for i in (2, 1, 0)]

    def test_recupera_a_lacuna_desde_o_ultimo_fato(self):
        dias = ajustar_dias(self.PADRAO, date(2026, 12, 15), date(2026, 12, 16), True)
        assert dias[0] == date(2026, 12, 16) and dias[-1] == DIA and len(dias) == 14

    def test_dia_ja_podado_de_coletas_nao_e_reprocessado(self):
        pedidos = [date(2026, 12, 20) + timedelta(days=i) for i in range(10)]
        dias = ajustar_dias(pedidos, date(2026, 12, 28), DIA, False)
        assert dias == [date(2026, 12, 28), DIA]

    def test_operacao_normal_nao_muda(self):
        assert ajustar_dias(self.PADRAO, self.PADRAO[0], DIA, True) == self.PADRAO

    def test_escolha_do_operador_nao_e_ampliada(self):
        assert ajustar_dias([DIA], date(2026, 12, 15), date(2026, 12, 16), False) == [DIA]

    def test_coletas_vazia_nao_toca_no_fato(self):
        assert ajustar_dias(self.PADRAO, None, DIA, True) == []


@pytest.mark.parametrize("ref,status,atrasada", [
    ("2026-12-29", "SUCCESS", False),
    ("2026-12-28", "SUCCESS", False),
    ("2026-12-27", "SUCCESS", True),
    ("2026-12-29", "FAILED", True),
])
def test_guarda_da_poda_na_nuvem(ref, status, atrasada):
    assert poda_atrasada([{"data_ref": ref, "status": status}], DIA) is atrasada


def test_disparo_da_amazon_nao_duplica():
    assert not ja_em_andamento(None)
    assert not ja_em_andamento({"status": "FAILED"})
    assert ja_em_andamento({"status": "STARTED"}) and ja_em_andamento({"status": "SUCCESS"})


@pytest.mark.parametrize("url", [
    "https://github.com/dono/RAC-Position-tracker.git\n",
    "git@github.com:dono/RAC-Position-tracker.git",
    "https://github.com/dono/RAC-Position-tracker",
])
def test_repo_do_remote(url):
    assert repo_do_remote(url) == "dono/RAC-Position-tracker"


def test_nuvem_materializa_antes_de_podar():
    yml = (RAIZ / ".github/workflows/manutencao_banco.yml").read_text(encoding="utf-8")
    assert yml.index("run: python scripts/build_seller") < yml.index("run: python scripts/history_cli")


def test_bat_do_turno_continua_crlf():
    bruto = (RAIZ / "scripts/local_scheduled_collect.bat").read_bytes()
    assert bruto.count(b"\n") == bruto.count(b"\r\n")
