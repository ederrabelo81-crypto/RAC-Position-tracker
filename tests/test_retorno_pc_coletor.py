"""Regressões da parada do PC coletor de 17–28/12/2026 e dos turnos longos."""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

import main
from scripts import build_seller_offer_daily as fato
from scripts import disparar_amazon as amazon
from scripts.build_seller_offer_daily import ajustar_dias
from scripts.disparar_amazon import ja_em_andamento, repo_do_remote
from scripts.poda_atrasada import JOBS, poda_atrasada
from utils import dealer_health as dh
from utils import heartbeat, text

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
        assert "RAC_TURNO" not in os.environ and "RAC_DATA" not in os.environ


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

    def test_com_dado_hoje_so_volta_amanha(self):
        assert dh.separar(["Zenir"], self._estado(0), DIA) == ([], ["Zenir"])
        assert dh.separar(["Zenir"], self._estado(0), DIA + timedelta(days=1)) == (["Zenir"], [])

    def test_manha_perdida_e_recuperada_a_tarde(self):
        # Sem coleta de manhã, a última tentativa é de ontem: tenta todos.
        ontem = self._estado(0, DIA - timedelta(days=1))
        assert dh.separar(["Zenir", "Dufrio"], ontem, DIA)[0] == ["Zenir", "Dufrio"]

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
    batidas = [{"job_id": j, "data_ref": ref, "status": status} for j in JOBS]
    assert poda_atrasada(batidas, DIA) is atrasada


def test_fato_atrasado_tambem_aciona_a_nuvem():
    poda = {"job_id": "local_tier_migration", "data_ref": "2026-12-29", "status": "SUCCESS"}
    assert poda_atrasada([poda], DIA)


def test_livro_ausente_so_e_vazio_para_quem_nao_apaga(monkeypatch):
    class _Client:
        def table(self, _):
            raise RuntimeError("relation \"pipeline_heartbeat\" does not exist")

    monkeypatch.setattr("utils.supabase_client._get_client", lambda: _Client())
    assert heartbeat.batidas_periodo(DIA, DIA, ["x"]) == []
    with pytest.raises(heartbeat.LivroRazaoIndisponivel):
        heartbeat.batidas_periodo(DIA, DIA, ["x"], exigir_tabela=True)


def test_buraco_podado_no_meio_nao_e_reprocessado(monkeypatch):
    class _Args:
        so_sync, data, desde = False, None, "2026-12-25"

    feitos = []
    pedidos = [date(2026, 12, d) for d in (25, 26, 27, 28)]
    monkeypatch.setattr(fato, "sincronizar_referencias", lambda c: None)
    monkeypatch.setattr(fato, "_dias", lambda a: pedidos)
    monkeypatch.setattr(fato, "_dia_extremo", lambda c, t, recente: pedidos[0])
    monkeypatch.setattr(fato, "_tem_coleta", lambda c, d: d.day != 26)
    monkeypatch.setattr(fato, "materializar", lambda c, d: feitos.append(d.day) or 1)
    assert fato._executar(None, _Args()) == 3
    assert feitos == [25, 27, 28]


def test_lacuna_antiga_ja_podada_vira_aviso(monkeypatch):
    class _Args:
        so_sync, data, desde = False, None, None

    avisos = []
    extremos = {"coletas": date(2026, 12, 27), "seller_offer_daily": date(2026, 12, 24)}
    monkeypatch.setattr(fato, "sincronizar_referencias", lambda c: None)
    monkeypatch.setattr(fato, "_dias", lambda a: [date(2026, 12, d) for d in (27, 28, 29)])
    monkeypatch.setattr(fato, "_dia_extremo", lambda c, t, recente: extremos[t])
    monkeypatch.setattr(fato, "_tem_coleta", lambda c, d: True)
    monkeypatch.setattr(fato, "materializar", lambda c, d: 1)
    monkeypatch.setattr(fato.logger, "warning", avisos.append)
    assert fato._executar(None, _Args()) == 3
    assert "2026-12-24, 2026-12-25, 2026-12-26" in avisos[0]


def test_disparo_da_amazon_nao_duplica():
    agora = datetime(2026, 12, 29, 17, 0, tzinfo=timezone.utc)
    assert not ja_em_andamento(None, agora)
    assert not ja_em_andamento({"status": "FAILED"}, agora)
    assert ja_em_andamento({"status": "SUCCESS"}, agora)
    assert ja_em_andamento({"status": "STARTED", "started_at": "2026-12-29T13:30:00-03:00"}, agora)
    morto = {"status": "STARTED", "started_at": "2026-12-29T08:00:00-03:00"}
    assert not ja_em_andamento(morto, agora)


def test_livro_fora_do_ar_nao_impede_o_disparo(monkeypatch):
    def _quebra(*_):
        raise heartbeat.LivroRazaoIndisponivel("fora")

    disparos = []
    monkeypatch.setenv("RAC_GH_PAT", "x")
    monkeypatch.setenv("GITHUB_REPOSITORY", "dono/repo")
    monkeypatch.setattr(heartbeat, "ultimas_batidas", _quebra)
    monkeypatch.setattr(
        "scripts.pipeline_heal._dispatch_workflow",
        lambda wf, inputs: disparos.append(inputs["turno"]),
    )
    assert amazon.main(["manha"]) == 0
    assert disparos == ["Abertura"]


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
    assert bruto.count(b"\n") == bruto.count(b"\r\n") > 0


class TestStatusDiarioComDealers1xDia:
    def _linhas(self, counts):
        from scripts import daily_status_check as ds
        rows, _ = ds._build_report("2026-12-29", None, counts)
        return {(r["platform"], r["turno"]) for r in rows}

    def test_dealer_so_e_cobrado_de_manha(self):
        linhas = self._linhas({})
        assert ("Bemol", "Abertura") in linhas
        assert ("Bemol", "Tarde") not in linhas and ("Magalu", "Tarde") in linhas

    def test_recuperacao_a_tarde_aparece(self):
        from scripts import daily_status_check as ds
        rows, _ = ds._build_report("2026-12-29", None, {("Bemol", "Tarde"): 18})
        [bemol] = [r for r in rows if (r["platform"], r["turno"]) == ("Bemol", "Tarde")]
        assert (bemol["count"], bemol["status"]) == (18, "PASS")


def test_watchdog_confere_o_dia_que_fechou():
    """Dia pelo cron, não pelo relógio, e o mesmo horário que o contrato cobra."""
    import re

    from utils.pipeline_registry import JOBS

    yml = (RAIZ / ".github/workflows/watchdog.yml").read_text(encoding="utf-8")
    minuto, hora = map(int, re.search(r"cron: '(\d+) (\d+) \* \* \*'", yml).groups())
    [job] = [j for j in JOBS if j.id == "gh_watchdog"]
    assert ((hora - 3) % 24, minuto) == job.horario_brt
    assert 'PREVISTO=$(python -m utils.cron_schedule "$CRON")' in yml
    assert 'ARGS="--data $(date -d "$PREVISTO -1 day" +%F)"' in yml
    # As duas batidas de ponto ficam no dia do agendamento.
    assert yml.count('${PREVISTO:+--data "$PREVISTO"}') == 2
    # Check pulado (passo anterior quebrou) não pode virar SUCCESS no livro-razão.
    assert "success|failure) STATUS=SUCCESS" in yml and "*) STATUS=FAILED" in yml
