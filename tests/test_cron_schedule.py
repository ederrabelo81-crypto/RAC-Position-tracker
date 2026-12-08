"""Dia previsto de um run agendado — e o RAC_DATA que o carrega até o registro.

Caso real (07/12/2026): o cron Tarde (17:00 UTC) da Amazon disparou às 05:34
UTC de 08/12 e o Fechamento (23:00 UTC) às 08:05 UTC de 08/12. Ambos foram
gravados como 08/12; o dia certo é 07/12.
"""

from datetime import date, datetime, timezone

import pytest

import main
from scrapers.dealers import DealerScraper
from utils.cron_schedule import dia_previsto_brt, main as cli
from utils.text import ENV_DATA, data_coleta


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


class TestDiaPrevistoBrt:
    def test_no_horario(self):
        assert dia_previsto_brt("7 11 * * *", _utc(2026, 12, 8, 11, 9)) == date(2026, 12, 8)

    def test_tarde_atrasada_passando_da_meia_noite(self):
        # 17:07 UTC de 07/12 disparado às 05:34 UTC de 08/12 (02:34 BRT).
        assert dia_previsto_brt("7 17 * * *", _utc(2026, 12, 8, 5, 34)) == date(2026, 12, 7)

    def test_fechamento_atrasado(self):
        assert dia_previsto_brt("7 23 * * *", _utc(2026, 12, 8, 8, 5)) == date(2026, 12, 7)

    def test_fechamento_no_horario_ja_e_outro_dia_utc_mas_mesmo_dia_brt(self):
        # 23:07 UTC = 20:07 BRT do MESMO dia.
        assert dia_previsto_brt("7 23 * * *", _utc(2026, 12, 7, 23, 30)) == date(2026, 12, 7)

    def test_abertura_atrasada_13h(self):
        assert dia_previsto_brt("7 11 * * *", _utc(2026, 12, 8, 0, 17)) == date(2026, 12, 7)

    def test_naive_e_lido_como_utc(self):
        assert dia_previsto_brt("7 17 * * *", datetime(2026, 12, 8, 5, 34)) == date(2026, 12, 7)

    @pytest.mark.parametrize("cron", ["*/5 * * * *", "7 11 * * 1-5", "7 25 * * *", "x 11 * * *", "7 11 *"])
    def test_cron_nao_diario_falha_alto(self, cron):
        with pytest.raises(ValueError):
            dia_previsto_brt(cron, _utc(2026, 12, 8))

    def test_cli(self, capsys):
        assert cli(["7 11 * * *"]) == 0
        assert len(capsys.readouterr().out.strip()) == 10
        assert cli([]) == 2


class TestDataColeta:
    def test_relogio_sem_env(self, monkeypatch):
        monkeypatch.delenv(ENV_DATA, raising=False)
        assert data_coleta(datetime(2026, 12, 8, 2, 34)) == date(2026, 12, 8)

    def test_env_vence_o_relogio(self, monkeypatch):
        monkeypatch.setenv(ENV_DATA, "2026-12-07")
        assert data_coleta(datetime(2026, 12, 8, 2, 34)) == date(2026, 12, 7)

    @pytest.mark.parametrize("valor", ["", "  ", "07/12/2026", "ontem", "20261207", "2026-W50-1"])
    def test_env_vazio_ou_invalido_cai_no_relogio(self, monkeypatch, valor):
        monkeypatch.setenv(ENV_DATA, valor)
        assert data_coleta(datetime(2026, 12, 8, 2, 34)) == date(2026, 12, 8)

    def test_registro_usa_o_dia_cravado(self, monkeypatch):
        monkeypatch.setenv(ENV_DATA, "2026-12-07")
        monkeypatch.setenv("RAC_TURNO", "Tarde")
        scraper = DealerScraper.__new__(DealerScraper)
        scraper.platform_name = "Frigelar"
        scraper._last_screenshot_busca = None
        rec = scraper._build_record(
            keyword="ar condicionado", keyword_category_map={},
            title="Ar Condicionado Midea 12000 BTUs",
            position_general=1, position_organic=1, position_sponsored=None,
            url_produto="https://www.frigelar.com.br/x/p",
        )
        assert rec["Data"] == "2026-12-07"
        assert rec["Turno"] == "Tarde"


class TestPlataformasZeradas:
    def test_dealer_generico_nunca_aparece(self):
        dealers = main._DEALER_KEYWORDS_MAP["Dealers"]
        com_dado = {"Magalu", *dealers}
        assert main._plataformas_zeradas(["magalu", "dealers"], com_dado) == []

    def test_nomeia_cada_dealer_sem_linha(self):
        dealers = main._DEALER_KEYWORDS_MAP["Dealers"]
        com_dado = {"Magalu"} | (set(dealers) - {"Carrefour", "Zenir"})
        zeradas = main._plataformas_zeradas(["ml", "magalu", "dealers"], com_dado)
        assert zeradas == ["Mercado Livre", "Carrefour", "Zenir"]
        assert "Dealer" not in zeradas

    def test_dealer_on_hold_nao_e_cobrado(self):
        from scrapers.dealers import DEALER_CONFIGS
        on_hold = {n for n, c in DEALER_CONFIGS.items() if c.get("on_hold")}
        assert on_hold  # Edimil, UnicaAR, TopMoveis
        zeradas = set(main._plataformas_zeradas(["dealers"], set()))
        assert not (zeradas & on_hold)
