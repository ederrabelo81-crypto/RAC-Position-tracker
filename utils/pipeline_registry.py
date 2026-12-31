"""
utils/pipeline_registry.py — Inventário canônico dos touch points de dado.

Este módulo responde, em código e num lugar só, à pergunta que estava
espalhada por seis arquivos de agendamento, três workflows e a cabeça do
analista: **o que precisa rodar, onde, a que horas, trazendo o quê, e o que
fazer quando não roda.**

Por que existe
--------------
Em agosto/2026 três falhas simultâneas passaram despercebidas por dias, e as
três compartilhavam a mesma causa estrutural — não havia contrato explícito de
execução:

* O import do PriceTrack (cron 09:00 UTC) começou às 19:18 UTC de 27/08. O
  briefing das 07:00 BRT leu preço de D-2 sem que nada avisasse: o job não
  falhou, ele simplesmente ainda não tinha rodado. Cron do GitHub Actions é
  *best effort* — a série de agosto mostra atrasos rotineiros de 15min a 3h e,
  naquele dia, de mais de 10h.
* Google Shopping vem zerado há ~1 mês com o `collect.yml` verde em todos os
  runs, porque plataforma sem resultado não derruba o job.
* A coleta da VM Oracle parou e nenhum arquivo do repositório sabia que aquela
  máquina existia.

Com o registro, "esperado" deixa de ser folclore e vira dado: o supervisor
(`scripts/pipeline_watch.py`) compara esperado × observado, o portão do
briefing (`scripts/briefing_gate.py`) sabe de quem depende, e a documentação
(`docs/MAPA_COLETAS.md`) é gerada da mesma fonte em vez de divergir dela.

Regra dura
----------
Toda plataforma coletada precisa estar em EXATAMENTE UM job como `dona`
(``plataformas``) e pode aparecer em quantos quiser como redundância
(``plataformas_redundantes``). Sem isso duas coisas quebram em silêncio: a
plataforma sem dono nunca é cobrada de ninguém (foi o caso dos dealers), e a
plataforma com dois donos gera alerta duplicado todo dia até o alerta virar
ruído. ``validar_registro()`` falha alto se a regra for violada, e o teste
``tests/test_pipeline_registry.py`` roda essa validação no CI.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Executores — QUEM roda. Cada um falha de um jeito diferente e se conserta
# de um jeito diferente; misturá-los num alerta só foi o que fez o watchdog
# gritar "4 plataformas críticas caíram" todo fim de semana em que o notebook
# ficava desligado.
# ---------------------------------------------------------------------------

EXEC_ACTIONS = "github_actions"
EXEC_VM = "oracle_vm"
EXEC_LOCAL = "pc_local"
EXEC_EXTERNO = "externo"


@dataclass(frozen=True)
class Executor:
    """Uma máquina (ou serviço) que executa jobs da pipeline.

    Attributes:
        id: Identificador estável usado no heartbeat.
        nome: Nome legível para alertas e documentação.
        onde_agendar: Onde o agendamento vive de fato.
        diagnostico: Comando que o analista roda para ver o que houve.
        ip: Natureza do IP — decide o que a máquina consegue coletar.
    """

    id: str
    nome: str
    onde_agendar: str
    diagnostico: str
    ip: str


EXECUTORES: Dict[str, Executor] = {
    EXEC_ACTIONS: Executor(
        id=EXEC_ACTIONS,
        nome="GitHub Actions",
        onde_agendar=".github/workflows/*.yml (bloco `on: schedule`)",
        diagnostico="Aba Actions do repositório → workflow → último run",
        ip="datacenter (bloqueado por ML, Magalu, Shopee e Casas Bahia)",
    ),
    EXEC_VM: Executor(
        id=EXEC_VM,
        nome="VM Oracle (Brazil East)",
        onde_agendar="crontab do usuário ubuntu (scripts/oracle_setup.sh)",
        diagnostico="ssh ubuntu@<vm> 'crontab -l; tail -50 ~/rac-position-tracker/logs/cron.log'",
        ip="datacenter BR (bloqueado por ML; Casas Bahia destrava com warm-up)",
    ),
    EXEC_LOCAL: Executor(
        id=EXEC_LOCAL,
        nome="PC coletor (Windows, IP residencial)",
        onde_agendar="Task Scheduler (scripts/setup_local_scheduler.ps1)",
        diagnostico="PowerShell -ExecutionPolicy Bypass -File scripts\\check_local_scheduler.ps1",
        ip="residencial + Chrome logado (único caminho para ML/Magalu/Shopee)",
    ),
    EXEC_EXTERNO: Executor(
        id=EXEC_EXTERNO,
        nome="Consumidor externo",
        onde_agendar="fora deste repositório",
        diagnostico="—",
        ip="—",
    ),
}


# ---------------------------------------------------------------------------
# Severidade — o que o alerta faz com a falha
# ---------------------------------------------------------------------------

#: Falha derruba o exit code do supervisor e vira alerta vermelho.
SEV_CRITICO = "critico"
#: Falha entra no relatório como aviso; só escala virando crônica.
SEV_IMPORTANTE = "importante"
#: Best-effort conhecido (ex.: Shopee sem proxy BR). Nunca vira vermelho sozinho.
SEV_TOLERANTE = "tolerante"


@dataclass(frozen=True)
class JobSpec:
    """Contrato de execução de um job da pipeline.

    Attributes:
        id: Identificador estável — é a chave do heartbeat, nunca renomeie sem
            migrar `pipeline_heartbeat.job_id`.
        nome: Nome legível.
        executor: Id em ``EXECUTORES``.
        gatilho: Arquivo/tarefa que dispara o job (workflow, cron, task).
        comando: O que ele executa, para o analista reproduzir na mão.
        horario_brt: (hora, minuto) BRT em que o job DEVERIA começar.
        dias: Dias da semana em que é esperado (0=segunda … 6=domingo).
        tolerancia_min: Minutos de atraso aceitos antes de reportar ATRASADO.
        deadline_min: Minutos após o horário em que a ausência vira NÃO
            EXECUTOU. Precisa caber antes de quem consome o dado — o do
            PriceTrack é curto de propósito: o briefing das 07:00 depende dele.
        destino: Tabela/artefato onde o dado deve aparecer.
        turno: Turno gravado em `coletas.turno` por este job ("Abertura" /
            "Fechamento"), ou None para jobs que não escrevem em `coletas`. A
            posse de uma plataforma é por (plataforma, turno): a mesma Amazon
            tem dono de manhã e dono à noite, e um buraco só de manhã precisa
            cobrar exatamente um job.
        plataformas: Plataformas de que este job é DONO (cobradas dele).
        plataformas_redundantes: Plataformas que ele também coleta, mas cuja
            ausência é cobrada de outro job.
        severidade: Ver SEV_*.
        remediacao: A frase que o alerta imprime — o comando exato, não "veja
            os logs".
        auto_heal: Comando idempotente que `scripts/pipeline_heal.py` pode
            executar sozinho. None = só humano resolve (ex.: VM desligada).
        workflow: Arquivo do workflow no Actions, quando o job é de lá. É o que
            `pipeline_heal.py` re-dispara — e só consegue com um PAT: eventos
            disparados pelo `GITHUB_TOKEN` do próprio run não criam novos runs
            (proteção anti-recursão do GitHub), então a cura por dispatch é
            opcional por desenho, nunca o único caminho.
        depende_de: Jobs cujo dado este job consome.
        observacao: Contexto que evita que alguém "conserte" o desenho errado.
    """

    id: str
    nome: str
    executor: str
    gatilho: str
    comando: str
    horario_brt: Tuple[int, int]
    dias: Tuple[int, ...]
    tolerancia_min: int
    deadline_min: int
    destino: str
    turno: Optional[str] = None
    plataformas: Tuple[str, ...] = ()
    plataformas_redundantes: Tuple[str, ...] = ()
    severidade: str = SEV_IMPORTANTE
    remediacao: str = ""
    auto_heal: Optional[str] = None
    workflow: Optional[str] = None
    depende_de: Tuple[str, ...] = ()
    observacao: str = ""

    @property
    def executor_nome(self) -> str:
        """Nome legível do executor (fallback para o id, se desconhecido)."""
        ex = EXECUTORES.get(self.executor)
        return ex.nome if ex else self.executor

    def esperado_em(self, dia: date) -> bool:
        """True se o job deveria rodar no dia informado."""
        return dia.weekday() in self.dias

    def inicio_esperado(self, dia: date) -> datetime:
        """Instante BRT em que o job deveria começar naquele dia."""
        hora, minuto = self.horario_brt
        return datetime(dia.year, dia.month, dia.day, hora, minuto)

    def limite_atraso(self, dia: date) -> datetime:
        """A partir daqui o job está ATRASADO."""
        return self.inicio_esperado(dia) + timedelta(minutes=self.tolerancia_min)

    def deadline(self, dia: date) -> datetime:
        """A partir daqui a ausência de batida é NÃO EXECUTOU."""
        return self.inicio_esperado(dia) + timedelta(minutes=self.deadline_min)


TODOS_OS_DIAS: Tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6)
DIAS_UTEIS: Tuple[int, ...] = (0, 1, 2, 3, 4)


# ---------------------------------------------------------------------------
# O registro
# ---------------------------------------------------------------------------
# Divisão de trabalho (o "porquê" de cada linha está em docs/MAPA_COLETAS.md):
#
#   PC local  → coletor de OFERTA/POSIÇÃO desde Set/2026. Roda ML, Magalu,
#               Casas Bahia, Google Shopping, Leroy, Shopee e os dealers em três
#               turnos: 8h (Abertura), 14h (Tarde) e 20h (Fechamento). É o único
#               caminho com IP residencial e Chrome logado, que ML/Magalu/Shopee
#               exigem — e concentrar isso nele evita o dado fantasma que a
#               coleta de marketplace em IP de datacenter produzia (0 linha com
#               cara de sucesso).
#   Actions   → dono do import do PriceTrack, do watchdog de dado E, desde
#               Set/2026, de um coletor Amazon-only (gh_amazon_*) nos mesmos três
#               turnos. A Amazon saiu do PC porque roda de IP de datacenter e a
#               leitura de buy box é cara (um PDP por item, toda execução):
#               isolá-la num job dedicado na nuvem deixa a varredura do PC leve e
#               dá ao seller_app a buy box da Amazon. O cron de marketplace do
#               collect.yml segue desligado — só a Amazon voltou ao Actions.
#   VM Oracle → desativada como coletora (o cron foi removido). O executor
#               permanece documentado em EXECUTORES caso volte a ser usado.
#
# Um turno = um dono. Cada (plataforma, turno) tem exatamente um job cobrado. A
# Amazon é cobrada dos três jobs gh_amazon_* (nuvem); as demais plataformas, dos
# três jobs locais. Nenhum par (plataforma, turno) tem dois donos, então não há
# redundância a declarar aqui — a resiliência de cada máquina vem dos seus três
# horários e do catch-up no logon (PC) ou do re-dispatch manual (Actions).
# ---------------------------------------------------------------------------

JOBS: Tuple[JobSpec, ...] = (
    # ── GitHub Actions ─────────────────────────────────────────────────────
    JobSpec(
        id="gh_pricetrack_d1",
        nome="Import PriceTrack D-1 → Supabase",
        executor=EXEC_ACTIONS,
        workflow="pricetrack_daily.yml",
        gatilho=".github/workflows/pricetrack_daily.yml",
        comando="python scripts/pricetrack_api_import.py --start D-1 --end D-1",
        horario_brt=(3, 20),
        dias=TODOS_OS_DIAS,
        # Tolerância larga porque o cron do Actions atrasa por desenho; o
        # deadline é o que importa e ele é CURTO: 06:30 BRT, meia hora antes
        # do briefing. Foi exatamente esta folga que faltou em 27/08.
        tolerancia_min=90,
        deadline_min=190,
        destino="pricetrack_daily",
        severidade=SEV_CRITICO,
        remediacao=(
            "Actions → PriceTrack Daily Import → Run workflow "
            "(ou: python scripts/pricetrack_api_import.py --start D-1 --end D-1 --force)"
        ),
        auto_heal="python scripts/pricetrack_api_import.py --start {d1} --end {d1}",
        observacao=(
            "O briefing das 07:00 BRT lê D-1 desta tabela. Cron do Actions é "
            "best effort: por isso a escada de 3 tentativas (03:20/04:20/05:20) "
            "e o portão pré-briefing às 06:30."
        ),
    ),
    JobSpec(
        id="gh_watchdog",
        nome="Watchdog diário (daily_status_check)",
        executor=EXEC_ACTIONS,
        workflow="watchdog.yml",
        gatilho=".github/workflows/watchdog.yml (cron 05:17 UTC; confere a véspera)",
        comando="python scripts/daily_status_check.py",
        horario_brt=(2, 17),
        dias=TODOS_OS_DIAS,
        tolerancia_min=300,
        # Vence 22:17, cobrado pelo supervisor das 22:35: em dez/2026 este cron
        # atrasou de 10,6 a 17,4 h em 5 de 20 execuções.
        deadline_min=1200,
        destino="alerta Telegram",
        severidade=SEV_IMPORTANTE,
        remediacao="Actions → Watchdog de Coleta → Run workflow",
        observacao=(
            "O vigia também bate ponto: um monitor que morre em silêncio é "
            "pior que monitor nenhum, porque ninguém desconfia do silêncio."
        ),
    ),
    JobSpec(
        id="gh_clima",
        nome="Radar meteorológico (Open-Meteo → clima_diario)",
        executor=EXEC_ACTIONS,
        workflow="clima_daily.yml",
        gatilho=".github/workflows/clima_daily.yml (cron 08:47 UTC)",
        comando="python scripts/clima_collect.py --notificar",
        horario_brt=(5, 47),
        dias=TODOS_OS_DIAS,
        tolerancia_min=120,
        deadline_min=360,
        destino="clima_diario",
        # Um dia perdido se recupera sozinho: cada rodada pede os últimos 10
        # dias. Por isso tolerante — nunca vermelho por si.
        severidade=SEV_TOLERANTE,
        remediacao=(
            "Actions → Radar Meteorológico → Run workflow "
            "(ou: python scripts/clima_collect.py)"
        ),
        auto_heal="python scripts/clima_collect.py",
        observacao=(
            "Open-Meteo é gratuito e sem antibot: roda bem do IP do Actions. "
            "O backfill histórico (desde 2016) é um disparo manual do mesmo "
            "workflow com backfill=true."
        ),
    ),
    JobSpec(
        id="gh_nubimetrics",
        nome="Sell-out ML (Nubimetrics MCP → nubi_*)",
        executor=EXEC_ACTIONS,
        workflow="nubimetrics_daily.yml",
        gatilho=".github/workflows/nubimetrics_daily.yml (cron 13:43 UTC)",
        comando="python -m nubimetrics.run_daily",
        horario_brt=(10, 43),
        dias=TODOS_OS_DIAS,
        tolerancia_min=120,
        deadline_min=480,
        # `nubi_*`: o supervisor sonda nubi_ranking_mensal + nubi_mercado_mensal
        # pelo carimbo `atualizado_em` do dia (pipeline_watch._contar_nubimetrics).
        destino="nubi_ranking_mensal + nubi_mercado_mensal (+ nubi_anuncios)",
        # Rankings são de mês fechado e a foto de anúncios é sobrescrita a cada
        # rodada: um dia perdido some na rodada seguinte. Tolerante.
        severidade=SEV_TOLERANTE,
        remediacao=(
            "Actions → Nubimetrics Sell-out → Run workflow "
            "(ou: python -m nubimetrics.run_daily)"
        ),
        # Sem auto_heal local: o guard não tem `mcp` nem NUBIMETRICS_API_KEY.
        # A cura é re-disparar o próprio workflow (campo `workflow`).
        auto_heal=None,
        observacao=(
            "MCP remoto da Nubimetrics (API key da conta Midea Brasil no secret "
            "NUBIMETRICS_API_KEY). Roda no Actions para não disputar o PC "
            "coletor. A Nubimetrics atualiza 1×/dia (D-1/D-2) — por isso depois "
            "das 10h BRT. Mapeamento: nubimetrics/catalog/MAPPING.md."
        ),
    ),
    # ── GitHub Actions — coletor Amazon-only (buy box via PDP) ─────────────
    # A Amazon roda de IP de datacenter (diferente de ML/Magalu/Shopee/Casas
    # Bahia) e a leitura de buy box é cara (um PDP por item, toda execução) —
    # por isso foi tirada da varredura do PC e virou um job dedicado na nuvem,
    # nos MESMOS três turnos. É a fonte da buy box da Amazon no seller_app.
    # RAC_TURNO e RAC_DATA cravam o turno e o DIA do cron (Actions atrasa —
    # 9–13h em 07/12/2026), então um run tardio não grava o turno/dia errado
    # nem bate ponto como o job errado. Minuto :07, fora do pico do :00.
    JobSpec(
        id="gh_amazon_abertura",
        nome="Coleta Amazon (buy box PDP) — turno Abertura (08:07)",
        executor=EXEC_ACTIONS,
        workflow="collect_amazon_sellers.yml",
        gatilho=".github/workflows/collect_amazon_sellers.yml (cron 11:07 UTC)",
        comando="RAC_TURNO=Abertura RAC_AMAZON_PDP_FRESH=1 python main.py --platforms amazon --pages 2",
        horario_brt=(8, 7),
        dias=TODOS_OS_DIAS,
        # Tolerância e deadline largos porque o cron do Actions é best effort
        # (atrasos rotineiros de 35–80 min). O turno gravado não sofre com isso
        # (RAC_TURNO o crava); o deadline só decide quando a AUSÊNCIA vira alerta.
        tolerancia_min=120,
        deadline_min=300,
        destino="coletas (Amazon, turno Abertura)",
        turno="Abertura",
        plataformas=("Amazon",),
        severidade=SEV_IMPORTANTE,
        remediacao=(
            "Actions → Coleta Amazon Sellers → Run workflow (turno Abertura) "
            "(ou: RAC_TURNO=Abertura RAC_AMAZON_PDP_FRESH=1 python main.py "
            "--platforms amazon --pages 2)"
        ),
        observacao=(
            "Buy box da Amazon só existe no PDP: este job abre o PDP de cada "
            "item, toda execução, sem cache (observação do dia). Alimenta o "
            "seller_app, que mede a buy box MUDANDO de dono."
        ),
    ),
    JobSpec(
        id="gh_amazon_tarde",
        nome="Coleta Amazon (buy box PDP) — turno Tarde (14:07)",
        executor=EXEC_ACTIONS,
        workflow="collect_amazon_sellers.yml",
        gatilho=".github/workflows/collect_amazon_sellers.yml (cron 17:07 UTC)",
        comando="RAC_TURNO=Tarde RAC_AMAZON_PDP_FRESH=1 python main.py --platforms amazon --pages 2",
        horario_brt=(14, 7),
        dias=TODOS_OS_DIAS,
        tolerancia_min=120,
        deadline_min=300,
        destino="coletas (Amazon, turno Tarde)",
        turno="Tarde",
        plataformas=("Amazon",),
        severidade=SEV_IMPORTANTE,
        remediacao=(
            "Actions → Coleta Amazon Sellers → Run workflow (turno Tarde) "
            "(ou: RAC_TURNO=Tarde RAC_AMAZON_PDP_FRESH=1 python main.py "
            "--platforms amazon --pages 2)"
        ),
    ),
    JobSpec(
        id="gh_amazon_fechamento",
        nome="Coleta Amazon (buy box PDP) — turno Fechamento (20:07)",
        executor=EXEC_ACTIONS,
        workflow="collect_amazon_sellers.yml",
        gatilho=".github/workflows/collect_amazon_sellers.yml (cron 23:07 UTC)",
        comando="RAC_TURNO=Fechamento RAC_AMAZON_PDP_FRESH=1 python main.py --platforms amazon --pages 2",
        horario_brt=(20, 7),
        dias=TODOS_OS_DIAS,
        tolerancia_min=120,
        deadline_min=300,
        destino="coletas (Amazon, turno Fechamento)",
        turno="Fechamento",
        plataformas=("Amazon",),
        severidade=SEV_IMPORTANTE,
        remediacao=(
            "Actions → Coleta Amazon Sellers → Run workflow (turno Fechamento) "
            "(ou: RAC_TURNO=Fechamento RAC_AMAZON_PDP_FRESH=1 python main.py "
            "--platforms amazon --pages 2)"
        ),
    ),
    # ── PC local (Windows) — coletor único de oferta/posição ───────────────
    # As três coletas do dia rodam a MESMA varredura completa (todas as
    # plataformas, todas as keywords, 2 páginas). Elas se distinguem só pelo
    # turno gravado, o que dá três fotos por dia da mesma competição de buy box.
    JobSpec(
        id="local_manha",
        nome="Coleta local — turno Abertura (08:00)",
        executor=EXEC_LOCAL,
        gatilho="Task Scheduler: RAC_Local_Manha (08:00 + catch-up no logon)",
        comando="scripts\\run_local_scheduled.bat manha",
        horario_brt=(8, 0),
        dias=TODOS_OS_DIAS,
        # Janela larga: a tarefa tem gatilho de logon justamente porque o
        # notebook pode estar desligado às 08:00. O deadline (11:00) fecha junto
        # com a janela do próprio local_scheduled_collect.bat (8–11h).
        tolerancia_min=120,
        deadline_min=180,
        destino="coletas (turno Abertura)",
        turno="Abertura",
        plataformas=(
            # Amazon saiu daqui em Set/2026: virou dono de um coletor Amazon-only
            # no GitHub Actions (gh_amazon_*), que abre o PDP de cada item para
            # ler a buy box (seller_app). Um turno = um dono, então ela não pode
            # constar nas duas máquinas.
            "Mercado Livre", "Magalu", "Casas Bahia",
            "Google Shopping", "Leroy Merlin", "Shopee", "dealers",
        ),
        severidade=SEV_CRITICO,
        remediacao=(
            "PowerShell -ExecutionPolicy Bypass -File scripts\\check_local_scheduler.ps1 "
            "(sessão vencida? python scripts/setup_local_profile.py --site magalu)"
        ),
        observacao=(
            "PC coletor é o ÚNICO dono de oferta/posição desde Set/2026. "
            "Notebook desligado é causa legítima e frequente: o supervisor "
            "reporta 'executor offline' (um alerta), não N plataformas críticas "
            "caídas (N alertas idênticos que ninguém mais lê)."
        ),
    ),
    JobSpec(
        id="local_tarde",
        nome="Coleta local — turno Tarde (14:00)",
        executor=EXEC_LOCAL,
        gatilho="Task Scheduler: RAC_Local_Tarde (14:00 + catch-up no logon)",
        comando="scripts\\run_local_scheduled.bat tarde",
        horario_brt=(14, 0),
        dias=TODOS_OS_DIAS,
        # Janela 12–17h (ver local_scheduled_collect.bat). Deadline às 17:00.
        tolerancia_min=120,
        deadline_min=180,
        destino="coletas (turno Tarde)",
        turno="Tarde",
        plataformas=(
            # Amazon saiu daqui em Set/2026: virou dono de um coletor Amazon-only
            # no GitHub Actions (gh_amazon_*), que abre o PDP de cada item para
            # ler a buy box (seller_app). Um turno = um dono, então ela não pode
            # constar nas duas máquinas.
            "Mercado Livre", "Magalu", "Casas Bahia",
            "Google Shopping", "Leroy Merlin", "Shopee",
            # dealers: 1×/dia, cobrados da manhã (utils/dealer_health.py).
        ),
        severidade=SEV_IMPORTANTE,
        remediacao="PowerShell -ExecutionPolicy Bypass -File scripts\\check_local_scheduler.ps1",
    ),
    JobSpec(
        id="local_noite",
        nome="Coleta local — turno Fechamento (20:00)",
        executor=EXEC_LOCAL,
        gatilho="Task Scheduler: RAC_Local_Noite (20:00 + catch-up no logon)",
        comando="scripts\\run_local_scheduled.bat noite",
        horario_brt=(20, 0),
        dias=TODOS_OS_DIAS,
        tolerancia_min=120,
        deadline_min=180,
        destino="coletas (turno Fechamento)",
        turno="Fechamento",
        plataformas=(
            # Amazon saiu daqui em Set/2026: virou dono de um coletor Amazon-only
            # no GitHub Actions (gh_amazon_*), que abre o PDP de cada item para
            # ler a buy box (seller_app). Um turno = um dono, então ela não pode
            # constar nas duas máquinas.
            "Mercado Livre", "Magalu", "Casas Bahia",
            "Google Shopping", "Leroy Merlin", "Shopee",
            # dealers: 1×/dia, cobrados da manhã (utils/dealer_health.py).
        ),
        severidade=SEV_IMPORTANTE,
        remediacao="PowerShell -ExecutionPolicy Bypass -File scripts\\check_local_scheduler.ps1",
    ),
    # ── PC local — materialização do fato com sujeito seller ───────────────
    # Roda DEPOIS da coleta, em todo turno (estágio C do local_scheduled_collect
    # .bat), reprocessando `coletas` do dia em `seller_offer_daily` /
    # `seller_coverage_daily` / `v_seller_buybox_share` — a base que o
    # seller_app (Track Position Seller) lê. É idempotente por data e roda
    # "ontem e hoje", então a materialização da noite fecha o dia inteiro (os 3
    # turnos locais + a Amazon do Actions, que pode ter chegado atrasada) e a
    # da manhã seguinte ainda recupera linhas de Amazon que caíram tarde.
    #
    # Sem batida de ponto era o mesmo modo de falha já documentado do
    # `bestsellers`: uma falha silenciosa do build congelava o painel (números
    # que não mudam com o range) e a Amazon nunca chegava ao ranking, sem alarme
    # nenhum. NÃO é dono de plataforma — não escreve em `coletas`, só a lê — por
    # isso `turno=None` e `plataformas=()`.
    JobSpec(
        id="local_seller_fact",
        nome="Materialização seller_offer_daily (Track Position Seller)",
        executor=EXEC_LOCAL,
        gatilho="scripts\\local_scheduled_collect.bat (estágio C, após cada turno)",
        comando="python scripts/build_seller_offer_daily.py --heartbeat",
        # Horário do checkpoint de cobrança: a materialização da NOITE, logo após
        # a coleta de Fechamento (20:00). As dos turnos da manhã/tarde batem o
        # mesmo job_id mais cedo (o supervisor usa a última batida do dia).
        horario_brt=(20, 30),
        dias=TODOS_OS_DIAS,
        tolerancia_min=150,
        deadline_min=300,
        destino="seller_offer_daily / seller_coverage_daily / v_seller_buybox_share",
        severidade=SEV_IMPORTANTE,
        depende_de=("local_noite", "gh_amazon_fechamento"),
        remediacao=(
            "python scripts/build_seller_offer_daily.py --desde <YYYY-MM-DD> "
            "(requer SUPABASE_KEY service_role; a chave anon grava nada em silêncio)"
        ),
        observacao=(
            "Consome `coletas` dos coletores locais E da Amazon do Actions. Se "
            "parar, o seller_app congela no último dia materializado: contagens "
            "não mudam com o range e a buy box da Amazon não aparece no ranking, "
            "sem erro na tela. Idempotente por data (RPC refresh_seller_offer_daily)."
        ),
    ),
    # ── PC local — poda da janela quente do Supabase (tier → Drive) ────────
    # O passo que FALTAVA até Set/2026. A arquitetura híbrida (docs/HISTORICO_
    # DRIVE.md) tem DUAS metades: (1) a escrita ao Drive, que roda a cada coleta
    # e sempre rodou; (2) a PODA do Supabase — apagar do banco o que já saiu da
    # janela quente (15 dias na época; 2 desde 22/09/2026) e está verificado no frio. A metade (2) era um
    # `history_cli.py tier --confirm` MANUAL, "mensal ou quando a cota apertar",
    # e nunca foi agendada. Resultado: o Supabase acumulou ~40 dias em vez de 15
    # e estourou a cota de 1,1 GB duas vezes (Jul e Set/2026) — o MESMO modo de
    # falha do bestsellers (dado gravado, mas sem job no registro ninguém cobra
    # a poda que não roda). Agora roda como estágio D do turno da NOITE.
    #
    # tier é seguro por construção: por dia lê do banco → grava a partição no
    # Drive → RELÊ o Parquet para conferir a contagem → só então apaga. Nunca
    # apaga um dia sem cópia fria confirmada. É idempotente e migra TODOS os
    # dias fora da janela (não só o do dia), então um pulo à noite é recuperado
    # na noite seguinte. NÃO é dono de plataforma (não escreve em `coletas`, só
    # poda) — por isso turno=None e plataformas=().
    JobSpec(
        id="local_tier_migration",
        nome="Poda Supabase → Drive (tier, janela quente RAC_HOT_WINDOW_DAYS)",
        executor=EXEC_LOCAL,
        gatilho=(
            "scripts\\local_scheduled_collect.bat (estágio D, após o turno da "
            "noite); reserva: .github/workflows/manutencao_banco.yml"
        ),
        comando="python scripts/history_cli.py tier --dataset all --confirm --heartbeat",
        # Depois da coleta de Fechamento (20:00) e da materialização do seller
        # (20:30). Roda 1x/dia: a poda não precisa dos três turnos.
        horario_brt=(20, 45),
        dias=TODOS_OS_DIAS,
        tolerancia_min=180,
        deadline_min=360,
        # `destino` NÃO pode começar com "coletas"/"pricetrack_daily"/"bestsellers":
        # `pipeline_watch._linhas_do_job` sondaria a contagem dessas tabelas como
        # se este fosse um job PRODUTOR de dado, e uma noite sem nada a migrar
        # (tier bate SUCCESS sem `rows_written`) cairia em SEM_DADO falso. Job de
        # MANUTENÇÃO: a batida SUCCESS/FAILED já diz tudo, sem sondar destino.
        destino=(
            "poda fora da janela quente: coletas + pricetrack_daily (2 dias) e "
            "seller_offer/coverage_daily (retenção própria, 30 dias) → histórico "
            "frio (Drive) + compactação de índice"
        ),
        severidade=SEV_IMPORTANTE,
        depende_de=("local_noite",),
        remediacao=(
            "python scripts/history_cli.py tier --dataset all --confirm "
            "(requer SUPABASE_KEY service_role; se o banco já está RESTRITO por "
            "cota, libere espaço primeiro no SQL Editor com scripts/retention_"
            "cleanup.sql + VACUUM FULL e rode o tier depois)"
        ),
        observacao=(
            "Se parar, o Supabase volta a crescer sem teto e reestora a cota — "
            "o dado NÃO se perde (a escrita ao Drive é independente e segue "
            "rodando), mas a REST inteira cai em 402 e a coleta para de gravar a "
            "janela quente. tier não roda com o banco restrito (a REST recusa "
            "até leitura): o primeiro desbloqueio é sempre manual pelo SQL "
            "Editor; daí em diante esta batida noturna mantém a janela quente "
            "(RAC_HOT_WINDOW_DAYS, 2 dias desde 22/09/2026). Desde 29/10/2026 "
            "também poda os fatos do seller_app na retenção própria "
            "(RAC_SELLER_RETENTION_DAYS, 30; era 62 até 07/11/2026) e compacta os índices pela RPC "
            "compactar_indices (migração 022) — sem ela o DELETE não devolve "
            "disco e a cota estourou com ~330 MB de dado (561 MB no total)."
        ),
    ),
    # ── PC local — Mais Vendidos (bestsellers) ──────────────────────────────
    # O MESMO modo de falha já documentado em CLAUDE.md: a coleta de Mais
    # Vendidos grava na tabela `bestsellers` na maioria dos dias, mas a tarefa
    # `RAC_Bestsellers` foi removida do Task Scheduler (scripts/setup_local_
    # scheduler.ps1 trata o nome como legado e a apaga se encontrar) e o job
    # nunca entrou neste registro — logo nenhuma batida de ponto e nenhuma
    # fonte é cobrada quando some. Foi assim que 7 das 20 fontes (dealers de
    # site próprio + Casas Bahia) ficaram mudas por meses sem alarme. Este job
    # não distingue QUAL fonte falhou dentro de `bestsellers` (a contagem é do
    # dia inteiro, não por plataforma) — só torna visível quando a coleta
    # INTEIRA não roda. É o primeiro degrau: sem ele, "Mercado Livre não está
    # coletando" só é descoberto quando alguém abre o painel na mão.
    JobSpec(
        id="local_bestsellers",
        nome="Coleta Mais Vendidos (bestsellers)",
        executor=EXEC_LOCAL,
        gatilho=(
            "scripts\\local_scheduled_collect.bat (estágio E, dia útil, após a "
            "coleta da manhã; RAC_BESTSELLERS_POS_MANHA=0 desliga)"
        ),
        comando="scripts\\collect_bestsellers.bat",
        # Cadência pretendida (CLAUDE.md): todo dia útil às 09:30 BRT, antes do
        # Amazon recalcular o ranking de hora em hora. Tolerância e deadline
        # generosos de propósito: sem tarefa fixa no agendador, cobrar minutos
        # de atraso produziria o mesmo "alerta que virou paisagem" do Google
        # Shopping — o que importa aqui é pegar o dia em que NINGUÉM rodou.
        horario_brt=(9, 30),
        dias=DIAS_UTEIS,
        tolerancia_min=210,
        deadline_min=570,
        destino="bestsellers",
        severidade=SEV_IMPORTANTE,
        remediacao=(
            "scripts\\collect_bestsellers.bat no PC coletor (ou "
            "python scripts/collect_bestsellers.py). Sessão do Mercado Livre "
            "vencida? python scripts/setup_local_profile.py --site mercadolivre "
            "— o gate fica registrado em logs/ml_gate_*.html"
        ),
        observacao=(
            "Roda encadeado, não em tarefa própria às 09:30: usa o mesmo Chrome "
            "da coleta das 08:00, que ainda está em curso nesse horário. Começa "
            "por volta de 11:30–12:30 e é pulado se a manhã terminar às 14h ou depois."
        ),
    ),
    # ── Consumidor externo ─────────────────────────────────────────────────
    JobSpec(
        id="briefing_0700",
        nome="Briefing das 07:00 (cenário de preço e performance)",
        executor=EXEC_EXTERNO,
        gatilho="agendamento fora deste repositório",
        comando="scripts/briefing_gate.py (portão de frescor antes de publicar)",
        horario_brt=(7, 0),
        dias=TODOS_OS_DIAS,
        tolerancia_min=60,
        deadline_min=180,
        destino="briefing publicado",
        severidade=SEV_CRITICO,
        depende_de=("gh_pricetrack_d1", "local_noite"),
        remediacao="python scripts/briefing_gate.py --json (diz se o dado de D-1 está fresco e o que falta)",
        observacao=(
            "Não é coletor: é o consumidor que sofreu o incidente de 27/08. "
            "Está no registro para que suas dependências sejam explícitas e "
            "verificáveis ANTES da publicação, e não descobertas no slide."
        ),
    ),
)


#: Índice por id — evita varrer a tupla em todo lookup.
JOBS_POR_ID: Dict[str, JobSpec] = {j.id: j for j in JOBS}

#: Plataformas conhecidas do `coletas` que NÃO são dealers. Usado para contar
#: dealers por exclusão, sem importar DEALER_CONFIGS (que arrasta Playwright).
MARKETPLACES: Tuple[str, ...] = (
    "Mercado Livre",
    "Amazon",
    "Magalu",
    "Casas Bahia",
    "Google Shopping",
    "Leroy Merlin",
    "Shopee",
    "Fast Shop",
)

#: Marcador de "o dono é o grupo de dealers", não uma plataforma nomeada.
PLATAFORMA_DEALERS = "dealers"

#: Chave usada em `config.ACTIVE_PLATFORMS` / `--platforms` → nome como o dado
#: é gravado em `coletas.plataforma`. Mora aqui (e não em
#: `scripts/daily_status_check.py`, onde nasceu) porque agora tem dois leitores:
#: o watchdog de dado e o supervisor de execução. Duas cópias divergiriam na
#: primeira plataforma nova, e a divergência seria silenciosa.
PLATFORM_KEY_TO_NOME: Dict[str, str] = {
    "ml":              "Mercado Livre",
    "amazon":          "Amazon",
    "magalu":          "Magalu",
    "google_shopping": "Google Shopping",
    "leroy":           "Leroy Merlin",
    "casasbahia":      "Casas Bahia",
    "shopee":          "Shopee",
    "fast":            "Fast Shop",
}


# ---------------------------------------------------------------------------
# Consultas sobre o registro
# ---------------------------------------------------------------------------

def jobs_do_dia(dia: date, incluir_externos: bool = False) -> List[JobSpec]:
    """Jobs esperados no dia informado.

    Args:
        dia: Dia BRT avaliado.
        incluir_externos: Se True, inclui consumidores (ex.: o briefing), que
            não batem ponto e por isso não entram na varredura padrão.

    Returns:
        Lista de jobs, na ordem do registro.
    """
    return [
        j for j in JOBS
        if j.esperado_em(dia)
        and (incluir_externos or j.executor != EXEC_EXTERNO)
    ]


def jobs_do_executor(executor: str) -> List[JobSpec]:
    """Todos os jobs de um executor, independentemente do dia."""
    return [j for j in JOBS if j.executor == executor]


def dono_da_plataforma(plataforma: str, turno: Optional[str] = None) -> Optional[JobSpec]:
    """Job cobrado quando uma plataforma some.

    Args:
        plataforma: Nome como gravado em ``coletas.plataforma``.
        turno: "Abertura"/"Fechamento". None devolve o primeiro dono
            encontrado — útil para mensagens genéricas, não para alertas.

    Returns:
        O JobSpec dono, ou None se a plataforma é órfã (o que
        ``validar_registro()`` reprova).
    """
    for job in JOBS:
        if plataforma in job.plataformas and (turno is None or job.turno == turno):
            return job
    return None


def plataformas_com_dono() -> Dict[Tuple[str, Optional[str]], str]:
    """Mapa (plataforma, turno) → id do job dono."""
    return {(p, j.turno): j.id for j in JOBS for p in j.plataformas}


def validar_registro() -> List[str]:
    """Verifica as invariantes do registro.

    Returns:
        Lista de problemas encontrados; vazia quando o registro está coerente.
        Chamado pelo teste do CI — invariante quebrada não deve chegar a
        produção, onde o sintoma seria alerta duplicado ou plataforma órfã.
    """
    problemas: List[str] = []

    vistos: Dict[str, str] = {}
    for job in JOBS:
        if job.id in vistos:
            problemas.append(f"id duplicado: {job.id}")
        vistos[job.id] = job.id

        if job.executor not in EXECUTORES:
            problemas.append(f"{job.id}: executor desconhecido '{job.executor}'")

        if job.severidade not in (SEV_CRITICO, SEV_IMPORTANTE, SEV_TOLERANTE):
            problemas.append(f"{job.id}: severidade inválida '{job.severidade}'")

        if job.deadline_min <= job.tolerancia_min:
            problemas.append(
                f"{job.id}: deadline_min ({job.deadline_min}) precisa ser maior "
                f"que tolerancia_min ({job.tolerancia_min}) — senão ATRASADO "
                "nunca é observável e todo atraso vira 'não executou'"
            )

        if not job.remediacao and job.executor != EXEC_EXTERNO:
            problemas.append(f"{job.id}: sem remediação — alerta sem saída é ruído")

        for dep in job.depende_de:
            if dep not in vistos and dep not in {j.id for j in JOBS}:
                problemas.append(f"{job.id}: depende de job inexistente '{dep}'")

        sobreposicao = set(job.plataformas) & set(job.plataformas_redundantes)
        if sobreposicao:
            problemas.append(
                f"{job.id}: plataforma em `plataformas` e `plataformas_redundantes` "
                f"ao mesmo tempo: {sorted(sobreposicao)}"
            )

    # Uma plataforma, um dono POR TURNO. A mesma Amazon é cobrada do job da
    # manhã no turno Abertura e do job da noite no Fechamento; o que não pode
    # existir é dois jobs cobrando o mesmo (plataforma, turno).
    donos: Dict[Tuple[str, Optional[str]], List[str]] = {}
    for job in JOBS:
        for plataforma in job.plataformas:
            donos.setdefault((plataforma, job.turno), []).append(job.id)
    for (plataforma, turno), ids in donos.items():
        if len(ids) > 1:
            problemas.append(
                f"plataforma '{plataforma}' (turno {turno or '—'}) tem "
                f"{len(ids)} donos ({', '.join(ids)}) — o buraco geraria um "
                "alerta por dono"
            )

    # Toda plataforma ativa em config.ACTIVE_PLATFORMS precisa de dono. É a
    # invariante que os dealers violavam: ligados no script da VM, ausentes de
    # qualquer expectativa, logo nunca cobrados de ninguém.
    try:
        from config import ACTIVE_PLATFORMS  # import tardio: evita ciclo
    except Exception:  # pragma: no cover - config sempre existe em produção
        ACTIVE_PLATFORMS = {}  # type: ignore[assignment]

    for chave, ativa in (ACTIVE_PLATFORMS or {}).items():
        if not ativa:
            continue
        nome = PLATFORM_KEY_TO_NOME.get(chave)
        com_dono = {p for p, _ in donos}
        if nome and nome not in com_dono:
            problemas.append(
                f"plataforma ativa '{nome}' não é cobrada de nenhum job — "
                "ninguém percebe quando ela some"
            )

    return problemas
