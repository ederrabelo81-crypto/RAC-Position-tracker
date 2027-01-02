"""
main.py — Ponto de entrada do bot de monitoramento de preços RAC.

Fluxo principal:
  1. Lê keywords e configurações de config.py
  2. Instancia os scrapers selecionados (via argparse ou padrão)
  3. Executa buscas página a página com delays anti-bot
  4. Agrega todos os registros em um único DataFrame Pandas
  5. Exporta CSV datado em output/

Uso rápido (demo Mercado Livre):
    python main.py

Uso completo (todos os sites, todas as keywords):
    python main.py --platforms all --pages 3

Uso específico:
    python main.py --platforms ml amazon --keywords "ar condicionado inverter 12000"

Nota: Magalu voltou para Python via curl_cffi (TLS chrome impersonation
contorna o Akamai). Shopee permanece no Node.js (`magalu_shopee/`) por
exigir sessão autenticada.
"""

import argparse
import csv
import os
import random
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Type

import pandas as pd
from loguru import logger

# Adiciona raiz ao path para imports relativos funcionarem
sys.path.insert(0, str(Path(__file__).parent))

from config import (
    KEYWORDS, KEYWORDS_LIST, MAX_PAGES, OUTPUT_DIR, LOGS_DIR,
    ACTIVE_PLATFORMS, PRIORITY_FILTER,
)
from scrapers.base import BaseScraper
from scrapers.mercado_livre import MLScraper
from scrapers.mercado_livre_api import MLAPIScraper
from scrapers.amazon import AmazonScraper
from scrapers.magalu import MagaluScraper
from scrapers.casas_bahia import CasasBahiaScraper
from scrapers.google_shopping import GoogleShoppingScraper
from scrapers.leroy_merlin import LeroyMerlinScraper
from scrapers.shopee import ShopeeScraper
from scrapers.fast_shop import FastShopScraper
from scrapers.dealers import DealerScraper, DEALER_CONFIGS

# ---------------------------------------------------------------------------
# Mapeamento de apelidos de linha de comando para classes de scraper
# ---------------------------------------------------------------------------
SCRAPER_REGISTRY: Dict[str, Type[BaseScraper]] = {
    "ml":             MLScraper,
    "ml_api":         MLAPIScraper,
    "amazon":         AmazonScraper,
    "magalu":         MagaluScraper,
    "casasbahia":     CasasBahiaScraper,
    "google_shopping": GoogleShoppingScraper,
    "leroy":          LeroyMerlinScraper,
    "shopee":         ShopeeScraper,
    "fast":           FastShopScraper,
    "dealers":        DealerScraper,
}

# Plataformas que NÃO entram na expansão de "--platforms all": rodam apenas
# quando pedidas explicitamente. "ml_api" duplicaria os registros do ML
# (mesmo platform_name) — é uma coleta COMPLEMENTAR para reputacao_seller
# (requer ML_APP_ID/ML_APP_SECRET + scripts/ml_oauth_setup.py).
_EXPLICIT_ONLY_PLATFORMS = {"ml_api"}

# Keywords map para DealerScraper: cada dealer name vira a "keyword".
# Dealers marcados como "on_hold" são excluídos da coleta.
_DEALER_KEYWORDS_MAP: Dict[str, List[str]] = {
    "Dealers": [
        name for name, cfg in DEALER_CONFIGS.items() if not cfg.get("on_hold")
    ]
}

# Colunas na ordem exata do DataFrame de saída
COLUMN_ORDER = [
    "Data",
    "Turno",
    "Horário",
    "Analista",
    "Plataforma",
    "Tipo Plataforma",
    "Keyword Buscada",
    "Categoria Keyword",
    "Marca Monitorada",
    "Produto / SKU",
    "Posição Orgânica",
    "Posição Patrocinada",
    "Posição Geral",
    "Patrocinado?",
    # ── Insights de buy box / seller (foco principal — Mai/2026) ──
    "Buy Box Seller",
    "Qtd Sellers",
    "Tipo Seller",
    "Reputação Seller",
    "Seller / Vendedor",
    "Fulfillment?",
    "Avaliação",
    "Qtd Avaliações",
    "Tag Destaque",
    # ── Preço: campo secundário ──
    "Preço (R$)",
    "URL Produto",
    "Screenshot Busca",
    "Screenshot Produto",
    # ── Identidade da oferta (Fase 1 da auditoria — Ago/2026) ──
    # Adicionadas NO FIM de propósito: consumidores que leem o CSV por posição
    # (planilhas, macros do time) continuam achando as colunas antigas onde
    # sempre estiveram.
    "ID Produto Marketplace",
    "ID Oferta Marketplace",
    "ID Seller",
    "URL Canônica",
    "Offer Key",
]


# ---------------------------------------------------------------------------
# Configuração de logging
# ---------------------------------------------------------------------------

def _setup_logging(log_dir: str) -> None:
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    from utils.text import now_brt as _now_brt
    log_file = Path(log_dir) / f"bot_{_now_brt().strftime('%Y%m%d_%H%M%S')}.log"

    logger.remove()  # remove handler padrão do stderr

    # Windows + Python 3.14: stdout/stderr assumem cp1252 por padrão. Quando o
    # console é redirecionado para arquivo (Task Scheduler → scheduler.log), o
    # sink de console do Loguru estoura UnicodeEncodeError em caracteres como
    # "→"/"ℹ️" (o charmap cp1252 não os codifica). Força UTF-8 com fallback
    # tolerante para nunca abortar uma linha de log — o bot_*.log já é UTF-8.
    for _stream in (sys.stdout, sys.stderr):
        _reconfigure = getattr(_stream, "reconfigure", None)
        if _reconfigure is None:
            continue
        try:
            _reconfigure(encoding="utf-8", errors="backslashreplace")
        except (ValueError, OSError):
            # Stream sem suporte a reconfigure (já detach/redirecionado de forma
            # incompatível) — segue com o encoding vigente.
            pass

    # Console em STDOUT (não stderr). No modo Chrome local, o driver Node do
    # rebrowser-playwright cospe MUITO ruído em stderr ("[rebrowser-patches]
    # cannot get world ... session closed" — issue conhecido #57, inofensivo:
    # os iframes de anúncio da página são destruídos antes de o rebrowser os
    # instrumentar). Com os logs úteis em stdout, dá pra descartar só o ruído
    # com `2>$null` (PowerShell) / `2>nul` (cmd) sem perder os logs da coleta.
    logger.add(
        sys.stdout,
        format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | {message}",
        level="INFO",
        colorize=True,
    )
    logger.add(
        log_file,
        format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{line} | {message}",
        level="DEBUG",
        rotation="50 MB",
        retention="7 days",
    )
    logger.info(f"Log salvo em: {log_file}")


# ---------------------------------------------------------------------------
# Dump bruto de segurança
# ---------------------------------------------------------------------------

def _dump_raw_records(
    records: List[Dict[str, Any]], output_dir: str, run_id: str
) -> Path:
    """
    Grava os registros crus em CSV, ANTES de qualquer tipagem ou formatação.

    É a primeira coisa a acontecer depois da coleta, de propósito: no run #174,
    1h22m de scraping (6.047 registros) virou pó porque a única gravação
    dependia de um `astype("Int64")` que estourou. Aqui não há conversão
    numérica nenhuma — o `csv` da stdlib serializa o que veio do scraper — então
    o conteúdo dos dados não tem como derrubar a escrita.

    Formato idêntico ao CSV de produção (``;`` + UTF-8 BOM) para que a rota de
    recuperação documentada funcione sem adaptação::

        python scripts/upload_csv.py output/raw_<RUN_ID>.csv
        python scripts/history_cli.py import-csv output/raw_<RUN_ID>.csv

    O prefixo ``raw_`` (e não ``rac_monitoramento_``) mantém o arquivo fora dos
    globs de import automático — ele é rede de segurança, não uma segunda cópia
    a ser ingerida em todo run.

    Args:
        records:    lista de dicts coletados pelos scrapers.
        output_dir: diretório de saída.
        run_id:     UUID desta execução — casa o dump com o run no Supabase.

    Returns:
        Path do arquivo gravado.
    """
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    filepath = Path(output_dir) / f"raw_{run_id}.csv"

    # Colunas conhecidas primeiro; o que os scrapers mandarem além disso entra
    # na ordem em que apareceu. O CSV formatado descarta campos fora do
    # COLUMN_ORDER (ex: "Produto Normalizado") — o dump bruto, não.
    fieldnames: List[str] = list(COLUMN_ORDER)
    vistos = set(fieldnames)
    for record in records:
        for key in record:
            if key not in vistos:
                vistos.add(key)
                fieldnames.append(key)

    with filepath.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=fieldnames, delimiter=";", extrasaction="ignore"
        )
        writer.writeheader()
        writer.writerows(records)

    logger.success(
        f"Dump bruto de segurança: {filepath} ({len(records)} registros)"
    )
    return filepath


# ---------------------------------------------------------------------------
# Exportação do CSV
# ---------------------------------------------------------------------------

#: Maior inteiro representável em float64 sem perda (2^53). Acima disso o
#: pandas não consegue voltar para Int64 e o `astype` aborta.
_INT64_SAFE_MAX = 2 ** 53


def _to_nullable_int(series: pd.Series, column: str = "") -> pd.Series:
    """
    Converte uma coluna para ``Int64`` anulável sem nunca abortar a exportação.

    `pd.to_numeric(...).astype("Int64")` puro recusa qualquer valor que não
    sobreviva à ida e volta por int64 — fracionário ("1,2 mil" parseado como
    1.2) ou grande demais para caber em float64 sem perda. Foi assim que o run
    #174 morreu depois de 1h22m de coleta, com o traceback
    ``TypeError: cannot safely cast non-equivalent float64 to int64``.

    Aqui o não-numérico vira nulo (``errors="coerce"``), o fracionário é
    arredondado e o absurdo é descartado — uma célula vazia custa infinitamente
    menos que a coleta inteira.

    Args:
        series: coluna crua (object, float ou int).
        column: nome da coluna, apenas para o log de valores descartados.

    Returns:
        Série ``Int64`` (inteiro anulável), mesmo índice da entrada.
    """
    numeric = pd.to_numeric(series, errors="coerce")

    # Já inteiro e dentro da faixa: converte direto, sem passar por float.
    if pd.api.types.is_signed_integer_dtype(numeric):
        return numeric.astype("Int64")

    numeric = numeric.astype("float64")

    fora_da_faixa = numeric.notna() & (numeric.abs() > _INT64_SAFE_MAX)
    if fora_da_faixa.any():
        logger.warning(
            f"{column or 'coluna'}: {int(fora_da_faixa.sum())} valor(es) fora "
            f"da faixa segura de inteiro (>2^53) — gravados como vazio. "
            "Sinal de texto colado no parser de origem."
        )
        numeric = numeric.where(~fora_da_faixa)

    fracionarios = numeric.notna() & (numeric != numeric.round())
    if fracionarios.any():
        logger.warning(
            f"{column or 'coluna'}: {int(fracionarios.sum())} valor(es) "
            "fracionário(s) arredondado(s) para inteiro."
        )

    return numeric.round().astype("Int64")


def _export_csv(records: List[Dict[str, Any]], output_dir: str) -> Path:
    """
    Converte a lista de registros em DataFrame e exporta como CSV UTF-8 com BOM
    (compatível com Excel PT-BR sem problemas de encoding).

    Args:
        records:    lista de dicts coletados pelos scrapers
        output_dir: diretório de saída

    Returns:
        Path do arquivo CSV gerado.
    """
    Path(output_dir).mkdir(parents=True, exist_ok=True)

    from utils.text import now_brt as _now_brt
    timestamp = _now_brt().strftime("%Y%m%d_%H%M")
    filename  = f"rac_monitoramento_{timestamp}.csv"
    filepath  = Path(output_dir) / filename

    df = pd.DataFrame(records)

    # Garante que todas as colunas existam (mesmo que vazias)
    for col in COLUMN_ORDER:
        if col not in df.columns:
            df[col] = None

    df = df[COLUMN_ORDER]  # reordena colunas

    # Força tipos corretos. Preço e avaliação seguem float (têm casa decimal
    # real); as contagens são inteiros anuláveis via conversão tolerante.
    df["Preço (R$)"]     = pd.to_numeric(df["Preço (R$)"], errors="coerce")
    df["Avaliação"]      = pd.to_numeric(df["Avaliação"], errors="coerce")
    df["Qtd Avaliações"] = _to_nullable_int(df["Qtd Avaliações"], "Qtd Avaliações")
    df["Qtd Sellers"]    = _to_nullable_int(df["Qtd Sellers"], "Qtd Sellers")

    # encoding utf-8-sig → Excel abre corretamente no Brasil
    df.to_csv(filepath, index=False, encoding="utf-8-sig", sep=";")

    logger.success(f"CSV exportado: {filepath} ({len(df)} linhas)")
    return filepath


# ---------------------------------------------------------------------------
# Execução de um scraper para múltiplas keywords
# ---------------------------------------------------------------------------

#: Keywords que um scraper ADIOU nesta run (gate/freio do ML), por classe —
#: `main()` faz a repescagem delas no fim do turno, depois das outras
#: plataformas. Só scrapers que expõem `deferred_keywords` entram aqui.
_PENDING_RETRY: Dict[Type[BaseScraper], List[str]] = {}

#: Quando (time.monotonic) cada scraper adiou — a repescagem só roda depois do
#: esfriamento mínimo. No turno normal o ML roda primeiro e as outras
#: plataformas levam ~3h; numa run só de ML a repescagem viria segundos depois,
#: contra a mesma identidade gateada, e só reforçaria o bloqueio.
_PENDING_SINCE: Dict[Type[BaseScraper], float] = {}


def _retry_cooldown_seconds() -> float:
    """Esfriamento mínimo antes da repescagem (`RAC_RETRY_COOLDOWN_MIN`, padrão 30)."""
    try:
        return max(float(os.getenv("RAC_RETRY_COOLDOWN_MIN", "30")), 0.0) * 60
    except ValueError:
        return 30 * 60

#: Linhas de diagnóstico dos scrapers (`run_diagnostics()`), anexadas à batida
#: de ponto final — o motivo de uma plataforma vir magra fica no banco, não só
#: no log do PC coletor (incidente do ML de 09–14/10/2026).
_RUN_DIAGNOSTICS: List[str] = []


def _retry_pass_enabled() -> bool:
    """Repescagem ligada por padrão; `RAC_RETRY_PASS=0` desliga."""
    return os.getenv("RAC_RETRY_PASS", "1").strip().lower() not in (
        "0", "false", "no", "nao", "off"
    )


def _keywords_map_subset(
    keywords_map: Dict[str, List[str]], keywords: List[str]
) -> Dict[str, List[str]]:
    """Recorta o mapa {categoria: [keywords]} às keywords pedidas, na ordem original."""
    wanted = set(keywords)
    subset: Dict[str, List[str]] = {}
    for category, kws in keywords_map.items():
        kept = [kw for kw in kws if kw in wanted]
        if kept:
            subset[category] = kept
    return subset


def _run_scraper(
    scraper_cls: Type[BaseScraper],
    keywords_map: Dict[str, List[str]],
    page_limit: int,
    headless: bool,
    priority_filter: Optional[List[str]] = None,
    retry_pass: bool = False,
) -> List[Dict[str, Any]]:
    """
    Instancia o scraper (como context manager) e itera por todas as keywords.

    O context manager garante que o browser seja fechado corretamente mesmo
    em caso de exceção.

    Args:
        scraper_cls:  classe do scraper (ex: MLScraper)
        keywords_map: dict {categoria: [keywords]} do config
        page_limit:   páginas por keyword
        headless:     modo headless do browser
        retry_pass:   True na repescagem do fim do turno — o scraper não adia
                      de novo o que falhar.

    Returns:
        Lista agregada de todos os registros.
    """
    records: List[Dict[str, Any]] = []
    # Keywords não tentadas depois que o laço parou (captcha/freio) — viram
    # repescagem quando o scraper adia em vez de desistir.
    skipped: List[str] = []
    stop_reason: Optional[str] = None

    # Priority filter aplica só a scrapers de marketplace.
    # DealerScraper usa nomes de sites como "keywords" — nunca estão em
    # KEYWORDS_LIST, então o filtro zeraria a coleta de dealers.
    effective_filter = (
        None if scraper_cls is DealerScraper
        else (priority_filter if priority_filter is not None else PRIORITY_FILTER)
    )

    active_keywords = KEYWORDS_LIST
    if effective_filter:
        active_keywords = [k for k in KEYWORDS_LIST if k.priority in effective_filter]

    with scraper_cls(headless=headless) as scraper:
        if retry_pass:
            scraper.retry_pass = True
        for category, kws in keywords_map.items():
            filtered_kws = [
                kw for kw in kws
                if not effective_filter or any(
                    ak.term == kw and ak.priority in effective_filter
                    for ak in active_keywords
                )
            ] if effective_filter else kws

            # Embaralha keywords do Google para reduzir padrão detectável
            kws_to_run = list(filtered_kws)
            if scraper_cls is GoogleShoppingScraper:
                random.shuffle(kws_to_run)

            for keyword in kws_to_run:
                # Laço já parado: só anota o que ficou de fora (vai para a
                # repescagem se o scraper adia) — sem logar keyword por
                # keyword, que parecia coleta vazia.
                if stop_reason:
                    skipped.append(keyword)
                    continue

                # Para keywords restantes se reCAPTCHA foi detectado
                if getattr(scraper, "captcha_hit", False):
                    logger.warning(
                        f"[{scraper.platform_name}] captcha_hit=True — "
                        "abortando keywords restantes."
                    )
                    stop_reason = "captcha"
                    skipped.append(keyword)
                    continue

                # Circuit breaker do scraper (bloqueios consecutivos).
                if getattr(scraper, "collection_aborted", False):
                    logger.warning(
                        f"[{scraper.platform_name}] Circuit breaker ativo — "
                        "keywords restantes puladas."
                    )
                    stop_reason = "breaker"
                    skipped.append(keyword)
                    continue

                logger.info(
                    f"[{scraper.platform_name}] Iniciando keyword: '{keyword}' "
                    f"(categoria: {category})"
                )
                try:
                    result = scraper.search(
                        keyword=keyword,
                        keyword_category_map=keywords_map,
                        page_limit=page_limit,
                    )
                    records.extend(result)
                except Exception as exc:
                    logger.error(
                        f"[{scraper.platform_name}] Falha em '{keyword}': {exc}. "
                        "Continuando para a próxima keyword."
                    )

        # Antes do __exit__: o diagnóstico consulta a sessão (cookies) do
        # contexto, que o _close derruba.
        diagnostics = getattr(scraper, "run_diagnostics", None)
        if callable(diagnostics):
            try:
                _RUN_DIAGNOSTICS.append(diagnostics())
            except Exception as exc:
                logger.debug(f"Diagnóstico de {scraper_cls.__name__} falhou: {exc}")

    deferred = getattr(scraper, "deferred_keywords", None)
    if deferred is not None and not retry_pass:
        pending = list(deferred) + (skipped if stop_reason == "breaker" else [])
        if pending:
            _PENDING_RETRY[scraper_cls] = pending
            _PENDING_SINCE[scraper_cls] = time.monotonic()

    return records


# ---------------------------------------------------------------------------
# CLI — argparse
# ---------------------------------------------------------------------------

def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Bot de monitoramento de preços de ar condicionado",
        formatter_class=argparse.RawTextHelpFormatter,
    )

    parser.add_argument(
        "--platforms",
        nargs="+",
        choices=list(SCRAPER_REGISTRY.keys()) + ["all"],
        default=None,  # None = usa ACTIVE_PLATFORMS do config.py
        metavar="PLATFORM",
        help=(
            "Plataformas a monitorar. Opções: "
            + ", ".join(SCRAPER_REGISTRY.keys())
            + ', all\n'
            "Padrão: plataformas ativas em config.py (ACTIVE_PLATFORMS)"
        ),
    )

    parser.add_argument(
        "--keywords",
        nargs="+",
        default=None,
        metavar="KEYWORD",
        help=(
            "Keywords customizadas (substitui as do config.py).\n"
            'Ex: --keywords "ar condicionado inverter 12000"'
        ),
    )

    parser.add_argument(
        "--pages",
        type=int,
        default=MAX_PAGES,
        metavar="N",
        help=f"Máximo de páginas por keyword (padrão: {MAX_PAGES})",
    )

    parser.add_argument(
        "--headless",
        action="store_true",
        default=True,
        help="Executar browser em modo headless (padrão: True)",
    )

    parser.add_argument(
        "--no-headless",
        dest="headless",
        action="store_false",
        help="Exibir browser (útil para depuração visual)",
    )

    parser.add_argument(
        "--priority",
        nargs="+",
        choices=["alta", "media", "baixa"],
        default=None,
        metavar="PRIORITY",
        help=(
            "Filtrar keywords por prioridade (sobrepõe PRIORITY_FILTER do config.py).\n"
            "Opções: alta, media, baixa. Ex: --priority alta media\n"
            "Padrão: todas as prioridades"
        ),
    )

    parser.add_argument(
        "--output-dir",
        default=OUTPUT_DIR,
        metavar="DIR",
        help=f"Diretório de saída dos CSVs (padrão: {OUTPUT_DIR}/)",
    )

    parser.add_argument(
        "--debug-hits",
        type=int,
        default=None,
        metavar="N",
        help=(
            "Salva os primeiros N hits Algolia brutos em logs/leroy_hits_*.json "
            "(diagnóstico Leroy Merlin). Define LEROY_DEBUG_HITS=N."
        ),
    )

    return parser.parse_args()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

@contextmanager
def _turno_do_inicio() -> Iterator[None]:
    """Crava turno e dia do INÍCIO do run em todas as linhas dele.

    `_build_record` pergunta o turno e a data ao relógio a cada linha. Enquanto
    o turno do PC durava ~3h30 isso não aparecia; de 09/11 a 06/12/2026 ele
    passou a ~4h20 e 71 de 84 runs terminaram depois da fronteira: a cauda da manhã (Leroy
    e dealers, os últimos da fila) era gravada como "Tarde", e a da noite como
    "Abertura" do DIA SEGUINTE. `RAC_TURNO`/`RAC_DATA` já definidos (Actions)
    têm precedência; o ambiente volta ao que era na saída.
    """
    from utils.text import ENV_DATA, ENV_TURNO, data_coleta, get_turno, now_brt

    agora = now_brt()
    fixos = {
        ENV_TURNO: get_turno(agora),
        ENV_DATA: data_coleta(agora).isoformat(),
    }
    anteriores = {nome: os.environ.get(nome) for nome in fixos}
    os.environ.update(fixos)
    try:
        yield
    finally:
        for nome, valor in anteriores.items():
            if valor is None:
                os.environ.pop(nome, None)
            else:
                os.environ[nome] = valor


def main() -> int:
    """Executa a coleta com turno e dia cravados no início (ver `_coletar`)."""
    from utils.keep_awake import manter_acordado
    manter_acordado()
    with _turno_do_inicio():
        return _coletar()


def _coletar() -> int:
    """
    Executa a coleta e persiste o resultado por vários caminhos independentes.

    Returns:
        0 quando todas as etapas de persistência tentadas concluíram;
        1 quando alguma falhou (os dados coletados continuam em disco —
        o código != 0 existe para o alerta do workflow continuar disparando).
    """
    args = _parse_args()
    _setup_logging(LOGS_DIR)

    if args.debug_hits:
        os.environ["LEROY_DEBUG_HITS"] = str(args.debug_hits)

    # Gera 1 run_id único por execução — permite múltiplos snapshots por turno
    RUN_ID = str(uuid.uuid4())
    logger.info(f"[INIT] Run ID desta execução: {RUN_ID}")
    logger.info(f"[INIT] Iniciado em: {datetime.now().isoformat()}")

    # --- Resolve plataformas ---
    if args.platforms is None:
        # Padrão: usa ACTIVE_PLATFORMS do config.py
        platform_names = [p for p, active in ACTIVE_PLATFORMS.items() if active]
    elif "all" in args.platforms:
        platform_names = [
            p for p in SCRAPER_REGISTRY if p not in _EXPLICIT_ONLY_PLATFORMS
        ]
    else:
        platform_names = args.platforms

    selected_scrapers = [
        SCRAPER_REGISTRY[p] for p in platform_names if p in SCRAPER_REGISTRY
    ]

    if not selected_scrapers:
        logger.error("Nenhuma plataforma ativa. Verifique ACTIVE_PLATFORMS em config.py.")
        return 1

    logger.info(
        f"Plataformas: {', '.join(platform_names)} | "
        f"Páginas/keyword: {args.pages} | "
        f"Headless: {args.headless}"
    )

    # Fixada AGORA e reutilizada no fim: ver a nota sobre a meia-noite em
    # `_bater_ponto`. `_data_str` só é resolvida mais abaixo, então a data do
    # run é capturada aqui, no primeiro instante em que ela é conhecida.
    # `data_coleta` respeita RAC_DATA (dia cravado pelo cron no Actions).
    from utils.text import data_coleta as _data_coleta
    _RUN_DATA_REF = _data_coleta()

    _bater_ponto(
        "STARTED",
        detalhe=f"plataformas: {' '.join(platform_names)}",
        data_ref=_RUN_DATA_REF,
    )

    # Visibilidade do modo Chrome local (ML/Shopee/Magalu/Casas Bahia). Sem essa
    # confirmação, um RAC_LOCAL_CHROME não-setado (ex.: `set` no PowerShell, que
    # NÃO exporta env — use `$env:RAC_LOCAL_CHROME="1"`) passava despercebido e a
    # coleta caía no caminho antigo bloqueado pelo Akamai/login gate.
    from scrapers.local_browser import is_local_chrome_enabled
    _antibot = [
        p for p in ("ml", "shopee", "magalu", "casasbahia", "google_shopping")
        if p in platform_names
    ]
    if is_local_chrome_enabled():
        logger.info(
            "[Chrome local] RAC_LOCAL_CHROME=ON — Mercado Livre/Shopee/Magalu/"
            "Casas Bahia/Google Shopping usarão o Chrome real via CDP (perfil "
            "dedicado)."
        )
    elif _antibot:
        logger.warning(
            f"[Chrome local] RAC_LOCAL_CHROME=OFF, mas você pediu {_antibot} — "
            "essas plataformas vão cair no caminho antigo (Akamai/curl_cffi/login "
            "gate) e provavelmente serão bloqueadas. No PowerShell ligue com "
            '`$env:RAC_LOCAL_CHROME="1"` (NÃO `set`), ou use '
            "scripts\\collect_local_authenticated.bat."
        )

    # --- N8N: dados de contexto para notificações ---
    from utils.text import get_turno
    _turno    = get_turno()
    _data_str = _RUN_DATA_REF.isoformat()
    _start_time = time.time()

    try:
        from utils.n8n_notify import notify_start, notify_end as _notify_end
        notify_start(platform_names, _turno, _data_str)
    except Exception:
        _notify_end = None  # type: ignore

    # --- Resolve keywords ---
    if args.keywords:
        # keywords passadas via CLI → agrupa como categoria "CLI"
        keywords_map = {"CLI": args.keywords}
    else:
        keywords_map = KEYWORDS

    total_keywords = sum(len(v) for v in keywords_map.values())
    logger.info(f"Total de keywords: {total_keywords}")

    # --- Executa scrapers ---
    all_records: List[Dict[str, Any]] = []
    _DEALERS_EM_PAUSA.clear()

    for scraper_cls in selected_scrapers:
        logger.info(f"{'='*60}")
        logger.info(f"Iniciando scraper: {scraper_cls.platform_name}")
        logger.info(f"{'='*60}")

        # DealerScraper usa mapa próprio de dealers, não keywords de mercado
        effective_map = (
            _dealers_do_turno(_RUN_DATA_REF)
            if scraper_cls is DealerScraper else keywords_map
        )
        paginas = args.pages
        if scraper_cls is DealerScraper:
            if not effective_map["Dealers"]:
                logger.info("[Dealers] Todos já resolvidos hoje — bloco pulado.")
                continue
            # Run agendado: só a 1ª página da vitrine (31/12/2026).
            if os.getenv("RAC_JOB_ID", "").strip():
                paginas = 1

        try:
            records = _run_scraper(
                scraper_cls=scraper_cls,
                keywords_map=effective_map,
                page_limit=paginas,
                headless=args.headless,
                priority_filter=args.priority,
            )
            all_records.extend(records)
            if scraper_cls is DealerScraper:
                _registrar_dealers(effective_map["Dealers"], records, _RUN_DATA_REF)
            logger.info(
                f"{scraper_cls.platform_name}: {len(records)} registros coletados"
            )
        except Exception as exc:
            logger.error(
                f"{scraper_cls.platform_name}: falhou com erro inesperado — {exc}. "
                "Continuando para o próximo scraper."
            )

    # --- Repescagem: keywords adiadas por gate, depois das outras plataformas ---
    # O ML roda primeiro; quando a identidade está marcada, insistir na hora só
    # aprofunda o bloqueio. Aqui ele volta ~3h depois, já esfriado. O turno é
    # cravado no do início do run: a repescagem da manhã pode passar das 12h e
    # o relógio a gravaria como "Tarde".
    if _PENDING_RETRY and _retry_pass_enabled():
        from utils.text import ENV_TURNO
        turno_anterior = os.environ.get(ENV_TURNO)
        os.environ[ENV_TURNO] = _turno
        try:
            for scraper_cls, pendentes in list(_PENDING_RETRY.items()):
                esfriou = time.monotonic() - _PENDING_SINCE.get(scraper_cls, 0.0)
                if esfriou < _retry_cooldown_seconds():
                    logger.warning(
                        f"Repescagem de {scraper_cls.platform_name} pulada: só "
                        f"{esfriou / 60:.0f} min desde o bloqueio (mínimo "
                        f"{_retry_cooldown_seconds() / 60:.0f} min, "
                        "RAC_RETRY_COOLDOWN_MIN). Insistir agora reforçaria o "
                        f"gate — {len(pendentes)} keyword(s) sem dado neste turno."
                    )
                    continue
                logger.info(f"{'='*60}")
                logger.info(
                    f"Repescagem: {scraper_cls.platform_name} — {len(pendentes)} "
                    "keyword(s) adiada(s) por bloqueio"
                )
                logger.info(f"{'='*60}")
                try:
                    records = _run_scraper(
                        scraper_cls=scraper_cls,
                        keywords_map=_keywords_map_subset(keywords_map, pendentes),
                        page_limit=args.pages,
                        headless=args.headless,
                        priority_filter=args.priority,
                        retry_pass=True,
                    )
                    all_records.extend(records)
                    logger.info(
                        f"Repescagem {scraper_cls.platform_name}: "
                        f"{len(records)} registros recuperados"
                    )
                except Exception as exc:
                    logger.error(
                        f"Repescagem de {scraper_cls.platform_name} falhou: {exc}"
                    )
        finally:
            if turno_anterior is None:
                os.environ.pop(ENV_TURNO, None)
            else:
                os.environ[ENV_TURNO] = turno_anterior
    elif _PENDING_RETRY:
        logger.warning(
            "Repescagem desligada (RAC_RETRY_PASS=0) — keywords adiadas ficam sem "
            "dado neste turno: "
            + "; ".join(f"{c.platform_name}={len(k)}" for c, k in _PENDING_RETRY.items())
        )

    # --- Exporta resultados ---
    # Cada etapa de persistência é INDEPENDENTE das outras. Antes, o CSV vinha
    # primeiro e sem proteção: uma exceção de tipagem nele abortava main() e
    # levava junto o histórico frio e o Supabase, que nem chegavam a rodar.
    # Foi assim que o run #174 perdeu 6.047 registros depois de 1h22m de
    # coleta. Agora as falhas são registradas em `falhas_persistencia` e o
    # processo tenta TODAS as etapas antes de sair com código != 0.
    falhas_persistencia: List[str] = []

    if all_records:
        # --- 0. Dump bruto de segurança (antes de qualquer transformação) ---
        # Nenhuma outra etapa é pré-requisito desta, e ela não é pré-requisito
        # de nenhuma: é a rede de segurança que sobrevive à falha das demais.
        raw_path: Optional[Path] = None
        try:
            raw_path = _dump_raw_records(all_records, args.output_dir, RUN_ID)
        except Exception as exc:
            falhas_persistencia.append("dump bruto")
            logger.error(f"Dump bruto de segurança falhou: {exc}")

        # --- 1. CSV formatado ---
        csv_path: Optional[Path] = None
        try:
            csv_path = _export_csv(all_records, args.output_dir)
            # O run_id viaja com o CSV: quem reenviar este arquivo
            # (upload_csv.py no .bat de coleta) reusa a MESMA run e o upsert
            # só completa o que faltou — antes cada reenvio derivava outro
            # run_id e duplicava o turno inteiro no banco (utils/run_sidecar.py).
            from utils.run_sidecar import write_run_id as _write_run_id
            _write_run_id(csv_path, RUN_ID)
            logger.success(
                f"\nColeta finalizada! {len(all_records)} registros totais.\n"
                f"Arquivo: {csv_path}"
            )
        except Exception as exc:
            falhas_persistencia.append("CSV")
            logger.error(
                f"Exportação do CSV falhou: {exc}. O dado cru está em "
                f"{raw_path or '(dump bruto também falhou)'} — as demais "
                "etapas de persistência seguem normalmente."
            )

        # --- 2. Histórico frio (Parquet no Drive/disco) ---
        # Gravado ANTES do Supabase e independente dele: quando o banco está
        # restrito por cota (HTTP 402), o dia ainda entra no histórico. Foi
        # essa independência que faltou no incidente de 16–25/07/2026.
        # Escreve a partir de `all_records`, nunca do CSV — por isso continua
        # valendo mesmo quando a etapa anterior falha.
        # Desative com RAC_HISTORY=off no .env.
        if os.getenv("RAC_HISTORY", "on").strip().lower() not in ("off", "0", "false"):
            try:
                from utils.history import write_records as _write_history
                _hist_keys = _write_history(all_records, run_id=RUN_ID)
                # write_records absorve falha de backend e devolve [] — sem
                # checar o retorno, uma queda do Drive passaria como sucesso e
                # a garantia de durabilidade viraria ficção.
                if not _hist_keys:
                    falhas_persistencia.append("histórico frio")
                    logger.error(
                        "Histórico frio NÃO gravou nenhuma partição — a coleta "
                        f"deste run existe só nos arquivos locais "
                        f"({csv_path or raw_path}). Verifique o destino com: "
                        "python scripts/history_cli.py stats"
                    )
                else:
                    logger.success(
                        f"Histórico frio: {len(_hist_keys)} partição(ões) gravada(s)."
                    )
            except Exception as exc:
                falhas_persistencia.append("histórico frio")
                logger.error(f"Histórico frio falhou: {exc}")

        # --- 3. Espelho do CSV cru no Drive ---
        # O Parquet do histórico não abre no Excel nem volta por
        # scripts/upload_csv.py; o CSV, sim. Sem este espelho ele fica só no
        # disco de quem coletou — e com o Supabase restrito por cota (402) essa
        # é a única cópia crua do dia. Fora do `if RAC_HISTORY` de propósito:
        # quem desliga o Parquet não está pedindo para o CSV ficar preso na
        # máquina. Desligue com RAC_DRIVE_CSV=off.
        if csv_path is not None:
            try:
                from utils.history.csv_mirror import mirror_csv_to_drive
                mirror_csv_to_drive(csv_path)
            except Exception as exc:
                falhas_persistencia.append("espelho do CSV no Drive")
                logger.error(f"Espelho do CSV no Drive falhou: {exc}")
        else:
            logger.warning(
                "Espelho do CSV no Drive pulado — não há CSV para espelhar."
            )

        # --- 4. Upload para Supabase (não bloqueia — arquivos já estão salvos) ---
        # Importa primeiro para que load_dotenv() do supabase_client carregue o .env,
        # depois verifica se as credenciais estão disponíveis.
        try:
            from utils.supabase_client import upload_to_supabase, log_auditoria_run
            # NÃO reimportar `os` aqui: um `import os` local torna o nome local em
            # TODO o corpo de main(), e o bloco do histórico acima (que roda antes)
            # passa a levantar UnboundLocalError. Foi o que derrubou as 12 coletas
            # agendadas entre 26 e 31/07/2026 — sempre depois do CSV, sempre antes
            # do histórico e do upload. O módulo já importa `os` no topo.
            _supabase_url = os.getenv("SUPABASE_URL", "").strip()
            _supabase_key = os.getenv("SUPABASE_KEY", "").strip()
            if not _supabase_url or not _supabase_key:
                # Credencial ausente é configuração, não falha de execução:
                # coleta local sem .env não deve terminar vermelha.
                logger.warning(
                    "Supabase upload IGNORADO — SUPABASE_URL ou SUPABASE_KEY não configuradas. "
                    "Adicione ao arquivo .env na raiz do projeto ou configure como secrets."
                )
            else:
                ok = upload_to_supabase(all_records, run_id=RUN_ID)
                if not ok:
                    falhas_persistencia.append("upload Supabase")
                    logger.error(
                        "Supabase upload retornou falha — verifique os logs acima para detalhes."
                    )
                else:
                    log_auditoria_run(RUN_ID, str(csv_path or raw_path or ""))
        except Exception as exc:
            falhas_persistencia.append("upload Supabase")
            logger.error(f"Supabase upload lançou exceção: {exc}")

        # --- N8N: notificação de fim com resumo e comparação ---
        try:
            if _notify_end:
                _notify_end(all_records, platform_names, _turno, _data_str, _start_time)
        except Exception:
            pass

        # --- Automação ADMIN pós-coleta (limpeza, normalização, de-para) ---
        # Substitui as ações manuais do dashboard (Data Cleanup / Normalize
        # SKUs / fila REVISAR). Incremental por watermark — rápido após a
        # primeira execução. Desative com ADMIN_AUTOMATION=off no .env.
        if os.getenv("ADMIN_AUTOMATION", "on").strip().lower() not in ("off", "0", "false"):
            try:
                from utils.admin_automation import run_admin_automation
                run_admin_automation(trigger="pos_coleta")
            except Exception as exc:
                logger.error(f"Automação admin pós-coleta falhou: {exc}")

    else:
        logger.warning(
            "Nenhum registro coletado. "
            "Verifique os logs para erros ou bloqueios anti-bot."
        )

    # --- Fecha o Chrome local compartilhado (modo RAC_LOCAL_CHROME) ---
    # ML/Shopee/Magalu/Casas Bahia compartilham 1 browser persistente logado;
    # cada scraper fecha só a sua aba. Aqui liberamos a janela e o lock do perfil.
    try:
        from scrapers.local_browser import close_local_browser
        close_local_browser()
    except Exception as exc:
        logger.debug(f"Falha ao fechar o Chrome local compartilhado: {exc}")

    # --- Veredito final ---
    # Só depois de TENTAR todas as etapas. O código != 0 mantém o alerta do
    # workflow disparando quando alguma persistência falhou — mas agora ele
    # significa "uma cópia faltou", não mais "a coleta inteira se perdeu".
    if falhas_persistencia:
        logger.error(
            "Etapa(s) de persistência com falha: "
            + ", ".join(falhas_persistencia)
            + ". Os dados coletados estão nos arquivos gravados em "
            f"{args.output_dir}/ (inclusive raw_{RUN_ID}.csv)."
        )
        _bater_ponto(
            "FAILED", all_records, platform_names,
            detalhe=" | ".join(
                ["persistência falhou: " + ", ".join(falhas_persistencia)]
                + _RUN_DIAGNOSTICS
            ),
            data_ref=_RUN_DATA_REF,
        )
        return 1

    # PARTIAL quando o run terminou limpo mas trouxe zero linha: é execução sem
    # resultado, e o supervisor precisa enxergar isso diferente de sucesso.
    _bater_ponto(
        "SUCCESS" if all_records else "PARTIAL",
        all_records,
        platform_names,
        detalhe=" | ".join(_RUN_DIAGNOSTICS),
        data_ref=_RUN_DATA_REF,
    )
    return 0


# ---------------------------------------------------------------------------
# Demo: executa Mercado Livre com 1 keyword, 1 página (teste rápido)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Batida de ponto (livro-razão de execução)
# ---------------------------------------------------------------------------
# Instrumentar AQUI, e não em cada agendador, é o que faz a mesma batida valer
# para os três executores: o `collect.yml` do Actions, o cron da VM Oracle e o
# Task Scheduler do PC coletor todos chamam `main.py`. Cada lançador só precisa
# exportar RAC_JOB_ID com o id do job em `utils/pipeline_registry.py`.
#
# Sem RAC_JOB_ID a função é no-op: rodar `python main.py` na mão não deve sujar
# o livro-razão com execuções que ninguém agendou nem vai cobrar.

#: Dealers pulados neste run: já trouxeram dado hoje, ou estão cronicamente
#: zerados e já foram tentados hoje (`utils/dealer_health.py`). Saem de ``ZERADAS`` — não foram olhados.
_DEALERS_EM_PAUSA: List[str] = []


def _dealers_do_turno(dia: date) -> Dict[str, List[str]]:
    """Mapa de dealers deste run, sem os já resolvidos hoje (com dado ou crônicos)."""
    from utils import dealer_health

    if not dealer_health.pausa_ligada():
        return _DEALER_KEYWORDS_MAP
    tentar, pausados = dealer_health.separar(
        _DEALER_KEYWORDS_MAP["Dealers"], dealer_health.carregar(), dia
    )
    _DEALERS_EM_PAUSA.extend(pausados)
    if pausados:
        logger.info(
            f"[Dealers] {len(pausados)} pulados neste turno (já coletados hoje, ou "
            f"zerados há {dealer_health.LIMITE_ZEROS}+ tentativas e já tentados hoje): "
            + ", ".join(pausados)
        )
    return {"Dealers": tentar}


def _registrar_dealers(
    tentados: List[str], registros: List[Dict[str, Any]], dia: date
) -> None:
    """Atualiza a contagem de zeros dos dealers tentados neste run."""
    from utils import dealer_health

    if not dealer_health.pausa_ligada():
        return
    com_dado = {str(r.get("Plataforma")) for r in registros}
    dealer_health.salvar(
        dealer_health.registrar(dealer_health.carregar(), tentados, com_dado, dia)
    )


def _plataformas_zeradas(
    plataformas_pedidas: List[str], nomes_com_dado: set
) -> List[str]:
    """Nomes, como gravados em `Plataforma`, das plataformas pedidas sem linha.

    ``dealers`` é expandido em cada dealer ativo: o `DealerScraper` grava o
    nome do dealer (``Carrefour``, ``Zenir``), nunca o `platform_name` da
    classe (``"Dealer"``). Até 08/12/2026 a lista comparava esse nome genérico
    — então todo turno dizia "ZERADAS: Dealer" (falso alarme) e os 19 dealers
    que realmente não traziam nada nunca eram nomeados.

    Args:
        plataformas_pedidas: Chaves de `SCRAPER_REGISTRY` solicitadas no run.
        nomes_com_dado: Valores de `Plataforma` presentes nos registros.

    Returns:
        Marketplaces zerados primeiro (na ordem pedida), depois os dealers.
    """
    zeradas: List[str] = []
    dealers: List[str] = []
    for chave in plataformas_pedidas:
        scraper = SCRAPER_REGISTRY.get(chave)
        if scraper is None:
            continue
        if scraper is DealerScraper:
            dealers.extend(
                nome for nome in _DEALER_KEYWORDS_MAP["Dealers"]
                if nome not in nomes_com_dado and nome not in dealers
                and nome not in _DEALERS_EM_PAUSA
            )
        elif scraper.platform_name not in nomes_com_dado:
            zeradas.append(scraper.platform_name)
    return zeradas + sorted(dealers)


def _bater_ponto(
    status: str,
    registros: Optional[List[Dict[str, Any]]] = None,
    plataformas_pedidas: Optional[List[str]] = None,
    detalhe: str = "",
    data_ref: Optional[date] = None,
) -> None:
    """Registra a execução no livro-razão, se este run pertence a um job agendado.

    Args:
        status: STARTED | SUCCESS | PARTIAL | FAILED.
        registros: Linhas coletadas, para contar total e por plataforma.
        plataformas_pedidas: Plataformas solicitadas no run — comparadas com as
            que trouxeram dado, para nomear no detalhe as que vieram ZERADAS.
            É o sinal que faltava: Google Shopping passou ~1 mês vazia com o
            workflow verde, porque plataforma sem resultado não derruba o job.
        detalhe: Texto adicional.
        data_ref: Dia BRT ao qual a execução pertence. Precisa ser o MESMO nas
            batidas de início e de fim: a coleta da noite começa 21:00 e pode
            cruzar a meia-noite, e aí o STARTED cairia num dia e o SUCCESS no
            seguinte — o supervisor leria o run original como TRAVADO (começou
            e nunca fechou) e ainda cobraria um job fantasma no dia novo.

    Nunca levanta: observabilidade não pode derrubar coleta.
    """
    job_id = os.getenv("RAC_JOB_ID", "").strip()
    if not job_id:
        return
    try:
        from utils.heartbeat import bater

        linhas = len(registros) if registros is not None else None
        partes: List[str] = []
        if registros is not None:
            from collections import Counter
            por_plataforma = Counter(r.get("Plataforma", "?") for r in registros)
            if por_plataforma:
                partes.append(
                    ", ".join(f"{nome}={qtd}" for nome, qtd in sorted(por_plataforma.items()))
                )
            # Fora do `if por_plataforma`: quando TODAS as plataformas voltam
            # vazias é que a lista de zeradas mais importa — era exatamente o
            # caso em que ela deixava de ser calculada, e o alerta dizia
            # "0 linhas" sem dizer de quem.
            zeradas = (
                _plataformas_zeradas(plataformas_pedidas, set(por_plataforma))
                if plataformas_pedidas
                else []
            )
        else:
            zeradas = []
        if detalhe:
            partes.append(detalhe)
        # Só a quantidade (os nomes vão para o log): curto, cabe antes do corte.
        if registros is not None and _DEALERS_EM_PAUSA:
            partes.append(f"PULADOS HOJE: {len(_DEALERS_EM_PAUSA)} dealers")
        # Por ÚLTIMO: o detail é cortado em 1000 caracteres (heartbeat.bater) e
        # com os dealers nomeados a lista pode passar de 200. Cortar o fim da
        # lista é aceitável; cortar a evidência do scraper ("ML: ... sessão:
        # EXPIRADA") não — é ela que diz o comando de remediação.
        if zeradas:
            partes.append("ZERADAS: " + ", ".join(zeradas))
        bater(job_id, status, rows=linhas, detail=" | ".join(partes), data_ref=data_ref)
    except Exception as exc:
        logger.debug(f"[Heartbeat] Batida '{status}' não registrada: {exc}")


def demo() -> None:
    """
    Demonstração rápida: busca 1 keyword no Mercado Livre e salva CSV.
    Executado quando o script é chamado diretamente sem argumentos de demo.
    """
    _setup_logging(LOGS_DIR)

    logger.info("=== MODO DEMO: Mercado Livre, 1 keyword, 1 página ===")

    demo_keyword  = "ar condicionado split 12000 btus"
    keywords_map  = {"Capacidade": [demo_keyword]}

    records = _run_scraper(
        scraper_cls=MLScraper,
        keywords_map=keywords_map,
        page_limit=1,
        headless=True,
    )

    if records:
        csv_path = _export_csv(records, OUTPUT_DIR)
        logger.success(f"Demo concluído! {len(records)} produtos salvos em {csv_path}")

        # Exibe primeiras linhas no terminal
        df = pd.DataFrame(records)[[
            "Marca Monitorada", "Produto / SKU", "Posição Geral",
            "Buy Box Seller", "Tipo Seller", "Qtd Sellers", "Preço (R$)",
        ]]
        logger.info(f"\n{df.head(10).to_string(index=False)}")
    else:
        logger.warning("Demo não retornou dados. Verifique conexão e seletores CSS.")


if __name__ == "__main__":
    # Se nenhum argumento for passado, executa modo demo (Mercado Livre)
    if len(sys.argv) == 1:
        demo()
    else:
        # O exit code propaga a falha de persistência para o workflow/cron —
        # sem ele, um CSV que não gravou terminava o job em verde.
        sys.exit(main())
