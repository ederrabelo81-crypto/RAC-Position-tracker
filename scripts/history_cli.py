"""
scripts/history_cli.py — CLI do histórico frio (Parquet no Drive/disco).

Subcomandos
-----------
    stats       Dias, linhas e tamanho do histórico
    import-csv  Carrega CSVs de coleta no histórico (recuperação de artifacts)
    tier        Migra do Supabase para o histórico o que saiu da janela quente
    export      Gera um CSV/relatório a partir do histórico (frio + quente)

Exemplos
--------
    # Onde está o histórico e o que ele já tem
    python scripts/history_cli.py stats

    # Recupera os dias que o Supabase recusou (CSVs baixados dos artifacts).
    # O curinga funciona em qualquer shell: quem expande é o próprio CLI,
    # porque PowerShell/cmd entregam o padrão literal ao Python.
    python scripts/history_cli.py import-csv output/rac_monitoramento_*.csv

    # Migração: grava no histórico tudo com mais de 15 dias (sem apagar ainda)
    python scripts/history_cli.py tier
    # ... e agora apaga do Supabase o que já foi verificado no histórico
    python scripts/history_cli.py tier --confirm

    # A maior tabela do banco é pricetrack_daily — migre-a junto para manter
    # o projeto dentro do plano free. `--dataset all` cobre coletas,
    # pricetrack e os fatos do seller_app (estes na retenção PRÓPRIA,
    # RAC_SELLER_RETENTION_DAYS, não na janela quente) e, ao fim, compacta os
    # índices inchados (RPC compactar_indices, migração 022).
    python scripts/history_cli.py tier --dataset all --confirm

    # Só os fatos do seller_app (seller_offer_daily + seller_coverage_daily)
    python scripts/history_cli.py tier --dataset seller --dry-run

    # Relatório de um período qualquer, atravessando frio + quente
    python scripts/history_cli.py export --start 2026-01-01 --end 2026-07-25 \\
        -o reports/historico.csv
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from loguru import logger

_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(_ROOT))

from utils.history import (  # noqa: E402
    DATASET_COLETAS,
    DATASET_PRICETRACK,
    DATASET_SELLER_COVERAGE,
    DATASET_SELLER_OFFER,
    HistoryBackendError,
    HistoryStoreError,
    LocalBackend,
    get_store,
    history_dir,
    hot_window_days,
    hot_window_start,
    parse_key,
    read_coletas,
    seller_retention_days,
    seller_retention_start,
    write_records,
)

_SUPABASE_PAGE = 1000


class TierSpec(NamedTuple):
    """Como migrar um dataset: de qual tabela, por qual coluna de data.

    `coletas` e `pricetrack_daily` têm nomes de coluna de data diferentes
    (`data` vs `collection_date`), e é só isso que separa as duas migrações —
    o resto do fluxo (ler → gravar → reler → apagar) é idêntico.

    Attributes:
        dataset: Nome do dataset no histórico (subpasta no Drive).
        table: Tabela de origem no Supabase.
        date_col: Coluna de data usada para recortar o dia.
        order_cols: Ordem total e estável para paginar o dia. Os fatos do
            seller não têm `id`: a chave primária composta faz esse papel —
            sem ordem total, `range()` pode repetir ou pular linha entre
            páginas e a contagem da verificação deixaria de significar algo.
        retencao_propria: ``True`` = o corte vem de `seller_retention_start`
            (fato derivado, retenção maior); ``False`` = janela quente.
    """

    dataset: str
    table: str
    date_col: str
    order_cols: Tuple[str, ...] = ("id",)
    retencao_propria: bool = False


# Este dicionário é a lista do que o `tier` apaga do banco. `coletas` e
# `pricetrack_daily` saem quando deixam a janela quente (2 dias,
# docs/RETORNO_SUPABASE.md). `seller_offer_daily`/`seller_coverage_daily` são
# fatos DERIVADOS de `coletas` e têm RETENÇÃO PRÓPRIA, maior (30 dias,
# `utils.history.seller_retention_days`), para o `seller_app` manter série de
# buy box com `coletas` guardando só 2 dias. Cortá-las pela janela quente
# deixaria o painel do lojista com 2 dias — por isso `retencao_propria=True`.
# Até 29/10/2026 elas não tinham poda nenhuma: 47 dias somavam 243 MB e o banco
# passou da cota (561 MB contra 500).
_TIER_SPECS: Dict[str, TierSpec] = {
    DATASET_COLETAS: TierSpec(DATASET_COLETAS, "coletas", "data"),
    DATASET_PRICETRACK: TierSpec(DATASET_PRICETRACK, "pricetrack_daily", "collection_date"),
    DATASET_SELLER_OFFER: TierSpec(
        DATASET_SELLER_OFFER, "seller_offer_daily", "data",
        order_cols=("turno", "plataforma", "offer_key", "seller_canonical"),
        retencao_propria=True,
    ),
    DATASET_SELLER_COVERAGE: TierSpec(
        DATASET_SELLER_COVERAGE, "seller_coverage_daily", "data",
        order_cols=("turno", "plataforma"),
        retencao_propria=True,
    ),
}

#: Grupo `--dataset seller`: os dois fatos do seller_app, sempre juntos (a aba
#: 🩺 Cobertura não pode cobrir uma janela diferente da do share).
DATASET_GRUPO_SELLER = "seller"

#: Tabelas que o `tier` compacta ao fim de uma passada com `--confirm`. Tem de
#: bater com a lista branca de `compactar_indices` (migração 022) — o teste
#: `tests/test_tier_seller_retention.py` confere as duas.
_TABELAS_COMPACTAR: Tuple[str, ...] = (
    "coletas", "pricetrack_daily", "seller_offer_daily", "seller_coverage_daily",
    # Janela móvel do sell-out diário Nubimetrics (migração 024) — a poda é do
    # nubimetrics.import_export, mas o índice também incha com o DELETE.
    "nubi_vendas_diarias_agg", "nubi_vendas_diarias_anuncio",
)


def _parse_day(raw: str) -> date:
    """Converte ``YYYY-MM-DD`` em ``date`` (erro de CLI se inválido)."""
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"data inválida: {raw!r} — use o formato YYYY-MM-DD"
        ) from exc


# ---------------------------------------------------------------------------
# stats
# ---------------------------------------------------------------------------
def cmd_stats(args: argparse.Namespace) -> int:
    """Imprime um panorama do histórico: backend, dias e volume."""
    store = get_store()
    logger.info(f"Backend: {store.backend.describe}")
    logger.info(f"Cache/dir local: {history_dir()}")
    logger.info(f"Janela quente (Supabase): {hot_window_days()} dias")

    keys = store.backend.list(DATASET_COLETAS)
    if not keys:
        logger.warning("Histórico vazio — nenhuma partição em 'coletas'.")
        return 0

    days = sorted({p["day"] for p in map(parse_key, keys) if p})
    logger.success(
        f"{len(keys)} partição(ões) · {len(days)} dia(s) · "
        f"{days[0].isoformat()} → {days[-1].isoformat()}"
    )

    if args.detail:
        df = store.read(DATASET_COLETAS)
        if not df.empty:
            por_dia = df.groupby("data").size()
            logger.info(f"Total de linhas: {len(df):,}")
            logger.info(f"Média por dia:   {por_dia.mean():,.0f}")
            if "plataforma" in df.columns:
                for plat, qtd in df["plataforma"].value_counts().items():
                    logger.info(f"  {plat}: {qtd:,}")

    # Buracos na série ajudam a decidir o que reimportar dos artifacts.
    faltando = [
        (days[0] + timedelta(days=i)).isoformat()
        for i in range((days[-1] - days[0]).days + 1)
        if (days[0] + timedelta(days=i)) not in set(days)
    ]
    if faltando:
        logger.warning(f"Dias sem partição no intervalo: {', '.join(faltando)}")
    return 0


# ---------------------------------------------------------------------------
# import-csv
# ---------------------------------------------------------------------------
def _derive_run_id(csv_path: Path) -> str:
    """run_id do CSV: o da coleta (arquivo ``.run_id`` ao lado), senão UUID5.

    Com o id da coleta, a partição reimportada cai na MESMA chave
    (``data=…__run-<id>``) que o `main.py` já gravou, em vez de criar uma
    segunda cópia do turno no histórico — ver `utils/run_sidecar.py`.
    Reimportar continua idempotente nos dois casos.
    """
    from utils.run_sidecar import resolve_run_id

    return resolve_run_id(csv_path)[0]


def cmd_import_csv(args: argparse.Namespace) -> int:
    """Carrega CSVs de coleta no histórico frio.

    É o caminho de recuperação quando o Supabase recusou a gravação: os CSVs
    dos artifacts do GitHub Actions entram no histórico sem passar pelo banco.
    """
    from scripts.upload_csv import _load_csv  # reaproveita aliases de coluna
    from utils.cli_args import expand_paths

    store = get_store()
    total = 0
    falhas = 0

    # PowerShell/cmd não expandem curingas — sem isto, `import-csv
    # output\rac_*.csv` no PC coletor morria com "Arquivo não encontrado".
    arquivos, sem_match = expand_paths(args.csv_files)
    for padrao in sem_match:
        logger.error(f"Nenhum arquivo casou com o padrão: {padrao}")
        falhas += 1

    for path in arquivos:
        if not path.exists():
            logger.error(f"Arquivo não encontrado: {path}")
            falhas += 1
            continue

        records = _load_csv(path)
        if not records:
            logger.warning(f"{path.name}: 0 registros — pulado.")
            continue

        run_id = args.run_id or _derive_run_id(path)
        if args.dry_run:
            logger.info(
                f"[DRY-RUN] {path.name}: {len(records)} registros, "
                f"run_id={run_id[:8]}"
                + (" (+ espelho do CSV no Drive)" if args.mirror else "")
            )
            total += len(records)
            continue

        keys = write_records(records, run_id=run_id, store=store)
        if not keys:
            logger.error(f"{path.name}: nenhuma partição gravada.")
            falhas += 1
            continue
        logger.success(f"{path.name}: {len(records)} linhas → {len(keys)} partição(ões)")
        total += len(records)

        # Backfill do CSV cru: o Parquet não abre no Excel nem volta por
        # upload_csv.py. Falha no espelho não invalida a partição já gravada.
        if args.mirror:
            from utils.history.csv_mirror import mirror_csv_to_drive
            if not mirror_csv_to_drive(path):
                logger.warning(f"{path.name}: partição gravada, espelho do CSV não.")

    logger.success(f"Total: {total:,} registros · {falhas} arquivo(s) com falha.")
    return 1 if falhas else 0


# ---------------------------------------------------------------------------
# tier
# ---------------------------------------------------------------------------
def _fetch_day(client: Any, day: date, spec: TierSpec = _TIER_SPECS[DATASET_COLETAS]) -> List[Dict[str, Any]]:
    """Lê todas as linhas de um dia, paginando o teto do PostgREST.

    Args:
        client: Cliente Supabase autenticado.
        day: Dia a ler.
        spec: Tabela/coluna de data do dataset (default: ``coletas``).
    """
    rows: List[Dict[str, Any]] = []
    offset = 0
    while True:
        query = client.table(spec.table).select("*").eq(spec.date_col, day.isoformat())
        for col in spec.order_cols:
            query = query.order(col, desc=False)
        resp = query.range(offset, offset + _SUPABASE_PAGE - 1).execute()
        batch = resp.data or []
        rows.extend(batch)
        if len(batch) < _SUPABASE_PAGE:
            return rows
        offset += _SUPABASE_PAGE


def _distinct_days_before(
    client: Any,
    cutoff: date,
    spec: TierSpec = _TIER_SPECS[DATASET_COLETAS],
) -> List[date]:
    """Dias com linhas anteriores a ``cutoff`` na tabela do dataset.

    O PostgREST não tem DISTINCT, então partimos do dia mais antigo e
    contamos por dia — barato (`head=True` não traz linhas).
    """
    resp = (
        client.table(spec.table)
        .select(spec.date_col)
        .order(spec.date_col, desc=False)
        .limit(1)
        .execute()
    )
    if not resp.data:
        return []
    first_raw = resp.data[0].get(spec.date_col)
    first = datetime.strptime(str(first_raw)[:10], "%Y-%m-%d").date()

    days: List[date] = []
    cursor = first
    while cursor < cutoff:
        count = (
            client.table(spec.table)
            .select(spec.date_col, count="exact", head=True)
            .eq(spec.date_col, cursor.isoformat())
            .execute()
        ).count or 0
        if count:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _tier_datasets(args: argparse.Namespace) -> List[TierSpec]:
    """Resolve `--dataset` para a lista de specs a migrar.

    `getattr` com default mantém compatível quem constrói o Namespace à mão
    (testes e chamadas programáticas anteriores ao flag).
    """
    escolha = getattr(args, "dataset", DATASET_COLETAS)
    if escolha == "all":
        return list(_TIER_SPECS.values())
    if escolha == DATASET_GRUPO_SELLER:
        return [_TIER_SPECS[DATASET_SELLER_OFFER], _TIER_SPECS[DATASET_SELLER_COVERAGE]]
    return [_TIER_SPECS[escolha]]


#: Antes desta hora (BRT) a poda ainda pertence ao dia do turno da NOITE.
#: O turno das 20:00 é a varredura completa e termina por volta de 00:40; o
#: estágio D (esta poda) roda logo depois, já no dia seguinte do relógio.
_VIRADA_OPERACIONAL_HORA = 6


def _dia_operacional(agora: Optional[datetime] = None) -> date:
    """Dia de referência da janela quente: o dia do TURNO, não o do relógio.

    Incidente de 24/11/2026: a poda rodou às 00:43, `date.today()` já era o
    dia seguinte e o corte avançou um dia. Em `coletas` sumia o D-2 (o
    briefing das 06:15 perdia todo delta D-1 vs D-2) e em `pricetrack_daily`,
    cujo D-1 só é importado de manhã, sumia o ÚNICO dia da tabela — o briefing
    lia a tabela vazia e o Painel Comercial por SKU não era regravado.

    Args:
        agora: Momento de referência (default: ``now_brt()``).

    Returns:
        A data de ``agora``; antes das ``_VIRADA_OPERACIONAL_HORA`` horas, a
        véspera.

    Example:
        >>> _dia_operacional(datetime(2026, 11, 24, 0, 43))
        datetime.date(2026, 11, 23)
    """
    if agora is None:
        from utils.text import now_brt

        agora = now_brt()
    if agora.hour < _VIRADA_OPERACIONAL_HORA:
        return agora.date() - timedelta(days=1)
    return agora.date()


def _spec_cutoff(spec: TierSpec, args: argparse.Namespace) -> date:
    """Primeiro dia que FICA no banco para este dataset.

    `--cutoff` só vale para a janela quente: aplicado a um fato do seller, um
    `--cutoff` pensado para `coletas` cortaria o painel do lojista junto.
    """
    if spec.retencao_propria:
        return seller_retention_start()
    return args.cutoff or hot_window_start(_dia_operacional())


def _latest_day(client: Any, spec: TierSpec) -> Optional[date]:
    """Dia mais recente com linha na tabela do dataset (``None`` se vazia)."""
    resp = (
        client.table(spec.table)
        .select(spec.date_col)
        .order(spec.date_col, desc=True)
        .limit(1)
        .execute()
    )
    if not resp.data:
        return None
    raw = resp.data[0].get(spec.date_col)
    return datetime.strptime(str(raw)[:10], "%Y-%m-%d").date() if raw else None


def _preserva_dia_mais_recente(days: List[date], latest: Optional[date]) -> List[date]:
    """Tira da lista de poda o dia mais recente da tabela.

    Regra dura: a janela quente nunca fica VAZIA. Uma fonte que chega com
    atraso (PriceTrack D-1 entra de manhã, o cron do Actions atrasa horas)
    não pode ter o seu último dia apagado antes de o seguinte aterrissar —
    tabela vazia é lida como "sem preço" por todo consumidor do banco.

    Args:
        days: Dias que sairiam do banco (todos anteriores ao corte).
        latest: Dia mais recente presente na tabela.

    Returns:
        ``days`` sem ``latest``.
    """
    if latest is None:
        return days
    return [d for d in days if d != latest]


def _compactar_indices(client: Any) -> bool:
    """Reconstrói os índices inchados das tabelas podadas (RPC, migração 022).

    `DELETE` não devolve disco, e o autovacuum não encolhe índice: em
    29/10/2026 `pricetrack_daily` tinha 2 dias (20 MB de heap) sob 111 MB de
    índice, e o banco passou da cota com só ~330 MB de dado. A RPC só
    reindexa tabela cujo índice passou de 1,25× o heap, então a noite comum
    custa uma consulta de tamanho por tabela. Uma chamada por tabela: cada uma
    é uma transação, e o lock do REINDEX dura só aquela tabela.

    Returns:
        ``True`` se todas as tabelas responderam; ``False`` se alguma falhou.
    """
    ok = True
    for tabela in _TABELAS_COMPACTAR:
        try:
            resp = client.rpc("compactar_indices", {"p_tabela": tabela}).execute()
        except Exception as exc:
            logger.error(
                f"Compactação de índices de {tabela} falhou ({exc}) — sem ela o "
                "espaço do DELETE fica preso no índice. Migração 022 aplicada? "
                "(docs/migrations/022_compactar_indices.sql)"
            )
            ok = False
            continue
        rel = resp.data if isinstance(resp.data, dict) else {}
        if rel.get("reindexada"):
            logger.success(
                f"{tabela}: índices {rel.get('indices_antes')} → "
                f"{rel.get('indices_depois')} (heap {rel.get('heap')}) · "
                f"banco {rel.get('banco')}"
            )
        else:
            logger.info(
                f"{tabela}: índices {rel.get('indices_antes', '?')} para heap "
                f"{rel.get('heap', '?')} — sem inchaço, nada a reconstruir."
            )
    return ok


def cmd_tier(args: argparse.Namespace) -> int:
    """Migra do Supabase para o histórico o que saiu da janela quente.

    Fluxo por dia: lê do banco → grava a partição → **verifica** relendo o
    Parquet → só então apaga do banco (e apenas com ``--confirm``).

    Com ``--dataset all`` roda o mesmo fluxo para `coletas` e
    `pricetrack_daily`. Uma falha num dataset não impede o outro de migrar —
    o código de saída agrega os dois.

    Com ``--heartbeat`` a execução bate ponto no livro-razão (job
    ``local_tier_migration``): STARTED na entrada, SUCCESS ao fim limpo,
    FAILED quando algum dia falha (rc=1) ou o banco está restrito por cota
    (rc=2). É o que faz a AUSÊNCIA da poda virar alarme no `pipeline_watch`
    — sem isso o Supabase volta a crescer sem teto e ninguém é cobrado, o
    mesmo modo de falha que estourou a cota em Jul e Set/2026.
    """
    if not getattr(args, "heartbeat", False):
        return _cmd_tier_run(args)

    # "Nada a migrar" (banco já em 15 dias) é o estado SAUDÁVEL — não pode
    # virar PARTIAL. Por isso o contexto não recebe `rows`: `batida` só marca
    # PARTIAL quando rows==0, e rows=None cai em SUCCESS. Um rc!=0 é sinalizado
    # levantando dentro do bloco, para a batida terminal ser FAILED; o rc real
    # é preservado e devolvido ao chamador.
    from utils.heartbeat import batida

    class _TierIncompleto(RuntimeError):
        def __init__(self, rc: int):
            self.rc = rc
            super().__init__(f"tier terminou com rc={rc}")

    try:
        with batida("local_tier_migration") as ctx:
            rc = _cmd_tier_run(args)
            if rc == 2:
                ctx["detail"] = "Supabase restrito por cota (402) — tier não rodou"
            elif rc == 1:
                # rc=1 cobre vários caminhos (falha ao listar dias antes de
                # migrar, backend local sem Drive, ou dia(s) com falha). Detalhe
                # genérico para o pipeline_watch não diagnosticar "parcial" quando
                # nada chegou a migrar.
                ctx["detail"] = "Tier falhou (rc=1) — dias não confirmados permanecem no Supabase"
            if rc != 0:
                raise _TierIncompleto(rc)
    except _TierIncompleto as falha:
        return falha.rc
    return 0


def _cmd_tier_run(args: argparse.Namespace) -> int:
    """Corpo do `tier`: resolve os datasets e migra cada um. Ver `cmd_tier`."""
    from utils.supabase_client import _get_client

    client = _get_client()
    if client is None:
        logger.error("Supabase não configurado — defina SUPABASE_URL/SUPABASE_KEY.")
        return 1

    specs = _tier_datasets(args)
    if any(not spec.retencao_propria for spec in specs):
        logger.info(
            f"Janela quente: {hot_window_days()} dias — migrando tudo anterior a "
            f"{(args.cutoff or hot_window_start(_dia_operacional())).isoformat()} "
            f"(dia operacional {_dia_operacional().isoformat()})."
        )
    if any(spec.retencao_propria for spec in specs):
        logger.info(
            f"Retenção do seller_app: {seller_retention_days()} dias — migrando "
            f"tudo anterior a {seller_retention_start().isoformat()}."
        )

    piores = 0
    for indice, spec in enumerate(specs):
        if len(specs) > 1:
            logger.info(f"── Dataset '{spec.dataset}' ({spec.table}) ──")
        rc = _tier_one(client, spec, args, _spec_cutoff(spec, args))
        # Cota restrita (2) é o diagnóstico mais acionável — preserva-o sobre
        # o genérico (1) quando os dois aparecem.
        piores = 2 if 2 in (piores, rc) else max(piores, rc)
        if rc == 2 and indice < len(specs) - 1:
            # 2 é "banco bloqueado por fora" (cota do Supabase OU somente-
            # leitura do Aiven) — o PRÓXIMO dataset bateria na mesma parede.
            # Prosseguir só refaria write_day+verificação à toa antes de
            # descobrir isso de novo.
            logger.warning(
                f"Banco bloqueado — pulando o(s) {len(specs) - indice - 1} "
                "dataset(s) restante(s) desta passada."
            )
            break

    # Compacta só quando houve poda de verdade e o banco aceita escrita. Sem
    # ela o espaço do DELETE fica dentro dos índices e a cota volta a estourar
    # com o mesmo volume de dado.
    if args.confirm and not args.dry_run and piores != 2:
        if not _compactar_indices(client):
            piores = max(piores, 1)
    return piores


def _tier_one(
    client: Any,
    spec: TierSpec,
    args: argparse.Namespace,
    cutoff: date,
) -> int:
    """Executa a migração de um único dataset. Ver `cmd_tier`."""
    from utils.supabase_client import is_aiven_read_only_error, is_quota_restricted_error

    try:
        days = _distinct_days_before(client, cutoff, spec)
    except Exception as exc:
        if is_quota_restricted_error(exc):
            logger.error(
                "Supabase RESTRITO por cota (HTTP 402): a API REST recusa até "
                "leitura, então a migração não pode rodar por aqui. Libere "
                "espaço primeiro pelo SQL Editor (scripts/retention_cleanup.sql) "
                "e rode este comando depois."
            )
            return 2
        logger.error(f"[{spec.dataset}] Falha listando dias a migrar: {exc}")
        return 1

    if days and not spec.retencao_propria:
        try:
            latest = _latest_day(client, spec)
        except Exception as exc:
            # Sem saber qual é o último dia, apagar pode esvaziar a tabela.
            logger.error(f"[{spec.dataset}] Falha lendo o dia mais recente: {exc}")
            return 1
        restantes = _preserva_dia_mais_recente(days, latest)
        if len(restantes) < len(days):
            logger.warning(
                f"[{spec.dataset}] {latest} é o dia mais recente da tabela — fica "
                "no banco até o dia seguinte chegar (a janela quente nunca esvazia)."
            )
        days = restantes

    if not days:
        logger.success(
            f"[{spec.dataset}] Nada a migrar — só há dias da janela quente."
        )
        return 0

    logger.info(f"[{spec.dataset}] {len(days)} dia(s) a migrar: {days[0]} → {days[-1]}")
    store = get_store()

    # Guarda P1 — só apaga do Supabase se a cópia fria for o DRIVE. Sem
    # GDRIVE_FOLDER_ID o store cai em LocalBackend, e a verificação
    # (write_day → read) aconteceria só no disco DESTA máquina, que "some com o
    # host" (docs/HISTORICO_DRIVE.md). Nesse estado, apagar troca perda de cota
    # por perda de dado — o próprio risco que a coleta noturna --confirm poderia
    # automatizar. Então migramos para o disco (a cópia local é preservada) mas
    # NÃO apagamos, e o run termina em falha para o pipeline_watch cobrar até o
    # Drive ser configurado.
    confirmar = args.confirm
    backend_local_inseguro = confirmar and isinstance(store.backend, LocalBackend)
    if backend_local_inseguro:
        confirmar = False
        logger.error(
            f"[{spec.dataset}] Histórico em backend LOCAL (sem GDRIVE_FOLDER_ID): "
            "a verificação seria só no disco desta máquina. NÃO vou apagar do "
            "Supabase — configure o Drive (python scripts/gdrive_setup.py --check) "
            "ou rode sem --confirm. Migro para o disco e PRESERVO as linhas no banco."
        )

    migrados = 0
    apagados = 0
    falhas: List[str] = []
    banco_somente_leitura = False

    for day in days:
        try:
            rows = _fetch_day(client, day, spec)
        except Exception as exc:
            logger.error(f"{day}: falha lendo do Supabase: {exc}")
            falhas.append(f"{day} (leitura)")
            continue
        if not rows:
            continue

        if args.dry_run:
            logger.info(f"[DRY-RUN] {day}: {len(rows):,} linhas migrariam.")
            continue

        # Falha de escrita é isolada ao dia: uma indisponibilidade transitória
        # do Drive não pode abortar a migração dos dias seguintes.
        try:
            key = store.write_day(spec.dataset, day, rows, run_id=f"tier{day:%m%d}")
        except (HistoryStoreError, HistoryBackendError) as exc:
            logger.error(f"{day}: gravação falhou ({exc}) — banco intacto.")
            falhas.append(f"{day} (escrita)")
            continue
        if not key:
            logger.error(f"{day}: gravação da partição falhou — banco intacto.")
            falhas.append(f"{day} (escrita)")
            continue

        # Verificação antes de apagar: releia o que foi gravado e conte SÓ a
        # partição recém-escrita. Contar o dia inteiro deixaria uma partição
        # antiga (de uma passada anterior ou da coleta) tapar uma escrita
        # truncada; a contagem tem de bater EXATA com o que saiu do banco.
        try:
            conferido = store.read(
                spec.dataset, start=day, end=day, partition_column="_particao"
            )
        except (HistoryStoreError, HistoryBackendError) as exc:
            logger.error(f"{day}: verificação falhou ({exc}) — banco intacto.")
            falhas.append(f"{day} (verificação)")
            continue
        relidas = (
            int((conferido["_particao"] == key).sum())
            if "_particao" in conferido.columns else 0
        )
        if relidas != len(rows):
            logger.error(
                f"{day}: verificação falhou ({relidas} de {len(rows)} "
                f"linhas relidas) — NÃO vou apagar do Supabase."
            )
            falhas.append(f"{day} (verificação)")
            continue

        # A partição da migração vem do banco JÁ resolvido (estado_match,
        # família, SKU) e cobre todos os runs do dia — ela substitui as que a
        # coleta gravou. Sem esta limpeza o dia seria lido em dobro.
        try:
            supersedidas = store.drop_day(spec.dataset, day, exceto=key)
            if supersedidas:
                logger.info(
                    f"{day}: {supersedidas} partição(ões) da coleta substituída(s) "
                    f"pela versão resolvida."
                )
        except (HistoryStoreError, HistoryBackendError) as exc:
            logger.error(
                f"{day}: falha limpando partições antigas ({exc}) — o dia pode "
                f"ficar duplicado na leitura. NÃO vou apagar do Supabase."
            )
            falhas.append(f"{day} (limpeza)")
            continue

        migrados += 1
        logger.success(f"{day}: {len(rows):,} linhas no histórico ✓")

        if not confirmar:
            continue
        try:
            client.table(spec.table).delete().eq(spec.date_col, day.isoformat()).execute()
            apagados += 1
            logger.success(f"{day}: removido do Supabase (espaço liberado).")
        except Exception as exc:
            if is_aiven_read_only_error(exc):
                # O banco recusa QUALQUER escrita nesse estado — repetir para
                # os próximos dias só empilharia a mesma mensagem genérica
                # `len(days)` vezes. O histórico já está seguro (write_day +
                # verificação já aconteceram antes deste DELETE); pára aqui e
                # aponta a causa real, igual a `bestsellers/storage.py` e
                # `scripts/db_vacuum.py` já fazem para este mesmo erro.
                logger.error(
                    f"{day}: 🚫 banco em modo somente-leitura (proteção de "
                    "disco cheio do Aiven) — nenhum DELETE vai passar agora. "
                    f"{migrados} dia(s) já estão seguros no histórico frio "
                    "(só não saíram do banco ainda). Libere espaço no painel "
                    "do Aiven (upgrade de plano, ou contate o suporte) e rode "
                    "`tier --confirm` de novo depois — os dias já migrados "
                    "são pulados na próxima passada."
                )
                falhas.append(f"{day} (remoção — banco somente-leitura)")
                banco_somente_leitura = True
                break
            logger.error(f"{day}: falha apagando do Supabase: {exc}")
            falhas.append(f"{day} (remoção)")

    logger.success(
        f"[{spec.dataset}] Migrados: {migrados} dia(s) · Apagados do banco: {apagados}"
    )
    if migrados and not confirmar and not args.dry_run and not backend_local_inseguro:
        logger.warning(
            "Rode de novo com --confirm para apagar do Supabase os dias já "
            "verificados no histórico (é o que libera cota)."
        )
    if backend_local_inseguro and not args.dry_run:
        # Migrou para o disco mas não apagou: o banco não encolheu e a intenção
        # (--confirm) não foi cumprida. Falha para o agendador/pipeline_watch
        # cobrar o Drive ausente em vez de deixar a cota estourar em silêncio.
        logger.error(
            f"[{spec.dataset}] --confirm pedido mas o histórico não é Drive: "
            "nada foi apagado do Supabase (proteção contra perda de dado)."
        )
        return 1
    if banco_somente_leitura:
        # Mesmo código de saída da cota restrita (2): "banco bloqueado por
        # fora, não adianta insistir" — é o sinal que `_cmd_tier_run` usa
        # para parar de tentar o PRÓXIMO dataset também (`--dataset all`
        # chamaria pricetrack_daily em seguida e bateria na mesma parede,
        # repetindo write_day+verificação à toa antes de descobrir isso de
        # novo).
        return 2
    if falhas:
        # Sai com código != 0 para que um cron/agendador não trate migração
        # parcial como sucesso.
        logger.error(
            f"{len(falhas)} dia(s) com falha: {', '.join(falhas)} — "
            f"esses dias continuam no Supabase."
        )
        return 1
    return 0


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------
def cmd_export(args: argparse.Namespace) -> int:
    """Exporta um período do histórico (frio + janela quente) para CSV."""
    client = None
    if not args.cold_only:
        try:
            from utils.supabase_client import _get_client
            client = _get_client()
        except Exception as exc:
            logger.warning(f"Supabase indisponível ({exc}) — exportando só o frio.")

    df = read_coletas(args.start, args.end, supabase_client=client)
    if df.empty:
        logger.warning("Nenhuma linha no período pedido.")
        return 1

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False, encoding="utf-8-sig", sep=";")
    dias = df["data"].nunique() if "data" in df.columns else 0
    logger.success(f"{len(df):,} linhas · {dias} dia(s) → {out}")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    """Monta o parser com os quatro subcomandos."""
    parser = argparse.ArgumentParser(
        description="Histórico frio do RAC Position Tracker (Parquet no Drive/disco).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_stats = sub.add_parser("stats", help="Panorama do histórico.")
    p_stats.add_argument(
        "--detail", action="store_true",
        help="Lê as partições para contar linhas por dia e plataforma (mais lento).",
    )
    p_stats.set_defaults(func=cmd_stats)

    p_imp = sub.add_parser("import-csv", help="Carrega CSVs de coleta no histórico.")
    p_imp.add_argument("csv_files", nargs="+", metavar="CSV")
    p_imp.add_argument("--run-id", metavar="UUID", help="run_id fixo (default: pelo nome do arquivo).")
    p_imp.add_argument("--dry-run", action="store_true", help="Só relata; não grava.")
    p_imp.add_argument(
        "--mirror", action="store_true",
        help="Também sobe o CSV cru para o Drive (csv_coletas/) — backfill de "
             "coletas antigas que ficaram só no disco.",
    )
    p_imp.set_defaults(func=cmd_import_csv)

    p_tier = sub.add_parser("tier", help="Supabase → histórico (fora da janela quente).")
    p_tier.add_argument(
        "--dataset",
        choices=[*_TIER_SPECS, DATASET_GRUPO_SELLER, "all"],
        default=DATASET_COLETAS,
        help="Qual tabela migrar. 'pricetrack' cobre pricetrack_daily; "
             "'seller_offer'/'seller_coverage' (ou 'seller', os dois) são os "
             "fatos do seller_app, na retenção própria RAC_SELLER_RETENTION_DAYS "
             "(padrão 30 dias). 'all' migra todos e compacta os índices "
             "(default: coletas).",
    )
    p_tier.add_argument(
        "--cutoff", type=_parse_day, metavar="YYYY-MM-DD",
        help="Migra tudo ANTES desta data (default: início da janela quente).",
    )
    p_tier.add_argument(
        "--confirm", action="store_true",
        help="Apaga do Supabase os dias já verificados no histórico.",
    )
    p_tier.add_argument("--dry-run", action="store_true", help="Só relata; não grava nem apaga.")
    p_tier.add_argument(
        "--heartbeat", action="store_true",
        help="Bate ponto no livro-razão (job local_tier_migration) — usar no "
             "agendamento, para que a ausência da poda vire alarme.",
    )
    p_tier.set_defaults(func=cmd_tier)

    p_exp = sub.add_parser("export", help="Exporta um período para CSV.")
    p_exp.add_argument("--start", type=_parse_day, required=True, metavar="YYYY-MM-DD")
    p_exp.add_argument("--end", type=_parse_day, required=True, metavar="YYYY-MM-DD")
    p_exp.add_argument("-o", "--output", required=True, metavar="ARQUIVO.csv")
    p_exp.add_argument(
        "--cold-only", action="store_true",
        help="Ignora o Supabase e lê apenas o histórico frio.",
    )
    p_exp.set_defaults(func=cmd_export)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    from utils.keep_awake import manter_acordado
    manter_acordado()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
