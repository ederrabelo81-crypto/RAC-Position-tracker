"""
scrapers/leroy_merlin.py — Scraper da Leroy Merlin Brasil (leroymerlin.com.br).

Estratégia (em ordem de prioridade):
  1. Algolia API direta — Leroy expõe appId/apiKey/indexName no HTML da página.
     POST https://{appId}-dsn.algolia.net/1/indexes/{indexName}/query
     Resposta: {"hits": [...], "nbPages": N}
  2. Intercepção XHR da API Algolia (algolia.net) — captura chamadas do JS client.
  3. Parse DOM com cadeia de seletores fallback.
  4. Debug HTML dump em logs/ quando 0 itens.

Plataforma: Next.js + Algolia InstantSearch (client-side rendering).
Paginação: page param 0-indexed na Algolia API.

Seller / buy box (Jul/2026)
---------------------------
O índice Algolia só expõe o seller como ObjectId opaco em ``marketplaceSellers``
— não há nome em campo algum. A resolução acontece em camadas de custo zero
(mapa estático → cache em disco → campos inline do hit) e, para o que sobra,
abrindo **1 PDP por seller novo** (não por produto), com o resultado persistido
em ``data/leroy_sellers.json``. Ver `utils/leroy_sellers.py`.
"""

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus

import requests
from bs4 import BeautifulSoup, Tag
from loguru import logger
from tenacity import retry, stop_after_attempt, wait_exponential

from config import MAX_PAGES, LOGS_DIR
from scrapers.base import BaseScraper
from scrapers.local_browser import get_local_browser, is_local_chrome_enabled
from scrapers.playwright_runtime import is_target_closed
from utils.leroy_sellers import (
    LEROY_CANONICAL,
    SELLER_LABEL_PATTERN,
    LeroySellerCache,
    extract_buybox_winner,
    extract_seller_from_pdp,
    is_leroy_self,
)
from utils.leroy_ads import (
    SPONSORED_LABEL_PATTERN,
    SponsoredItem,
    extract_sponsored,
    fill_serp_template,
    is_not_found_page,
    is_search_results_url,
    leroy_product_id,
    organic_before_shelf,
    serp_url_template,
)
from utils.leroy_price import PdpPrice, extract_pdp_price
from utils.keyword_taxonomy import CATEGORIA_PDP, pdp_keyword
from utils.seller_names import normalize_seller_name, seller_key
from utils.text import parse_price, parse_rating, parse_review_count, now_brt

_ITEMS_PER_PAGE = 24

# Mapeamento estático de IDs MongoDB (marketplaceSellers) → nomes de seller.
# IDs são estáveis. Serve como semente: o cache persistente
# (data/leroy_sellers.json) é populado automaticamente via PDP e tem prioridade
# de escrita, mas este mapa continua valendo para correções manuais.
LEROY_SELLER_ID_MAP: dict[str, str] = {
    "6353074400c2dc08ca5a2114": "Elgin",
}

# Sentinela usada quando nem o cache nem o PDP identificam o lojista.
UNRESOLVED_SELLER = "3P (não identificado)"

# --- Resolução via PDP (única fonte que expõe o nome do lojista) -------------
# O índice Algolia só traz o ObjectId do seller; o nome aparece apenas no PDP
# ("Vendido e entregue por X"). Como a chave é o *seller ID* e não o produto,
# basta 1 PDP por ID novo — dezenas por run na primeira coleta, ~zero depois,
# graças ao cache em disco.
#
# O .env do projeto só é carregado tarde (por `utils/supabase_client`, no fim do
# main.py), então sem este load explícito os knobs abaixo só funcionariam como
# variável de ambiente de shell. Mesmo padrão já usado por supabase_client.py e
# import_history.py; `load_dotenv` não sobrescreve o que já está no ambiente.
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:  # python-dotenv é opcional em alguns ambientes de CI
    pass

_PDP_RESOLVE_ENABLED = os.environ.get("LEROY_PDP_RESOLVE", "1") not in ("0", "false", "False")
_PDP_MAX_PER_RUN = int(os.environ.get("LEROY_PDP_MAX_PER_RUN", "40") or 40)
_PDP_TIMEOUT = float(os.environ.get("LEROY_PDP_TIMEOUT", "12") or 12)
# Intervalo entre PDPs consecutivos — protege contra o rate-limit que zerou as
# resoluções na primeira execução real.
_PDP_MIN_INTERVAL = float(os.environ.get("LEROY_PDP_MIN_INTERVAL", "1.5") or 1.5)
_PDP_MAX_INTERVAL = float(os.environ.get("LEROY_PDP_MAX_INTERVAL", "3.5") or 3.5)

# Piso de tamanho para considerar a resposta um PDP de verdade. Em produção o
# PDP mediu 339 KB e o challenge 3 KB — 20 KB fica folgadamente entre os dois.
_PDP_MIN_BYTES = int(os.environ.get("LEROY_PDP_MIN_BYTES", "20000") or 20000)

# --- Buy box por produto (Set/2026) -----------------------------------------
# O índice não diz quem vence a buy box: a oferta 1P da Leroy nem aparece em
# `marketplaceSellers`, e com 2+ sellers listados nada indica o vencedor. Só o
# PDP mostra ("Vendido e entregue por X"). Por isso cada produto com oferta de
# marketplace tem o PDP aberto **a cada execução** — o vencedor é observação
# do turno, não atributo do produto (mesma regra da Amazon: sem cache
# persistente, senão a série congelaria no vencedor da 1ª leitura).
# Custo medido em 29–30/09/2026: ~130 produtos distintos por turno.
_BUYBOX_PDP_ENABLED = os.environ.get("LEROY_BUYBOX_PDP", "1") not in ("0", "false", "False")
_BUYBOX_MAX_PER_RUN = int(os.environ.get("LEROY_BUYBOX_MAX_PER_RUN", "200") or 200)
# PDPs seguidos sem rótulo de vendedor = bloqueio ou layout novo, não produto
# fora do ar. Aborta a passada em vez de varrer a lista inteira à toa.
_BUYBOX_MAX_FALHAS_SEGUIDAS = 5
# PDPs via requests que chegam íntegros mas sem o rótulo (shell sem hidratar)
# antes de desistir do caminho leve para a buy box e ir direto ao browser.
_BUYBOX_REQUESTS_SEM_ROTULO_MAX = 3

# --- Preço lido no PDP (Out/2026) -------------------------------------------
# `averagePromotionalPrice` do índice é uma MÉDIA, não o preço do site: o Split
# Vize Midea 12K quente/frio (371381) ficou meses a R$ 1.091,25, abaixo do
# modelo só frio, e virou o piso do Daily Price Vision. O preço praticado sai do
# JSON-LD do PDP (`utils/leroy_price.py`), lido a cada execução — mesma regra da
# buy box: observação do turno, sem cache persistente. Os PDPs que a passada de
# buy box já abre não custam nada a mais; o resto (~300 produtos distintos por
# turno, medido em 26–28/10/2026) vai por `requests`, com o mesmo espaçamento.
_PRECO_PDP_ENABLED = os.environ.get("LEROY_PRECO_PDP", "1") not in ("0", "false", "False")
_PRECO_MAX_PER_RUN = int(os.environ.get("LEROY_PRECO_MAX_PER_RUN", "600") or 600)
# Sem leitura do PDP, a linha fica SEM preço. `1` volta a gravar a média do
# índice nesse caso — só como contingência consciente (bloqueio prolongado):
# a média é o número que estes PDPs existem para substituir.
_PRECO_MEDIA_FALLBACK = os.environ.get("LEROY_PRECO_MEDIA_FALLBACK", "0") in ("1", "true", "True")
# PDPs íntegros seguidos sem preço no JSON-LD = layout novo; seguidos sem chegar
# = bloqueio. Em ambos, a passada aborta em vez de gastar o turno à toa.
_PRECO_MAX_FALHAS_SEGUIDAS = 8

# --- Produtos patrocinados (Nov/2026) ----------------------------------------
# A busca sai da Algolia, que só tem o resultado ORGÂNICO — anúncio nenhum
# passa por ela, e a Leroy nunca apareceu no 📣 Share of Voice Patrocinado. A
# Leroy mostra mídia em duas prateleiras fora do grid: "Produtos patrocinados"
# na página de busca e outra dentro do PDP. As duas só existem no HTML
# renderizado, então são lidas no browser (Chrome local quando ligado) e
# interpretadas por `utils/leroy_ads.py`.
_ADS_SERP_ENABLED = os.environ.get("LEROY_ADS_SERP", "1") not in ("0", "false", "False")
_ADS_PDP_ENABLED = os.environ.get("LEROY_ADS_PDP", "1") not in ("0", "false", "False")
# Espera da prateleira hidratar na busca (ms). Busca sem anúncio paga o teto
# inteiro — por isso não é maior.
_ADS_SERP_TIMEOUT = float(os.environ.get("LEROY_ADS_TIMEOUT", "6000") or 6000)
# PDPs abertos POR KEYWORD só para ler a prateleira de patrocinados (os do topo
# orgânico). Os PDPs que buy box/preço já abrem no browser são lidos de graça,
# mas sem rolar a página — a prateleira do PDP é carregada sob demanda.
_ADS_PDP_AMOSTRA = int(os.environ.get("LEROY_ADS_PDP_AMOSTRA", "2") or 0)
_ADS_PDP_TIMEOUT = float(os.environ.get("LEROY_ADS_PDP_TIMEOUT", "3000") or 3000)
_TAG_ADS_SERP = "Patrocinado (busca)"
# Teto da espera pelos cards da prateleira depois do título (ms).
_ADS_CARDS_TIMEOUT = float(os.environ.get("LEROY_ADS_CARDS_TIMEOUT", "4000") or 4000)

# Tempo máximo esperando o bloco de seller hidratar no browser.
_PDP_HYDRATE_TIMEOUT = float(os.environ.get("LEROY_PDP_HYDRATE_TIMEOUT", "10000") or 10000)
# PDP aberto SÓ pelo preço: o JSON-LD vem no SSR, então não há rótulo a esperar —
# só o bloco ``ld+json`` existir (curto: cobre o challenge que se resolve sozinho
# e recarrega a página, sem pagar os 10s da hidratação do seller).
_PRECO_LD_TIMEOUT = float(os.environ.get("LEROY_PRECO_LD_TIMEOUT", "4000") or 4000)
_HOME_URL = "https://www.leroymerlin.com.br/"
# Tentativas de warm-up da home por execução (cada uma custa até ~45s).
_PDP_WARMUP_TENTATIVAS = 3

# Marcadores de página de challenge/bloqueio. Akamai & cia costumam responder
# HTTP 200 com um interstitial de JS, indistinguível de um PDP pelo tamanho.
# Só afeta a contagem de strikes do caminho leve — o browser é tentado de
# qualquer forma antes de desistir de um seller.
_PDP_CHALLENGE_MARKERS = (
    "px-captcha",
    "challenge-form",
    "captcha-delivery",
    "access denied",
    "acesso negado",
    "unusual traffic",
)

_PDP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
}

# Algolia credentials exposed in the Leroy Merlin page HTML
_ALGOLIA_APP_ID    = "1CF3ZT43ZU"
_ALGOLIA_API_KEY   = "28e054533dcdd3d71379fc3f38e78f1e"
_ALGOLIA_INDEX     = "production_products"
_ALGOLIA_SEARCH_URL = (
    f"https://{_ALGOLIA_APP_ID}-dsn.algolia.net"
    f"/1/indexes/{_ALGOLIA_INDEX}/query"
)
_ALGOLIA_HEADERS = {
    "X-Algolia-Application-Id": _ALGOLIA_APP_ID,
    "X-Algolia-API-Key": _ALGOLIA_API_KEY,
    "Content-Type": "application/json",
}

_SELECTORS = {
    "item_candidates": [
        # data-testid (Next.js padrão Leroy)
        '[data-testid="product-card"]',
        '[data-testid="product-item"]',
        '[data-testid="product"]',
        '[data-cy="product-card"]',
        # Leroy Merlin styled-components e design system
        'li[class*="ProductCard"]',
        'li[class*="product-card"]',
        'div[class*="ProductCard"]',
        'article[class*="product"]',
        '[class*="Card__Wrapper"]',
        '[class*="ProductList__Item"]',
        # Fallback estrutural
        'li > a[href*="/p/"]',
        'li > a[href*="/produto/"]',
        'ul[class*="product"] > li',
        'ul[class*="Product"] > li',
    ],
    "title_candidates": [
        '[data-testid="product-title"]',
        '[data-testid="product-name"]',
        '[class*="ProductTitle"]',
        '[class*="product-title"]',
        '[class*="ProductName"]',
        'h2[class*="sc-"]',
        'h3[class*="sc-"]',
        'h2', 'h3',
    ],
    "price_candidates": [
        '[data-testid="product-price"]',
        '[data-testid="price"]',
        '[class*="ProductPrice"]',
        '[class*="PriceTag"]',
        '[class*="product-price"]',
        '[class*="Price__Value"]',
        'span[class*="price"]',
    ],
    "rating_candidates": [
        '[data-testid="rating"]',
        '[class*="RatingStars"]',
        '[class*="rating-value"]',
        '[class*="Rating"]',
    ],
    "review_count_candidates": [
        '[data-testid="review-count"]',
        '[class*="ReviewCount"]',
        '[class*="rating-count"]',
    ],
    "tag_candidates": [
        '[data-testid="badge"]',
        '[class*="ProductBadge"]',
        '[class*="product-tag"]',
        '[class*="Badge"]',
        '[class*="Label"]',
    ],
    "bot_check": "#px-captcha, #challenge-form, [class*='bot-check']",
}

# Padrões de URL para XHR interception (Algolia + APIs internas)
_API_URL_PATTERNS = [
    "algolia.net",
    "algolia.io",
    "/api/v3/search",
    "/api/v3/products",
    "/api/catalog",
    "product-search",
]


class LeroyMerlinScraper(BaseScraper):
    """Scraper modular para Leroy Merlin Brasil."""

    platform_name = "Leroy Merlin"

    def __init__(self, headless: bool = True) -> None:
        super().__init__(headless=headless)
        self._captured_products: List[Dict] = []
        self._dynamic_seller_cache: dict[str, str] = {}
        self._seller_warned: set[str] = set()  # IDs already warned — suppresses repeat WARNINGs
        # Cache persistente id → nome (data/leroy_sellers.json). Sobrevive entre
        # runs, então o custo de PDP é pago uma vez por seller novo.
        self._seller_cache = LeroySellerCache()
        self._pdp_session: Optional[requests.Session] = None
        self._pdp_budget = _PDP_MAX_PER_RUN
        self._pdp_requests_strikes = 0  # falhas seguidas do caminho leve (requests)
        # IDs já tentados nesta execução — impede queimar as tentativas
        # transitórias de um seller em várias páginas do mesmo run.
        self._pdp_attempted_this_run: set[str] = set()
        # A oferta própria da Leroy NÃO entra em `marketplaceSellers`: um
        # produto com `marketplaceSellers == [X]` pode ter a Leroy vendendo
        # junto e ganhando a buy box (item 3962339062, 30/09/2026). O PDP desse
        # produto diz "LEROY MERLIN" e não revela o nome de X. A URL fica
        # marcada para não ser repetida, e X volta a ser tentado por outro
        # produto — no mesmo run, inclusive (`_pdp_retry_ids`).
        self._pdp_urls_leroy_buybox: set[str] = set()
        self._pdp_retry_ids: set[str] = set()
        # Buy box por produto — estado da EXECUÇÃO, nunca persistido.
        self._buybox_pdp_enabled = _BUYBOX_PDP_ENABLED
        self._buybox_budget = _BUYBOX_MAX_PER_RUN
        self._buybox_lidos: Dict[str, Optional[str]] = {}  # URL → vencedor
        self._buybox_falhas_seguidas = 0
        self._buybox_abortado = False
        self._buybox_requests_sem_rotulo = 0
        # Preço do PDP — estado da EXECUÇÃO, nunca persistido (URL → leitura).
        self._preco_pdp_enabled = _PRECO_PDP_ENABLED
        self._preco_budget = _PRECO_MAX_PER_RUN
        self._precos_lidos: Dict[str, PdpPrice] = {}
        self._preco_falhas_seguidas = 0
        self._preco_abortado = False
        # Aba dos PDPs no Chrome local (RAC_LOCAL_CHROME=1): IP residencial e
        # perfil com histórico, o que a Leroy aceita — o Chrome próprio do
        # BaseScraper (perfil zerado) leva challenge de ~1,5 KB (29/10/2026).
        self._pdp_local_page: Any = None
        self._pdp_local_lb: Any = None
        self._pdp_local_indisponivel = False
        self._pdp_local_aquecido = False
        self._pdp_warmup_restantes = _PDP_WARMUP_TENTATIVAS
        # Patrocinados — estado da KEYWORD em curso (zerado em cada search()).
        # Fora de search() (Mais Vendidos usa os PDPs) `_ads_kw` é None e
        # nada é registrado.
        self._ads_kw: Optional[str] = None
        # URL do PDP → anúncios lidos nele. A leitura COM rolagem substitui a
        # rápida (a prateleira carrega sob demanda e pode ter vindo pela metade).
        self._ads_pdp_lidos: Dict[str, List[SponsoredItem]] = {}
        self._ads_pdp_rolados: set[str] = set()         # PDPs lidos COM rolagem
        # URL de busca aprendida do próprio site (``{kw}`` no lugar do termo)
        # quando a montada por `_build_url` cai na página de erro.
        self._serp_template: Optional[str] = None
        self._serp_busca_quebrada = False   # o campo de busca também falhou
        # Orgânicos que a página mostra ANTES da prateleira de patrocinados da
        # busca em curso — desloca a Posição Geral dos anúncios.
        self._ads_serp_offset = 0
        self._seller_metrics: dict[str, int] = {
            "total_hits": 0,
            "marketplace_sellers_absent": 0,    # 1P puro
            "marketplace_sellers_list_dict": 0,  # Caso A — dict inline
            "marketplace_sellers_list_str": 0,   # Caso B — MongoDB ID
            "marketplace_sellers_dict": 0,       # Caso C
            "resolved_via_static_map": 0,
            "resolved_via_disk_cache": 0,
            "resolved_via_dynamic_cache": 0,
            "resolved_via_inline_hit": 0,
            "resolved_via_pdp": 0,
            "pdp_leroy_na_buybox": 0,     # PDP mostrou a Leroy, não o seller pendente
            "buybox_pdp_abertos": 0,      # PDPs abertos pela passada de buy box
            "buybox_leroy": 0,            # produto 3P-listado com a Leroy vencendo
            "buybox_3p": 0,               # vencedor 3P lido no PDP
            "buybox_sem_leitura": 0,      # precisava de PDP e ficou sem vencedor
            "resolved_via_buybox_pdp": 0, # seller ID aprendido pelo vencedor
            "resolved_via_scalar_fields": 0,
            "pdp_fetch_attempts": 0,
            "pdp_fetch_failures": 0,
            "pdp_bloqueios": 0,          # página não chegou (bloqueio/rate-limit)
            "fallback_3p_unidentified": 0,
            "fallback_leroy_default": 0,
            "preco_pdp_lido": 0,          # preço praticado lido no JSON-LD
            "preco_pdp_indisponivel": 0,  # PDP diz indisponível → sem preço
            "preco_pdp_abertos": 0,       # PDPs abertos SÓ pelo preço
            "preco_pdp_menor_oferta": 0,  # 2+ ofertas sem casar o vencedor: ficou a menor
            "preco_sem_leitura": 0,       # sem PDP lido → sem preço (ou média)
            "preco_media_fallback": 0,    # gravou a média (LEROY_PRECO_MEDIA_FALLBACK=1)
            "ads_serp": 0,                # anúncios lidos na prateleira da busca
            "ads_serp_tambem_organico": 0, # anúncio que também está no orgânico
            "ads_pdp_paginas": 0,         # PDPs lidos à procura de patrocinados
            "ads_pdp": 0,                 # anúncios (com repetição) vistos em PDPs
        }
        if len(self._seller_cache):
            logger.info(
                f"[{self.platform_name}] Cache de sellers: "
                f"{len(self._seller_cache)} IDs conhecidos"
            )

    # ------------------------------------------------------------------
    # URL
    # ------------------------------------------------------------------

    @staticmethod
    def _build_url(keyword: str, page: int = 1) -> str:
        """URL da página de busca.

        Formato de 10/11/2026, copiado das sugestões do campo de busca do
        próprio site: ``/search?term=<kw>&searchTerm=<kw>&searchType=default``.
        O antigo ``/busca?term=<kw>`` abre "não localizamos a página
        pesquisada". A paginação (``&page=N``) não foi confirmada na tela — a
        busca orgânica pagina pela Algolia, não por esta URL.
        """
        encoded = quote_plus(keyword)
        base = (
            f"https://www.leroymerlin.com.br/search?term={encoded}"
            f"&searchTerm={encoded}&searchType=default"
        )
        return f"{base}&page={page}" if page > 1 else base

    # ------------------------------------------------------------------
    # Estratégia 1: Algolia API direta
    # ------------------------------------------------------------------

    def _algolia_search(
        self,
        keyword: str,
        keyword_category_map: dict,
        page: int,
        page_offset: int,
    ) -> List[Dict[str, Any]]:
        """
        Consulta diretamente a API Algolia da Leroy Merlin.
        Usa as credenciais públicas expostas no HTML da página.
        """
        payload = {
            "query": keyword,
            "hitsPerPage": _ITEMS_PER_PAGE,
            "page": page - 1,  # Algolia é 0-indexed
            # Sem attributesToRetrieve → retorna todos os campos do hit.
            # Isso nos permite descobrir os campos reais de preço/título
            # e evita o problema de 0% de preços causado por whitelist incompleta.
        }
        try:
            resp = requests.post(
                _ALGOLIA_SEARCH_URL,
                headers=_ALGOLIA_HEADERS,
                json=payload,
                timeout=5,   # fail fast — DNS falha em <1s no Windows (Errno 11001)
            )
            resp.raise_for_status()
            data = resp.json()
            
            # NOVO 08/mai/2026: Suportar múltiplas estruturas de resposta Algolia
            # A API pode retornar hits em diferentes chaves dependendo do versioning
            hits = (
                data.get("hits", [])
                or (data.get("results", [{}])[0].get("hits", []) if data.get("results") else [])
                or data.get("products", [])
                or data.get("data", [])
                or []
            )
            
            nb_pages = data.get("nbPages", 1)
            if hits:
                logger.info(
                    f"[{self.platform_name}] Algolia: {len(hits)} hits "
                    f"(página {page}/{nb_pages})"
                )
                debug_env = os.environ.get("LEROY_DEBUG_HITS")
                if debug_env:
                    try:
                        n = int(debug_env)
                    except ValueError:
                        n = 10
                    log_dir = Path(LOGS_DIR)
                    log_dir.mkdir(parents=True, exist_ok=True)
                    safe_kw = keyword[:30].replace(" ", "_").replace("/", "-")
                    debug_path = log_dir / f"leroy_hits_{safe_kw}_{int(time.time())}.json"
                    with open(debug_path, "w", encoding="utf-8") as fh:
                        json.dump(hits[:n], fh, ensure_ascii=False, indent=2)
                    logger.debug(f"[{self.platform_name}] Hits raw salvos: {debug_path}")
                return self._parse_algolia_hits(hits, keyword, keyword_category_map, page_offset)
            logger.debug(f"[{self.platform_name}] Algolia: 0 hits para '{keyword}' página {page}")
            return []
        except Exception as e:
            logger.warning(f"[{self.platform_name}] Algolia API erro: {e}")
            return []

    def _lookup_seller_id(self, seller_id: str) -> Optional[str]:
        """
        Resolve um seller ID **sem custo de rede**.

        Camadas: mapa estático → cache em disco → cache da execução atual.
        A resolução cara (PDP) fica em `_resolve_via_pdp`, chamada só para os
        IDs que sobram depois desta.

        Args:
            seller_id: ObjectId vindo de ``marketplaceSellers``.

        Returns:
            Nome do seller, ou None se nenhum cache conhece o ID.
        """
        if not seller_id or not isinstance(seller_id, str):
            return None

        if seller_id in LEROY_SELLER_ID_MAP:
            self._seller_metrics["resolved_via_static_map"] += 1
            return LEROY_SELLER_ID_MAP[seller_id]

        cached = self._seller_cache.get(seller_id)
        if cached:
            self._seller_metrics["resolved_via_disk_cache"] += 1
            return cached

        if seller_id in self._dynamic_seller_cache:
            self._seller_metrics["resolved_via_dynamic_cache"] += 1
            return self._dynamic_seller_cache[seller_id]

        return None

    # ------------------------------------------------------------------
    # Resolução via PDP
    # ------------------------------------------------------------------

    def _fetch_pdp_requests(self, url: str) -> Optional[str]:
        """
        Caminho leve: baixa o PDP com ``requests``, sem browser.

        Descarta respostas que não são PDP renderizado — status != 200, corpo
        <1KB ou marcadores de challenge (Akamai responde HTTP 200 com
        interstitial de JS, que passaria pelo teste de tamanho).

        Args:
            url: URL absoluta do PDP.

        Returns:
            HTML da página, ou None se a resposta for inutilizável.
        """
        if self._pdp_session is None:
            self._pdp_session = requests.Session()
            self._pdp_session.headers.update(_PDP_HEADERS)

        try:
            resp = self._pdp_session.get(url, timeout=_PDP_TIMEOUT, allow_redirects=True)
            html = resp.text or ""
            if resp.status_code == 200 and len(html) > 1024:
                lowered = html[:20_000].lower()
                marker = next(
                    (m for m in _PDP_CHALLENGE_MARKERS if m in lowered), None
                )
                if marker is None:
                    self._pdp_requests_strikes = 0
                    self._registrar_ads_pdp(url, html)
                    return html
                logger.debug(
                    f"[{self.platform_name}] PDP via requests bloqueado "
                    f"(marcador '{marker}'): {url[:80]}"
                )
            else:
                logger.debug(
                    f"[{self.platform_name}] PDP via requests inutilizável "
                    f"(HTTP {resp.status_code}, {len(html)} bytes): {url[:80]}"
                )
            self._pdp_requests_strikes += 1
        except requests.RequestException as exc:
            self._pdp_requests_strikes += 1
            logger.debug(f"[{self.platform_name}] PDP via requests falhou: {exc}")

        if self._pdp_requests_strikes == 3:
            logger.info(
                f"[{self.platform_name}] PDP via requests indisponível "
                "(3 falhas) — usando o browser para o resto do run."
            )
        return None

    def _pagina_pdp(self) -> Any:
        """
        Aba onde os PDPs são abertos: a do Chrome local quando ligado, senão a
        do browser próprio.

        A busca sai do Algolia; o browser próprio fica para o fallback de busca
        (DOM/XHR) e os screenshots. Os PDPs são outra história: é neles que o
        perfil zerado do browser próprio leva challenge. Com
        ``RAC_LOCAL_CHROME=1`` a aba é aberta (uma vez, com warm-up na home) no
        Chrome compartilhado, o mesmo que destravou Magalu e Casas Bahia.

        Returns:
            Página Playwright, ou None quando não há browser nenhum.
        """
        if self._pdp_local_page is not None:
            try:
                if not self._pdp_local_page.is_closed():
                    self._aquecer_pdp_local()
                    return self._pdp_local_page
            except Exception:
                pass
            self._pdp_local_page = None
        if not self._pdp_local_indisponivel and is_local_chrome_enabled():
            lb = get_local_browser()
            page = lb.new_page() if lb is not None else None
            if page is not None:
                page.set_default_timeout(30_000)
                self._pdp_local_lb = lb
                self._pdp_local_page = page
                # Aba nova pode ser de um Chrome reconectado, cujo warm-up o
                # LocalBrowser já esqueceu. Reavalia; no mesmo Chrome o
                # `warmup` é idempotente por host e não navega de novo.
                self._pdp_local_aquecido = False
                self._pdp_warmup_restantes = max(self._pdp_warmup_restantes, 1)
                self._aquecer_pdp_local()
                logger.info(
                    f"[{self.platform_name}] PDPs no Chrome real local (perfil "
                    "compartilhado, IP residencial)"
                )
                return page
            # Uma vez por execução: sem Chrome local agora, sem insistir a cada PDP.
            self._pdp_local_indisponivel = True
            logger.warning(
                f"[{self.platform_name}] RAC_LOCAL_CHROME ligado mas o Chrome local "
                "não abriu — PDPs no browser próprio (sujeito a challenge)"
            )
        return self._page

    def _aquecer_pdp_local(self) -> None:
        """
        Warm-up da home na aba local, até ``_PDP_WARMUP_TENTATIVAS`` vezes.

        Falha de warm-up (rede, home lenta) não descarta a aba: o perfil
        residencial ainda é o melhor caminho que existe. Mas também não fica
        dada como aquecida — a próxima abertura de PDP tenta de novo, com teto
        para não pagar 45s de goto em cada PDP de um turno sem rede.
        """
        if self._pdp_local_aquecido or self._pdp_warmup_restantes <= 0:
            return
        self._pdp_warmup_restantes -= 1
        try:
            self._pdp_local_aquecido = bool(
                self._pdp_local_lb.warmup(
                    self._pdp_local_page, _HOME_URL, host_key="leroymerlin"
                )
            )
        except Exception as exc:
            logger.debug(f"[{self.platform_name}] Warm-up da home falhou: {exc}")
        if not self._pdp_local_aquecido:
            logger.warning(
                f"[{self.platform_name}] Warm-up da home no Chrome local falhou "
                f"({self._pdp_warmup_restantes} tentativa(s) restante(s))"
            )

    def _abrir_pdp_browser(self, url: str, aguardar_rotulo: bool) -> Optional[str]:
        """
        Carrega o PDP no browser e devolve o HTML.

        Args:
            url: URL absoluta do PDP.
            aguardar_rotulo: espera o "Vendido e entregue por" hidratar (buy box
                e nome do seller). False para o preço, que está no JSON-LD do
                SSR — esperar o rótulo custaria até 10s por PDP à toa.

        Returns:
            HTML renderizado, ou None se não houver browser ou a navegação falhar.
        """
        page = self._pagina_pdp()
        if page is None:
            return None
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        except Exception as exc:
            if page is self._pdp_local_page and is_target_closed(exc):
                # Janela do Chrome local fechada: a próxima chamada reabre.
                self._pdp_local_page = None
            logger.debug(f"[{self.platform_name}] PDP via browser falhou: {exc}")
            return None

        if not aguardar_rotulo:
            try:
                page.wait_for_selector(
                    'script[type="application/ld+json"]',
                    state="attached",
                    timeout=_PRECO_LD_TIMEOUT,
                )
            except Exception:
                logger.debug(
                    f"[{self.platform_name}] PDP sem JSON-LD em "
                    f"{_PRECO_LD_TIMEOUT:.0f}ms — seguindo com o HTML disponível"
                )
        else:
            # O PDP é Next.js: no `domcontentloaded` só existe o shell, e o
            # bloco "Vendido e entregue por" ainda não foi hidratado. Ler
            # content() aqui devolve HTML sem seller nenhum — era isso que fazia
            # 100% das resoluções falharem em produção (jul/2026).
            try:
                # Mesmo padrão que o parser e o probe usam (fonte única em
                # utils.leroy_sellers): divergir aqui faz o diagnóstico dizer
                # "hidratou" onde esta espera não reconhece, e gasta o timeout
                # inteiro mais o fallback de rede em cada PDP.
                page.wait_for_function(
                    f"() => /{SELLER_LABEL_PATTERN}/i.test(document.body.innerText)",
                    timeout=_PDP_HYDRATE_TIMEOUT,
                )
            except Exception:
                # Não é fatal: o payload do App Router pode trazer o seller
                # mesmo sem o texto renderizado. Última chance à rede acalmar.
                logger.debug(
                    f"[{self.platform_name}] Rótulo de seller não hidratou em "
                    f"{_PDP_HYDRATE_TIMEOUT:.0f}ms — seguindo com o HTML disponível"
                )
                try:
                    page.wait_for_load_state("networkidle", timeout=5_000)
                except Exception:
                    pass

        try:
            html = page.content()
        except Exception as exc:
            logger.debug(f"[{self.platform_name}] content() do PDP falhou: {exc}")
            return None
        self._registrar_ads_pdp(url, html)
        return html

    def _fetch_pdp_browser(self, url: str) -> Optional[str]:
        """PDP no browser esperando o rótulo do seller (buy box / nome do seller)."""
        return self._abrir_pdp_browser(url, aguardar_rotulo=True)

    def _fetch_pdp_browser_preco(self, url: str) -> Optional[str]:
        """PDP no browser só pelo preço: sem esperar o rótulo do seller."""
        return self._abrir_pdp_browser(url, aguardar_rotulo=False)

    def fechar_pdp_local(self) -> None:
        """
        Fecha a aba dos PDPs no Chrome local, se aberta.

        A aba é nossa; a janela é compartilhada e fechada no fim da coleta
        (close_local_browser). Público porque quem usa o scraper sem o context
        manager (Mais Vendidos) também abre a aba e precisa fechá-la — senão o
        Chrome persistente acumula uma aba por execução.
        """
        if self._pdp_local_page is not None:
            try:
                if not self._pdp_local_page.is_closed():
                    self._pdp_local_page.close()
            except Exception:
                pass
            self._pdp_local_page = None

    def _close(self) -> None:
        self.fechar_pdp_local()
        super()._close()

    @staticmethod
    def _looks_like_pdp(html: str) -> bool:
        """
        Indica se o HTML é plausivelmente um PDP, e não um challenge/erro.

        Dois sinais, ambos calibrados na evidência de produção (jul/2026): o PDP
        real mediu **339.544 bytes**, o bloqueio **3.126** — daí o piso de
        tamanho — e nenhum marcador de challenge pode estar presente.

        Args:
            html: HTML recebido de qualquer um dos caminhos de fetch.

        Returns:
            True quando vale julgar uma falha de extração como definitiva.
        """
        if not html or len(html) < _PDP_MIN_BYTES:
            return False
        # Varre o documento inteiro, não só o começo: um interstitial grande pode
        # trazer o marcador depois dos primeiros KB. A assimetria justifica o
        # custo (~1ms) e o risco de falso positivo — esta função só é consultada
        # quando a extração *já falhou*, então errar para "bloqueio" custa uma
        # nova tentativa na próxima coleta, enquanto errar para "página íntegra"
        # custa 7 dias de quarentena.
        lowered = html.lower()
        return not any(m in lowered for m in _PDP_CHALLENGE_MARKERS)

    def _resolve_via_pdp(self, seller_id: str, product_url: Optional[str]) -> Optional[str]:
        """
        Abre o PDP de um produto do seller e extrai o nome do lojista.

        É a única fonte que expõe o nome ("Vendido e entregue por X") — o índice
        Algolia só carrega o ObjectId. Custa 1 requisição por *seller novo*
        (não por produto), e o resultado é persistido em disco.

        Args:
            seller_id: ObjectId do seller a resolver.
            product_url: URL de um PDP representativo desse seller.

        Returns:
            Nome do seller, ou None (quota estourada, sem URL, fetch falhou ou
            o PDP não expôs o lojista).
        """
        if not _PDP_RESOLVE_ENABLED or not product_url:
            return None
        if self._pdp_budget <= 0:
            return None
        # Uma tentativa por seller **por execução**. O mesmo ID reaparece em
        # várias páginas/keywords, e sem esta trava um run bloqueado gastaria as
        # 3 tentativas transitórias de uma vez, jogando o seller na quarentena
        # de 7 dias — exatamente o que a classificação transitória evita.
        if (
            seller_id in self._pdp_attempted_this_run
            and seller_id not in self._pdp_retry_ids
        ):
            return None
        if product_url in self._pdp_urls_leroy_buybox:
            return None
        if not self._seller_cache.should_retry(seller_id):
            return None

        self._pdp_attempted_this_run.add(seller_id)
        self._pdp_retry_ids.discard(seller_id)
        self._pdp_budget -= 1
        self._seller_metrics["pdp_fetch_attempts"] += 1

        # Escada de estratégias: o caminho leve não é conclusivo. Uma página de
        # challenge com HTTP 200 pode escapar dos marcadores, e um PDP pode ter
        # layout que a extração não alcança — desistir no primeiro fetch
        # colocaria o seller em quarentena de 7 dias sem nunca tentar o browser.
        strategies = []
        if self._pdp_requests_strikes < 3:
            strategies.append(self._fetch_pdp_requests)
        strategies.append(self._fetch_pdp_browser)

        name: Optional[str] = None
        pagina_chegou = False
        leroy_na_buybox = False
        for fetch in strategies:
            html = fetch(product_url)
            if not html:
                continue
            # HTML não-vazio não significa PDP: o bloqueio observado em produção
            # veio pelo browser com 3.126 bytes de challenge. Tratá-lo como
            # "página chegou" faria a falha ser julgada definitiva e o seller
            # ficaria 7 dias sem nova tentativa — o oposto do pretendido.
            if self._looks_like_pdp(html):
                pagina_chegou = True
            # O PDP já baixado também diz quem vence a buy box do produto — a
            # passada de buy box não precisa reabri-lo neste run.
            vencedor = extract_buybox_winner(html)
            # Substitui também um None (leitura de buy box que falhou antes):
            # leitura boa sempre vence a falha.
            if vencedor and self._buybox_lidos.get(product_url) is None:
                self._buybox_lidos[product_url] = vencedor
            self._registrar_preco(product_url, html, vencedor)
            candidate = extract_seller_from_pdp(html, seller_id)
            if candidate and not is_leroy_self(candidate):
                name = candidate
                break
            if candidate:
                # A Leroy venceu a buy box deste produto: a página chegou e é
                # legível, mas não diz o nome do seller pendente. O browser
                # mostraria o mesmo — não vale o segundo fetch.
                leroy_na_buybox = True
                break

        if not name and leroy_na_buybox:
            # Inconclusivo, não definitivo: com quarentena de 7 dias o seller
            # nunca seria tentado por um produto em que a Leroy não vende.
            self._seller_metrics["pdp_leroy_na_buybox"] += 1
            self._pdp_urls_leroy_buybox.add(product_url)
            self._pdp_retry_ids.add(seller_id)
            self._seller_cache.mark_failed(seller_id, product_url, transient=True)
            logger.debug(
                f"[{self.platform_name}] PDP de {seller_id} mostrou a Leroy na "
                f"buy box — seller segue pendente: {product_url[:80]}"
            )
            return None

        if not name:
            self._seller_metrics["pdp_fetch_failures"] += 1
            if not pagina_chegou:
                self._seller_metrics["pdp_bloqueios"] += 1
            # Página que não chegou é falha transitória (bloqueio/rate-limit) e
            # não merece a quarentena cheia — comprovado em produção, onde a
            # mesma URL devolveu 3 KB e, minutos depois, 339 KB.
            self._seller_cache.mark_failed(
                seller_id, product_url, transient=not pagina_chegou
            )
            return None

        self._seller_cache.put(seller_id, name)
        self._dynamic_seller_cache[seller_id] = name
        self._seller_metrics["resolved_via_pdp"] += 1
        logger.info(
            f"[{self.platform_name}] Seller resolvido via PDP: {seller_id} → {name}"
        )
        return name

    # Scalar fields in the Algolia hit that may carry the seller name directly.
    # NOTE: "brand" intentionally excluded — product attribute, not a seller.
    _SELLER_NAME_FIELDS = (
        "sellerName",
        "seller",
        "merchant",
        "marketplace_seller",
        "vendorName",
        "storeName",
    )

    # Normalized names that identify Leroy Merlin's own 1P seller entry,
    # used to skip the self-entry when scanning `sellers` / `installmentsBySeller`.
    _LEROY_SELF_NAMES: frozenset[str] = frozenset({
        "leroymerlin", "leroy merlin", "leroy_merlin", "leroy", "1",
    })

    def _find_seller_in_hit(self, hit: dict, target_id: str) -> Optional[str]:
        """
        Looks for the seller name **inline** in the Algolia hit, without any
        network call.  Checks two VTEX-standard fields in priority order:

        1. ``sellers`` — list of dicts: [{sellerId, sellerName, ...}, ...]
           VTEX Algolia integrations always expose this when products have
           marketplace offers.  We first try to match by sellerId == target_id;
           if no ID match, we return the single non-Leroy entry (unambiguous).

        2. ``installmentsBySeller`` — dict keyed by sellerId, each value is a
           dict that may carry sellerName/storeName.

        Returns the clean seller name string, or None if not found.
        """
        leroy = self._LEROY_SELF_NAMES

        # --- 1. `sellers` array ---
        sellers_arr = hit.get("sellers")
        if isinstance(sellers_arr, list) and sellers_arr:
            non_leroy: list[str] = []
            for s in sellers_arr:
                if not isinstance(s, dict):
                    continue
                name = (
                    s.get("sellerName")
                    or s.get("seller_name")
                    or s.get("storeName")
                    or s.get("name")
                )
                if not name or not isinstance(name, str):
                    continue
                clean = name.strip()
                if clean.lower() in leroy:
                    continue
                sid = s.get("sellerId") or s.get("seller_id") or s.get("id")
                if sid and str(sid) == target_id:
                    return clean          # exact ID match — highest confidence
                non_leroy.append(clean)
            if len(non_leroy) == 1:
                return non_leroy[0]      # only one 3P seller — unambiguous

        # --- 2. `installmentsBySeller` dict ---
        ibs = hit.get("installmentsBySeller")
        if isinstance(ibs, dict):
            for seller_key, seller_data in ibs.items():
                if not isinstance(seller_data, dict):
                    continue
                name = seller_data.get("sellerName") or seller_data.get("storeName")
                if not name or not isinstance(name, str):
                    continue
                clean = name.strip()
                if clean.lower() in leroy:
                    continue
                if seller_key == target_id:
                    return clean

        return None

    def _classify_hit_seller(self, hit: dict) -> Dict[str, Any]:
        """
        Classifica o seller de um hit Algolia **sem tocar na rede**.

        Camadas (todas de custo zero):
          1. ``marketplaceSellers`` ausente/vazio → 1P (sortimento Leroy)
          2. Lista de dicts com nome inline
          3. Mapa estático → cache em disco → cache da execução
          4. Campos inline do hit (`sellers`, `installmentsBySeller`)
          5. Campos escalares (sellerName, merchant, …)

        Quando nada resolve, devolve ``seller=None`` e o ``seller_id`` fica
        pendente para a rodada de PDP em `_parse_algolia_hits`.

        Args:
            hit: hit bruto da API Algolia.

        Returns:
            Dict com ``seller`` (str|None), ``seller_id`` (str|None),
            ``qtd_sellers`` (int|None) e ``tipo_seller`` ("1P"|"3P").
        """
        self._seller_metrics["total_hits"] += 1

        if not hasattr(self, '_seller_field_logged'):
            self._seller_field_logged = True
            ms = hit.get("marketplaceSellers")
            logger.debug(
                f"[{self.platform_name}] marketplaceSellers "
                f"type={type(ms).__name__} "
                f"value={json.dumps(ms, ensure_ascii=False)[:300]}"
            )

        marketplace_sellers = hit.get("marketplaceSellers")

        # Absent or empty list → 1P product sold directly by Leroy Merlin
        if not marketplace_sellers:
            self._seller_metrics["marketplace_sellers_absent"] += 1
            self._seller_metrics["fallback_leroy_default"] += 1
            return {
                "seller": "Leroy Merlin",
                "seller_id": None,
                "qtd_sellers": 1,
                "tipo_seller": "1P",
            }

        # Nº de sellers de marketplace anunciados pelo próprio índice.
        qtd_sellers = (
            len(marketplace_sellers)
            if isinstance(marketplace_sellers, (list, dict))
            else None
        )

        if isinstance(marketplace_sellers, list) and marketplace_sellers:
            first = marketplace_sellers[0]

            # Case A: list of dicts carrying the name inline
            if isinstance(first, dict):
                self._seller_metrics["marketplace_sellers_list_dict"] += 1
                # O id do lojista é dado próprio, não um nome de exibição: sai
                # em `seller_id` mesmo quando também precisa servir de rótulo
                # por falta de `sellerName`. Antes ele era lido só como nome e
                # o `seller_id` voltava None — a oferta 3P perdia a identidade
                # de primeira mão e caía na derivação por URL.
                raw_sid = first.get("sellerId") or first.get("seller_id")
                sid = str(raw_sid).strip() or None if raw_sid is not None else None
                seller = (
                    first.get("sellerName")
                    or first.get("seller_name")
                    or raw_sid
                )
                if seller:
                    self._seller_metrics["resolved_via_inline_hit"] += 1
                    return {
                        "seller": str(seller).strip(),
                        "seller_id": sid,
                        "qtd_sellers": qtd_sellers,
                        "tipo_seller": "3P",
                    }
                # Dict sem campo utilizável. A presença de `marketplaceSellers`
                # já é evidência de oferta de marketplace, então marcar 1P aqui
                # inventaria vitória da Leroy — mantém 3P com sentinela.
                return {
                    "seller": None,
                    "seller_id": None,
                    "qtd_sellers": qtd_sellers,
                    "tipo_seller": "3P",
                }

            # Case B: list of MongoDB ObjectId strings
            if isinstance(first, str):
                self._seller_metrics["marketplace_sellers_list_str"] += 1

                # Layers 1-3: mapa estático / cache em disco / cache do run
                cached = self._lookup_seller_id(first)
                if cached:
                    return {
                        "seller": cached,
                        "seller_id": first,
                        "qtd_sellers": qtd_sellers,
                        "tipo_seller": self._tipo_for(cached),
                    }

                # Layer 4: inline `sellers` / `installmentsBySeller`
                inline = self._find_seller_in_hit(hit, first)
                if inline:
                    self._dynamic_seller_cache[first] = inline
                    self._seller_metrics["resolved_via_inline_hit"] += 1
                    logger.debug(
                        f"[{self.platform_name}] Seller resolvido inline: {first[:8]}… → {inline}"
                    )
                    return {
                        "seller": inline,
                        "seller_id": first,
                        "qtd_sellers": qtd_sellers,
                        "tipo_seller": "3P",
                    }

                # Layer 5: scalar name fields
                for field in self._SELLER_NAME_FIELDS:
                    val = hit.get(field)
                    if val and isinstance(val, str) and val.strip():
                        name = val.strip()
                        self._dynamic_seller_cache[first] = name
                        self._seller_metrics["resolved_via_scalar_fields"] += 1
                        return {
                            "seller": name,
                            "seller_id": first,
                            "qtd_sellers": qtd_sellers,
                            "tipo_seller": "3P",
                        }

                # Pendente — a rodada de PDP tenta resolver antes do fallback.
                return {
                    "seller": None,
                    "seller_id": first,
                    "qtd_sellers": qtd_sellers,
                    "tipo_seller": "3P",
                }

        # Case C: dict keyed by sellerId
        if isinstance(marketplace_sellers, dict) and marketplace_sellers:
            self._seller_metrics["marketplace_sellers_dict"] += 1
            first_key = next(iter(marketplace_sellers))
            entry = marketplace_sellers[first_key]
            if isinstance(entry, dict):
                seller = (
                    entry.get("sellerName")
                    or entry.get("seller_name")
                    or first_key
                )
                if seller:
                    self._seller_metrics["resolved_via_inline_hit"] += 1
                    return {
                        "seller": str(seller).strip(),
                        "seller_id": str(first_key),
                        "qtd_sellers": qtd_sellers,
                        "tipo_seller": "3P",
                    }

        # Formato inesperado de `marketplaceSellers` (string solta, dict com
        # entrada não-dict, shape novo do índice…). O campo estar preenchido já
        # indica oferta de marketplace: 3P com sentinela, nunca 1P forjado.
        return {
            "seller": None,
            "seller_id": None,
            "qtd_sellers": qtd_sellers,
            "tipo_seller": "3P",
        }

    @staticmethod
    def _pdp_url_rank(info: Dict[str, Any], hit: dict) -> int:
        """
        Quão bom um produto é para revelar o nome do seller no PDP.

        O PDP só mostra o vencedor da buy box, e a Leroy pode estar vendendo o
        mesmo produto sem aparecer em `marketplaceSellers`. Melhor candidato:
        o seller é o único do índice (2 pontos) e o código é de catálogo de
        marketplace — 10 dígitos começando por "1" (1 ponto). Em 29–30/09/2026
        nenhum dos 201 produtos vendidos só pela Leroy tinha código assim.
        """
        codigo_marketplace = LeroyMerlinScraper._codigo_marketplace(hit)
        return (2 if info.get("qtd_sellers") == 1 else 0) + int(codigo_marketplace)

    @staticmethod
    def _codigo_marketplace(hit: dict) -> bool:
        """Código de catálogo criado no marketplace (10 dígitos, começa por "1").

        Em 29–30/09/2026 nenhum dos 201 produtos vendidos só pela Leroy tinha
        código assim: nesses produtos a Leroy não vende.
        """
        pid = str(hit.get("objectID") or "")
        return len(pid) == 10 and pid.startswith("1")

    @staticmethod
    def _marketplace_ids(hit: dict) -> List[str]:
        """IDs de seller listados em `marketplaceSellers`, em qualquer formato."""
        ms = hit.get("marketplaceSellers")
        if isinstance(ms, dict):
            return [str(k) for k in ms]
        ids: List[str] = []
        for item in ms if isinstance(ms, list) else []:
            if isinstance(item, str):
                ids.append(item)
            elif isinstance(item, dict):
                sid = item.get("sellerId") or item.get("seller_id")
                if sid:
                    ids.append(str(sid))
        return ids

    def _known_name(self, seller_id: Optional[str]) -> Optional[str]:
        """Nome já conhecido do ID, sem rede e sem mexer nas métricas."""
        if not seller_id:
            return None
        return (
            LEROY_SELLER_ID_MAP.get(seller_id)
            or self._seller_cache.get(seller_id)
            or self._dynamic_seller_cache.get(seller_id)
        )

    @staticmethod
    def _mesmo_seller(a: Optional[str], b: Optional[str]) -> bool:
        """Compara nomes de seller pela chave canônica (caixa, acento, grafia)."""
        if not a or not b:
            return False
        return seller_key(normalize_seller_name(a) or a) == seller_key(
            normalize_seller_name(b) or b
        )

    # ------------------------------------------------------------------
    # Buy box por produto
    # ------------------------------------------------------------------

    def _precisa_buybox_pdp(self, hit: dict, info: Dict[str, Any]) -> bool:
        """
        Indica se o vencedor da buy box do produto só pode vir do PDP.

        Produto sem `marketplaceSellers` é 1P e não precisa. Produto de código de
        marketplace com um único seller listado também não: a Leroy não vende
        ali, então a buy box é necessariamente desse seller. O resto — catálogo
        da Leroy com 3P listado, ou 2+ sellers — é ambíguo.
        """
        if info.get("tipo_seller") != "3P":
            return False
        return not (info.get("qtd_sellers") == 1 and self._codigo_marketplace(hit))

    def _fetch_buybox_winner(self, url: str) -> Optional[str]:
        """
        Baixa o PDP e devolve o vencedor da buy box.

        Tenta ``requests`` e cai para o browser, que espera o rótulo hidratar.
        Se o caminho leve chega íntegro mas sem rótulo várias vezes seguidas
        (shell sem hidratação), ele é pulado no resto da execução — senão cada
        produto pagaria dois fetches.

        Args:
            url: URL absoluta do PDP.

        Returns:
            Nome do vencedor (``"Leroy Merlin"`` para a própria Leroy) ou None.
        """
        strategies = []
        if (
            self._pdp_requests_strikes < 3
            and self._buybox_requests_sem_rotulo < _BUYBOX_REQUESTS_SEM_ROTULO_MAX
        ):
            strategies.append(("requests", self._fetch_pdp_requests))
        strategies.append(("browser", self._fetch_pdp_browser))

        for caminho, fetch in strategies:
            html = fetch(url)
            if not html:
                continue
            vencedor = extract_buybox_winner(html)
            # O JSON-LD vem no SSR: até o shell sem rótulo do caminho leve traz
            # o preço. Leitura com o vencedor conhecido substitui a anterior.
            self._registrar_preco(url, html, vencedor)
            if vencedor:
                if caminho == "requests":
                    self._buybox_requests_sem_rotulo = 0
                return vencedor
            if caminho == "requests" and self._looks_like_pdp(html):
                self._buybox_requests_sem_rotulo += 1
                if self._buybox_requests_sem_rotulo == _BUYBOX_REQUESTS_SEM_ROTULO_MAX:
                    logger.info(
                        f"[{self.platform_name}] PDP via requests chega sem o "
                        "rótulo de vendedor — buy box segue só pelo browser."
                    )
        return None

    def _aplicar_vencedor(self, hit: dict, info: Dict[str, Any], vencedor: str) -> None:
        """
        Grava o vencedor da buy box lido no PDP na classificação do hit.

        - **Leroy:** a oferta 1P não está em `marketplaceSellers`; o produto vira
          1P, sem ``seller_id`` de marketplace, e a Leroy entra na contagem de
          sellers.
        - **3P com um único ID listado:** o vencedor É esse ID — e o nome, se
          ainda desconhecido, vai para o cache (resolução sem PDP extra).
        - **3P com 2+ IDs:** o ``seller_id`` só é mantido quando algum ID listado
          já é conhecido por esse nome; senão fica None, em vez de atribuir a
          oferta ao ID errado.
        """
        info["_buybox_pdp"] = True
        if is_leroy_self(vencedor):
            self._seller_metrics["buybox_leroy"] += 1
            qtd = info.get("qtd_sellers")
            info.update(
                seller=LEROY_CANONICAL,
                seller_id=None,
                tipo_seller="1P",
                qtd_sellers=qtd + 1 if isinstance(qtd, int) else None,
            )
            return

        self._seller_metrics["buybox_3p"] += 1
        ids = self._marketplace_ids(hit)
        sid = info.get("seller_id")
        if len(ids) == 1 and sid == ids[0]:
            if not self._known_name(sid):
                self._seller_cache.put(sid, vencedor)
                self._dynamic_seller_cache[sid] = vencedor
                self._seller_metrics["resolved_via_buybox_pdp"] += 1
                logger.info(
                    f"[{self.platform_name}] Seller resolvido pela buy box: "
                    f"{sid} → {vencedor}"
                )
            info.update(seller=vencedor, tipo_seller="3P")
            return

        dono = next(
            (i for i in ids if self._mesmo_seller(self._known_name(i), vencedor)),
            None,
        )
        info.update(seller=vencedor, seller_id=dono, tipo_seller="3P")

    def _resolve_buybox_por_produto(
        self,
        hits: List[Dict],
        seller_info: List[Dict[str, Any]],
    ) -> None:
        """
        Abre o PDP de cada produto ambíguo e grava o vencedor da buy box.

        Cache só por execução (URL repetida entre keywords custa um PDP). Sem
        leitura — bloqueio, orçamento esgotado ou passada abortada — o hit fica
        com a classificação do índice, como antes.

        Args:
            hits: hits da página, na ordem de ``seller_info``.
            seller_info: classificação de cada hit; alterada no lugar.
        """
        if not self._buybox_pdp_enabled:
            return

        for hit, info in zip(hits, seller_info):
            if not self._precisa_buybox_pdp(hit, info):
                continue
            url = self._extract_algolia_url(hit)
            if not url:
                continue

            if url in self._buybox_lidos:
                vencedor = self._buybox_lidos[url]
            elif self._buybox_abortado or self._buybox_budget <= 0:
                self._seller_metrics["buybox_sem_leitura"] += 1
                continue
            else:
                self._buybox_budget -= 1
                self._seller_metrics["buybox_pdp_abertos"] += 1
                vencedor = self._fetch_buybox_winner(url)
                self._buybox_lidos[url] = vencedor
                if vencedor:
                    self._buybox_falhas_seguidas = 0
                else:
                    self._buybox_falhas_seguidas += 1
                    if self._buybox_falhas_seguidas >= _BUYBOX_MAX_FALHAS_SEGUIDAS:
                        logger.error(
                            f"[{self.platform_name}] {self._buybox_falhas_seguidas} "
                            "PDPs seguidos sem o rótulo de vendedor — bloqueio ou "
                            "layout novo. Buy box por produto abortada neste run; "
                            "os itens restantes ficam com a classificação do índice."
                        )
                        self._buybox_abortado = True
                self._random_delay(min_s=_PDP_MIN_INTERVAL, max_s=_PDP_MAX_INTERVAL)

            if vencedor:
                self._aplicar_vencedor(hit, info, vencedor)
            else:
                self._seller_metrics["buybox_sem_leitura"] += 1

        self._seller_cache.save()

    # ------------------------------------------------------------------
    # Preço praticado (PDP)
    # ------------------------------------------------------------------

    def _registrar_preco(self, url: str, html: str, vencedor: Optional[str]) -> PdpPrice:
        """
        Lê o preço do PDP já baixado e guarda no cache da execução.

        Uma leitura conclusiva (preço ou indisponível) sempre substitui a
        anterior — a do browser, com o vencedor conhecido, vale mais que a do
        shell. Leitura inconclusiva só entra se nada foi lido ainda, para o
        PDP não ser reaberto só pelo preço.

        Args:
            url: URL do PDP (chave do cache da execução).
            html: HTML recebido.
            vencedor: vencedor da buy box lido no mesmo HTML, se houver.

        Returns:
            A leitura feita sobre este HTML.
        """
        if not self._preco_pdp_enabled:
            return extract_pdp_price("")
        leitura = extract_pdp_price(html, vencedor)
        anterior = self._precos_lidos.get(url)
        if leitura.lido or anterior is None:
            self._precos_lidos[url] = leitura
        return leitura

    def _fetch_preco(self, url: str, vencedor: Optional[str]) -> Optional[PdpPrice]:
        """
        Abre o PDP só pelo preço: ``requests`` primeiro, browser (sem esperar o
        rótulo do seller) se não chegou.

        Args:
            url: URL absoluta do PDP.
            vencedor: vencedor da buy box já conhecido (escolhe entre ofertas).

        Returns:
            A leitura, ou None quando nenhuma página chegou (bloqueio).
        """
        strategies = []
        if self._pdp_requests_strikes < 3:
            strategies.append(self._fetch_pdp_requests)
        strategies.append(self._fetch_pdp_browser_preco)

        leitura: Optional[PdpPrice] = None
        for fetch in strategies:
            html = fetch(url)
            if not html:
                continue
            leitura = self._registrar_preco(url, html, vencedor)
            if leitura.lido:
                return leitura
        return leitura

    def _resolve_precos_pdp(
        self,
        hits: List[Dict],
        seller_info: List[Dict[str, Any]],
    ) -> None:
        """
        Garante uma leitura de preço do PDP para cada produto da página.

        Os PDPs abertos pela buy box e pela resolução de nome já trouxeram o
        preço; aqui só entram os que nenhuma passada abriu. Cache por execução
        (URL repetida entre keywords custa um PDP). Orçamento esgotado ou
        passada abortada deixam o produto sem leitura — ver
        `_preco_do_registro`.

        Args:
            hits: hits da página, na ordem de ``seller_info``.
            seller_info: classificação de cada hit (vencedor já aplicado).
        """
        if not self._preco_pdp_enabled:
            return

        for hit, info in zip(hits, seller_info):
            url = self._extract_algolia_url(hit)
            # URL que a buy box já tentou neste run (mesmo sem chegar) não é
            # reaberta: um produto bloqueado não paga dois PDPs.
            if not url or url in self._precos_lidos or url in self._buybox_lidos:
                continue
            if self._preco_abortado or self._preco_budget <= 0:
                continue

            self._preco_budget -= 1
            self._seller_metrics["preco_pdp_abertos"] += 1
            # Só um vencedor CONHECIDO escolhe a oferta: com 2+ sellers listados,
            # `info["seller"]` é só o primeiro da lista, não quem ganhou.
            vencedor = self._buybox_lidos.get(url) or (
                info.get("seller") if info.get("qtd_sellers") == 1 else None
            )
            leitura = self._fetch_preco(url, vencedor)
            self._random_delay(min_s=_PDP_MIN_INTERVAL, max_s=_PDP_MAX_INTERVAL)

            # Ambíguo é página legível com JSON-LD — não é bloqueio nem layout
            # novo, então não conta para abortar a passada.
            if leitura is not None and (leitura.lido or leitura.camada == "ambiguo"):
                self._preco_falhas_seguidas = 0
                continue
            self._preco_falhas_seguidas += 1
            if self._preco_falhas_seguidas >= _PRECO_MAX_FALHAS_SEGUIDAS:
                motivo = (
                    "PDP chega sem preço no JSON-LD — layout novo?"
                    if leitura is not None
                    else "PDP não chega — bloqueio?"
                )
                logger.error(
                    f"[{self.platform_name}] {self._preco_falhas_seguidas} PDPs "
                    f"seguidos sem preço ({motivo}). Leitura de preço abortada "
                    "neste run; os itens restantes ficam SEM preço "
                    "(LEROY_PRECO_MEDIA_FALLBACK=1 grava a média do índice). "
                    "Diagnóstico: python scripts/leroy_seller_probe.py --preco <URL>"
                )
                self._preco_abortado = True

    def _preco_do_registro(self, hit: dict, url: Optional[str]) -> Optional[float]:
        """
        Preço que vai para a linha: o do PDP, nunca a média em silêncio.

        - PDP lido com preço → esse preço;
        - PDP diz indisponível → None (não compete no piso; a linha fica);
        - sem leitura → None, ou a média do índice com
          ``LEROY_PRECO_MEDIA_FALLBACK=1`` (contingência consciente);
        - leitura de PDP desligada (``LEROY_PRECO_PDP=0``) → média, o
          comportamento antigo.

        Args:
            hit: hit da Algolia.
            url: URL do PDP do hit.

        Returns:
            Preço em reais, ou None.
        """
        if not self._preco_pdp_enabled:
            return self._preco_media_indice(hit)

        leitura = self._precos_lidos.get(url or "")
        if leitura is not None and leitura.preco is not None:
            self._seller_metrics["preco_pdp_lido"] += 1
            if leitura.camada == "jsonld_menor":
                # Várias ofertas sem como casar com o vencedor: o preço é o
                # menor delas — visível na métrica, não escolhido em silêncio.
                self._seller_metrics["preco_pdp_menor_oferta"] += 1
            return leitura.preco
        if leitura is not None and leitura.disponivel is False:
            self._seller_metrics["preco_pdp_indisponivel"] += 1
            return None

        self._seller_metrics["preco_sem_leitura"] += 1
        if _PRECO_MEDIA_FALLBACK:
            self._seller_metrics["preco_media_fallback"] += 1
            return self._preco_media_indice(hit)
        return None

    @staticmethod
    def _preco_media_indice(hit: dict) -> Optional[float]:
        """
        Preço do índice Algolia — ``averagePromotionalPrice`` é uma MÉDIA.

        Só é usado com a leitura de PDP desligada ou como contingência
        explícita; ver o bloco "Preço lido no PDP" no topo do módulo.
        """
        price_val = (
            hit.get("averagePromotionalPrice")
            or hit.get("medianPromotionalPrice")
            or hit.get("price")
            or hit.get("preco")
            or hit.get("sellingPrice")
            or hit.get("bestPrice")
            or (hit.get("priceRange") or {}).get("sellingPrice", {}).get("lowPrice")
            or (hit.get("priceRange") or {}).get("minPrice")
        )
        if isinstance(price_val, dict):
            price_val = price_val.get("value") or price_val.get("amount")
        try:
            return float(str(price_val).replace(",", ".")) if price_val else None
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _tipo_for(seller: str) -> str:
        """1P quando o seller resolvido é a própria Leroy, 3P caso contrário."""
        return "1P" if is_leroy_self(seller) else "3P"

    def _resolve_pending_sellers(
        self,
        pending: Dict[str, str],
    ) -> Dict[str, str]:
        """
        Resolve, via PDP, os seller IDs que sobraram das camadas de cache.

        Roda **uma vez por página**, sobre IDs *únicos* — é isso que torna a
        estratégia viável: 24 hits podem virar 1-3 PDPs, e cada ID resolvido
        nunca mais é buscado (cache em disco).

        Args:
            pending: mapa ``seller_id → URL de um PDP representativo``.

        Returns:
            Mapa ``seller_id → nome`` apenas dos que foram resolvidos.
        """
        if not pending or not _PDP_RESOLVE_ENABLED:
            return {}

        resolved: Dict[str, str] = {}
        for seller_id, product_url in pending.items():
            # Orçamento estourado: nada mais será buscado nesta execução, então
            # não há motivo para continuar iterando.
            if self._pdp_budget <= 0:
                break

            attempts_before = self._seller_metrics["pdp_fetch_attempts"]
            name = self._resolve_via_pdp(seller_id, product_url)
            if name:
                resolved[seller_id] = name

            # Só espaça quando houve requisição de verdade. IDs em quarentena
            # voltam sem tocar a rede — dormir aí seria tempo morto acumulado
            # a cada página das 40 keywords do run.
            if self._seller_metrics["pdp_fetch_attempts"] > attempts_before:
                # Ritmo importa: em produção 7 PDPs em ~4s levaram a bloqueio
                # (resposta de 3 KB), e a mesma URL respondeu 339 KB quando
                # requisitada sozinha. Espaçar é o que mantém o acesso.
                self._random_delay(min_s=_PDP_MIN_INTERVAL, max_s=_PDP_MAX_INTERVAL)

        # Salva também quando nada resolveu: a quarentena dos IDs que falharam
        # é o que evita repetir os mesmos PDPs mortos na próxima coleta.
        self._seller_cache.save()
        return resolved

    def _parse_algolia_hits(
        self,
        hits: List[Dict],
        keyword: str,
        keyword_category_map: dict,
        page_offset: int,
    ) -> List[Dict[str, Any]]:
        # Congela a lista de hits antes de qualquer navegação. No caminho de XHR
        # o caller passa `self._captured_products`, que o listener de `response`
        # continua alimentando: se a passada de PDP navegar o browser, os XHRs
        # do PDP (Algolia de produtos relacionados) entrariam nesta mesma lista
        # depois de `seller_info` estar montado — desalinhando os índices e
        # misturando produtos do PDP no resultado da busca.
        hits = list(hits)

        # --- Passada 1: classifica sellers pelo índice (custo zero) ---
        seller_info: List[Dict[str, Any]] = [
            self._classify_hit_seller(hit) for hit in hits
        ]

        # --- Passada 2: vencedor da buy box por produto (PDP) ---
        # Vem antes da resolução de nome: cada vencedor 3P de um produto com
        # um único ID listado já ensina o nome desse ID, sem PDP extra.
        self._resolve_buybox_por_produto(hits, seller_info)

        # IDs ainda sem nome, agrupados por ID único: é o que torna a resolução
        # de nome barata — dezenas de hits colapsam em poucos IDs novos.
        pending: Dict[str, str] = {}
        rank: Dict[str, int] = {}
        for hit, info in zip(hits, seller_info):
            sid = info.get("seller_id")
            if info.get("seller") is None and sid:
                aprendido = self._known_name(sid)
                if aprendido:
                    info["seller"] = aprendido
                    info["tipo_seller"] = self._tipo_for(aprendido)
                    continue
                url = self._extract_algolia_url(hit)
                if (
                    not url
                    or url in self._pdp_urls_leroy_buybox
                    # A passada de buy box já baixou este PDP no run: ou mostrou
                    # a Leroy (não diz o nome do 3P), ou falhou — reabrir só
                    # dobraria o custo e as falhas contadas num trecho bloqueado.
                    or url in self._buybox_lidos
                ):
                    continue
                r = self._pdp_url_rank(info, hit)
                if sid not in pending or r > rank[sid]:
                    pending[sid] = url
                    rank[sid] = r

        # --- Passada 3: resolve os pendentes abrindo 1 PDP por seller novo ---
        if pending:
            logger.debug(
                f"[{self.platform_name}] {len(pending)} seller(s) pendente(s) "
                f"para resolução via PDP"
            )
            resolved = self._resolve_pending_sellers(pending)
            for info in seller_info:
                sid = info.get("seller_id")
                if info.get("seller") is None and sid in resolved:
                    info["seller"] = resolved[sid]
                    info["tipo_seller"] = self._tipo_for(resolved[sid])

            # O PDP aberto para descobrir um nome também mostrou o vencedor
            # daquele produto: vale para o hit, mesmo que a passada de buy box
            # não o tenha lido (orçamento, abort).
            if self._buybox_pdp_enabled:
                for hit, info in zip(hits, seller_info):
                    if info.get("_buybox_pdp") or not self._precisa_buybox_pdp(hit, info):
                        continue
                    vencedor = self._buybox_lidos.get(self._extract_algolia_url(hit) or "")
                    if vencedor:
                        self._aplicar_vencedor(hit, info, vencedor)

        # --- Passada 4: preço praticado (PDP) dos produtos que nenhuma passada abriu ---
        self._resolve_precos_pdp(hits, seller_info)

        records = []

        for idx, hit in enumerate(hits):
            info = seller_info[idx]
            # Título: prioridade para nome curto (name/shortName/title).
            # "description" em Leroy tende a conter texto de bullet points.
            title = (
                hit.get("name")
                or hit.get("shortName")
                or hit.get("title")
                or hit.get("productName")
                or hit.get("description")
            )
            
            # NOVO 08/mai/2026: Validar título antes de continuar
            if not title:
                logger.warning(
                    f"[{self.platform_name}] Hit sem título detectado: "
                    f"objectID={hit.get('objectID', 'N/A')}, pula registro"
                )
                continue  # ← PULA registros sem título

            # Preço: o do PDP (JSON-LD), nunca a média do índice em silêncio.
            price_float = self._preco_do_registro(hit, self._extract_algolia_url(hit))

            # Log único das chaves do hit para diagnóstico de campo seller.
            if not hasattr(self, '_algolia_keys_logged'):
                self._algolia_keys_logged = True
                logger.debug(
                    f"[{self.platform_name}] Algolia hit keys disponíveis: {list(hit.keys())}"
                )
                logger.debug(
                    f"[{self.platform_name}] Algolia hit sample: "
                    f"{json.dumps(hit, ensure_ascii=False)[:800]}"
                )

            seller = info.get("seller")
            if seller is None:
                # Nem cache nem PDP identificaram o lojista — WARNING uma vez
                # por ID único, para o log continuar legível.
                sid = info.get("seller_id")
                if sid and sid not in self._seller_warned:
                    self._seller_warned.add(sid)
                    logger.warning(
                        f"[{self.platform_name}] Seller ID não resolvido: {sid} "
                        f"(produto: {str(hit.get('name', '?'))[:60]})"
                    )
                self._seller_metrics["fallback_3p_unidentified"] += 1
                seller = UNRESOLVED_SELLER
            tipo_seller = info.get("tipo_seller") or (
                "1P" if seller.strip() == "Leroy Merlin" else "3P"
            )

            rating = (
                hit.get("rating")
                or hit.get("ratingAverage")
                or hit.get("averageRating")
                or (hit.get("ratings") or {}).get("average")
                or (hit.get("reviews") or {}).get("average")
            )
            review_count = (
                hit.get("reviewCount")
                or hit.get("totalReviews")
                or hit.get("numberOfRatings")
                or hit.get("numberOfReviews")
                or hit.get("reviewsCount")
                or (hit.get("ratings") or {}).get("total")
                or (hit.get("reviews") or {}).get("total")
            )
            pos = page_offset + idx + 1

            records.append(self._build_record(
                keyword=keyword,
                keyword_category_map=keyword_category_map,
                title=title,
                position_general=pos,
                position_organic=pos,
                position_sponsored=None,
                price_float=price_float,
                seller=seller,
                buy_box_seller=seller,
                qtd_sellers=info.get("qtd_sellers"),
                tipo_seller=tipo_seller,
                is_fulfillment=False,
                rating=float(rating) if rating else None,
                review_count=int(review_count) if review_count else None,
                tag_destaque=None,
                url_produto=self._extract_algolia_url(hit),
                # A Algolia expõe o id do produto e o do lojista direto no hit
                # — dado de primeira mão, melhor que reconstruir da URL.
                marketplace_product_id=(
                    hit.get("objectID") or hit.get("id") or hit.get("sku") or None
                ),
                seller_id=info.get("seller_id"),
            ))

        if hits:
            n_1p = sum(1 for r in records if r.get("Seller / Vendedor") == "Leroy Merlin")
            n_unresolved = sum(
                1 for r in records
                if r.get("Seller / Vendedor") == UNRESOLVED_SELLER
            )
            n_3p_resolved = len(records) - n_1p - n_unresolved
            logger.info(
                f"[{self.platform_name}] Sellers: {n_1p} 1P (Leroy Merlin) | "
                f"{n_3p_resolved} 3P resolvidos | {n_unresolved} 3P não resolvidos"
            )

        return records

    # ------------------------------------------------------------------
    # Produtos patrocinados (busca + PDP) — Nov/2026
    # ------------------------------------------------------------------

    @staticmethod
    def _rolar(page: Any, passos: int = 6, px: int = 900) -> None:
        """Rola a aba em passos curtos: as prateleiras carregam sob demanda
        (intersection observer), e um ``scrollTo`` direto ao fim pula o gatilho."""
        for _ in range(passos):
            try:
                page.mouse.wheel(0, px)
                page.wait_for_timeout(200)
            except Exception:
                return

    def _html_da_aba(self, page: Any) -> Optional[str]:
        try:
            return page.content()
        except Exception as exc:
            logger.debug(f"[{self.platform_name}] Patrocinados: content() falhou ({exc})")
            return None

    def _buscar_pelo_campo(self, page: Any, keyword: str) -> bool:
        """Busca digitando no campo do site e aprende a URL que ele gerar.

        Caminho de recuperação quando a URL montada cai na página de erro
        (10/11/2026: ``/busca?term=`` virou "não localizamos a página").

        Returns:
            True quando chegou numa página de resultados (não a de erro).
        """
        seletor = 'form[role="search"] input[type="search"], input[type="search"]'
        try:
            campo = page.locator(seletor).first
            if not campo.count():
                page.goto(_HOME_URL, wait_until="domcontentloaded", timeout=40_000)
                campo = page.locator(seletor).first
            antes = page.url
            campo.click(timeout=10_000)
            campo.fill(keyword, timeout=10_000)
            campo.press("Enter")
            try:
                page.wait_for_url(lambda u: u != antes, timeout=20_000)
            except Exception:
                pass
            page.wait_for_load_state("domcontentloaded", timeout=20_000)
            page.wait_for_timeout(1_500)
        except Exception as exc:
            logger.warning(f"[{self.platform_name}] Busca pelo campo do site falhou: {exc}")
            return False
        if is_not_found_page(self._html_da_aba(page)) or not is_search_results_url(page.url):
            # Inclui a HOME (dump de 10/11/2026): a prateleira de patrocinados
            # dela seria gravada como anúncio da keyword.
            logger.error(
                f"[{self.platform_name}] Busca pelo campo do site não chegou aos "
                f"resultados (foi parar em {page.url}) — patrocinados da busca "
                f"desligados no run"
            )
            self._serp_busca_quebrada = True
            return False
        molde = serp_url_template(page.url, keyword)
        if molde:
            self._serp_template = molde
            logger.warning(
                f"[{self.platform_name}] URL de busca mudou: o site usa {molde} "
                f"(a montada por _build_url dá página de erro) — atualize _build_url"
            )
        else:
            logger.warning(
                f"[{self.platform_name}] Busca pelo campo funcionou, mas o termo não "
                f"aparece na URL ({page.url}) — cada keyword vai pelo campo"
            )
        return True

    def _abrir_busca(self, page: Any, keyword: str) -> bool:
        """Abre a 1ª página de resultados da keyword, venha a URL de onde vier.

        Ordem: molde aprendido no run → URL montada (`_build_url`) → campo de
        busca do site. Página de erro nunca passa por resultado vazio.
        """
        if self._serp_busca_quebrada:
            return False
        url = (
            fill_serp_template(self._serp_template, keyword)
            if self._serp_template else self._build_url(keyword, 1)
        )
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=40_000)
        except Exception as exc:
            if page is self._pdp_local_page and is_target_closed(exc):
                self._pdp_local_page = None
            logger.debug(f"[{self.platform_name}] Patrocinados: navegação falhou ({exc})")
            return False
        if is_search_results_url(page.url) and not is_not_found_page(self._html_da_aba(page)):
            return True
        logger.info(
            f"[{self.platform_name}] {url} não abriu os resultados (está em "
            f"{page.url}) — buscando pelo campo do site"
        )
        self._serp_template = None
        return self._buscar_pelo_campo(page, keyword)

    def _ler_patrocinados(
        self, page: Any, url: Optional[str], timeout_ms: float, keyword: Optional[str] = None,
    ) -> Optional[str]:
        """Navega, rola e espera o rótulo de patrocinado; devolve o HTML.

        Args:
            page: aba do browser.
            url: PDP a abrir (ignorado quando ``keyword`` é passado).
            timeout_ms: teto de espera pelo rótulo.
            keyword: abre a página de BUSCA desta keyword (`_abrir_busca`).

        Página sem anúncio não é erro: devolve o HTML do mesmo jeito depois do
        teto de espera, e o parser responde lista vazia. Busca que não chegou
        aos resultados devolve None.
        """
        if keyword is not None:
            if not self._abrir_busca(page, keyword):
                return None
        else:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=40_000)
            except Exception as exc:
                if page is self._pdp_local_page and is_target_closed(exc):
                    self._pdp_local_page = None
                logger.debug(f"[{self.platform_name}] Patrocinados: navegação falhou ({exc})")
                return None
        self._rolar(page)
        try:
            page.wait_for_function(
                f"() => /{SPONSORED_LABEL_PATTERN}/i.test(document.body.innerText)",
                timeout=timeout_ms,
            )
        except Exception:
            return self._html_da_aba(page)
        self._esperar_cards_patrocinados(page)
        return self._html_da_aba(page)

    def _esperar_cards_patrocinados(self, page: Any) -> None:
        """Leva a prateleira à tela e espera a contagem de cards parar de mudar.

        O título "Produtos Patrocinados" aparece antes dos cards: no turno de
        10/11/2026 várias buscas gravaram só 1–2 anúncios, contra 10 da
        prateleira cheia no probe. Esperar o título + 500 ms lia a prateleira
        no meio da hidratação. Teto: ``_ADS_CARDS_TIMEOUT`` ms.
        """
        try:
            page.evaluate(
                """(padrao) => {
                    const re = new RegExp(padrao, "i");
                    const h = [...document.querySelectorAll("h1,h2,h3,h4")]
                        .find(e => re.test(e.innerText || ""));
                    if (h) h.scrollIntoView({block: "center"});
                }""",
                SPONSORED_LABEL_PATTERN,
            )
        except Exception:
            pass
        try:
            # Estável = mesma contagem por 800 ms (cada card tem 2 links).
            page.wait_for_function(
                """() => {
                    const n = document.querySelectorAll(
                        'a[data-gtm-partner-name="retail media"]').length;
                    const w = window.__racAdsCards || {n: -1, t: 0};
                    const agora = Date.now();
                    if (n !== w.n) { window.__racAdsCards = {n: n, t: agora}; return false; }
                    return n > 0 && agora - w.t > 800;
                }""",
                timeout=_ADS_CARDS_TIMEOUT,
                polling=200,
            )
        except Exception:
            try:
                page.wait_for_timeout(500)
            except Exception:
                pass  # aba fechada: quem lê o HTML trata a falha

    def _patrocinados_serp(self, keyword: str, html: Optional[str] = None) -> List[SponsoredItem]:
        """Prateleira "Produtos patrocinados" da 1ª página de busca.

        Args:
            keyword: termo buscado.
            html: HTML da busca já renderizado pelo fallback de browser, quando
                houver — evita navegar de novo.

        Returns:
            Anúncios na ordem da prateleira (vazio se não houver, ou sem browser).
        """
        self._ads_serp_offset = 0
        if not _ADS_SERP_ENABLED:
            return []
        itens = extract_sponsored(html) if html else []
        if itens:
            self._ads_serp_offset = organic_before_shelf(html)
            return itens
        page = self._pagina_pdp()
        if page is None:
            return []
        html = self._ler_patrocinados(page, None, _ADS_SERP_TIMEOUT, keyword=keyword)
        if html is None:
            return []
        itens = extract_sponsored(html)
        if itens:
            self._ads_serp_offset = organic_before_shelf(html)
        if not itens:
            logger.info(f"[{self.platform_name}] Busca '{keyword}': nenhum patrocinado na página")
        return itens

    def _registrar_ads_pdp(self, url: str, html: Optional[str], rolado: bool = False) -> None:
        """Anota os patrocinados de um PDP lido no turno (busca em curso).

        Chamado por TODO PDP que a coleta abre (buy box, preço, nome de seller e
        a amostra dedicada). Um PDP conta uma vez. A leitura rápida (sem
        rolagem) não sobrescreve uma anterior com anúncio; a leitura com
        rolagem (``rolado=True``) sempre substitui, porque é a completa.
        """
        if not (_ADS_PDP_ENABLED and self._ads_kw and html):
            return
        if not rolado and self._ads_pdp_lidos.get(url):
            return
        proprio = leroy_product_id(url)
        itens = [i for i in extract_sponsored(html) if i.product_id != proprio]
        if url not in self._ads_pdp_lidos:
            self._seller_metrics["ads_pdp_paginas"] += 1
        self._ads_pdp_lidos[url] = itens

    def _ads_pdp_agregados(self) -> Dict[str, Dict[str, Any]]:
        """{id anunciado: {item, slot (melhor), vezes (nº de PDPs)}} da keyword."""
        agg: Dict[str, Dict[str, Any]] = {}
        for itens in self._ads_pdp_lidos.values():
            for item in itens:
                reg = agg.get(item.product_id)
                if reg is None:
                    agg[item.product_id] = {"item": item, "slot": item.slot, "vezes": 1}
                    continue
                reg["vezes"] += 1
                reg["slot"] = min(reg["slot"], item.slot)
                if not reg["item"].title and item.title:
                    reg["item"] = item
        return agg

    def _amostrar_ads_pdp(self, records: List[Dict[str, Any]]) -> None:
        """Abre (com rolagem) os PDPs do topo orgânico até a amostra da keyword.

        A prateleira do PDP carrega sob demanda: os PDPs que buy box e preço
        abrem não rolam a página, então podem não mostrá-la. A amostra garante
        uma leitura de verdade por keyword, a custo fixo e baixo.
        """
        if not (_ADS_PDP_ENABLED and _ADS_PDP_AMOSTRA > 0):
            return
        urls = [
            r.get("URL Produto") for r in records
            if r.get("URL Produto") and r.get("Posição Orgânica")
        ]
        for url in dict.fromkeys(urls):
            if len(self._ads_pdp_rolados) >= _ADS_PDP_AMOSTRA:
                return
            if url in self._ads_pdp_rolados:
                continue
            page = self._pagina_pdp()
            if page is None:
                return
            self._ads_pdp_rolados.add(url)
            html = self._ler_patrocinados(page, url, _ADS_PDP_TIMEOUT)
            self._registrar_ads_pdp(url, html, rolado=True)
            self._random_delay(min_s=_PDP_MIN_INTERVAL, max_s=_PDP_MAX_INTERVAL)

    def _aplicar_patrocinados_serp(
        self,
        itens: List[SponsoredItem],
        records: List[Dict[str, Any]],
        keyword: str,
        keyword_category_map: dict,
    ) -> List[Dict[str, Any]]:
        """Funde os anúncios da busca nos registros da keyword.

        Anúncio de produto que também está no orgânico vira MARCA na linha
        orgânica (``Posição Patrocinada`` + ``Patrocinado? = Sim``): a chave
        única de `coletas` é (keyword, produto), e uma segunda linha do mesmo
        produto seria descartada no banco — o anúncio sumiria. O resto vira
        linha própria, com ``Posição Patrocinada = slot`` e ``Posição Geral =
        slot + orgânicos exibidos antes da prateleira`` (`_ads_serp_offset`):
        na busca real a prateleira vem DEPOIS dos 36 produtos, e o anúncio não
        pode disputar o top-10 como se estivesse no topo.

        Returns:
            Registros novos (só os anúncios que não estavam no orgânico).
        """
        por_id: Dict[str, Dict[str, Any]] = {}
        for rec in records:
            pid = str(rec.get("ID Produto Marketplace") or "") or leroy_product_id(rec.get("URL Produto"))
            if pid:
                por_id.setdefault(pid, rec)

        novos: List[Dict[str, Any]] = []
        for item in itens:
            self._seller_metrics["ads_serp"] += 1
            rec = por_id.get(item.product_id)
            if rec is not None:
                self._seller_metrics["ads_serp_tambem_organico"] += 1
                rec["Posição Patrocinada"] = item.slot
                rec["Patrocinado?"] = "Sim"
                rec["Tag Destaque"] = rec.get("Tag Destaque") or _TAG_ADS_SERP
                continue
            if not item.title:
                continue
            novos.append(self._build_record(
                keyword=keyword,
                keyword_category_map=keyword_category_map,
                title=item.title,
                position_general=self._ads_serp_offset + item.slot,
                position_organic=None,
                position_sponsored=item.slot,
                price_float=item.price,
                tag_destaque=_TAG_ADS_SERP,
                url_produto=item.url,
                marketplace_product_id=item.product_id,
            ))
        if itens:
            logger.info(
                f"[{self.platform_name}] Busca '{keyword}': {len(itens)} patrocinado(s) "
                f"({len(itens) - len(novos)} também no orgânico)"
            )
        return novos

    def _registros_ads_pdp(self, keyword: str) -> List[Dict[str, Any]]:
        """Uma linha por produto anunciado nos PDPs desta keyword.

        Gravado sob ``keyword = "PDP · <busca>"`` / ``categoria = "Patrocinado
        PDP"`` (``utils.keyword_taxonomy.TIPO_ANUNCIO_PDP``): na keyword da
        própria busca colidiria com a linha orgânica do mesmo produto. A
        frequência (em quantos PDPs lidos o anúncio apareceu) vai na tag.
        """
        lidos = len(self._ads_pdp_lidos)
        agregados = self._ads_pdp_agregados()
        self._seller_metrics["ads_pdp"] += sum(r["vezes"] for r in agregados.values())
        if not agregados:
            return []
        kw = pdp_keyword(keyword)
        mapa = {CATEGORIA_PDP: [kw]}
        ordenados = sorted(
            agregados.values(), key=lambda r: (-r["vezes"], r["slot"])
        )
        out: List[Dict[str, Any]] = []
        for reg in ordenados:
            item: SponsoredItem = reg["item"]
            if not item.title:
                continue
            out.append(self._build_record(
                keyword=kw,
                keyword_category_map=mapa,
                title=item.title,
                position_general=reg["slot"],
                position_organic=None,
                position_sponsored=reg["slot"],
                price_float=item.price,
                tag_destaque=f"Patrocinado (PDP) · em {reg['vezes']} de {lidos} PDPs",
                url_produto=item.url,
                marketplace_product_id=item.product_id,
            ))
        logger.info(
            f"[{self.platform_name}] PDPs de '{keyword}': {len(out)} produto(s) "
            f"patrocinado(s) em {lidos} PDP(s) lido(s)"
        )
        return out

    # ------------------------------------------------------------------
    # Estratégia 2: XHR interception (Algolia + APIs internas)
    # ------------------------------------------------------------------

    def _setup_xhr_intercept(self) -> None:
        self._captured_products = []

        def handle_response(response):
            try:
                url = response.url
                if not any(pat in url for pat in _API_URL_PATTERNS):
                    return
                if response.status != 200:
                    return
                if "json" not in response.headers.get("content-type", ""):
                    return
                data = response.json()
                # Algolia response format
                products = (
                    data.get("hits")
                    or data.get("products")
                    or data.get("items")
                    or data.get("data", {}).get("products")
                    or self._deep_find_products(data)
                    or []
                )
                if products:
                    self._captured_products.extend(products)
                    logger.debug(
                        f"[{self.platform_name}] XHR capturado: "
                        f"{len(products)} produtos em {url[:70]}"
                    )
            except Exception:
                pass

        self._page.on("response", handle_response)

    @staticmethod
    def _deep_find_products(obj, depth: int = 0) -> List[Dict]:
        """
        Busca recursiva por array de produtos em objetos JSON aninhados.
        Considera array de produto quando tem ≥3 itens com chave 'id' ou 'sku'.
        """
        if depth > 6:
            return []
        if isinstance(obj, list) and len(obj) >= 3:
            if any(isinstance(i, dict) and ("id" in i or "sku" in i or "name" in i or "objectID" in i) for i in obj):
                return obj
        if isinstance(obj, dict):
            for v in obj.values():
                result = LeroyMerlinScraper._deep_find_products(v, depth + 1)
                if result:
                    return result
        return []

    def _parse_captured_products(
        self,
        keyword: str,
        keyword_category_map: dict,
        page_offset: int,
    ) -> List[Dict[str, Any]]:
        """Converte produtos capturados via XHR (Algolia hits ou formato genérico)."""
        return self._parse_algolia_hits(
            self._captured_products, keyword, keyword_category_map, page_offset
        )

    # ------------------------------------------------------------------
    # Estratégia 3: DOM parse
    # ------------------------------------------------------------------

    @staticmethod
    def _first_match(tag: Tag, candidates: List[str]) -> Optional[Tag]:
        for sel in candidates:
            el = tag.select_one(sel)
            if el:
                return el
        return None

    @staticmethod
    def _extract_algolia_url(hit: dict) -> Optional[str]:
        """Extrai/constrói a URL do PDP a partir de um hit Algolia (padrão VTEX)."""
        url = (
            hit.get("url")
            or hit.get("productUrl")
            or hit.get("link")
            or hit.get("permalink")
        )
        if url and isinstance(url, str):
            url = url.strip()
            if url.startswith("/"):
                url = f"https://www.leroymerlin.com.br{url}"
            return url
        # VTEX: linkText → https://www.leroymerlin.com.br/{linkText}/p
        link_text = hit.get("linkText") or hit.get("slug")
        if link_text and isinstance(link_text, str):
            return f"https://www.leroymerlin.com.br/{link_text.strip('/')}/p"
        return None

    @staticmethod
    def _detect_items(soup: BeautifulSoup) -> tuple[List[Tag], str]:
        for sel in _SELECTORS["item_candidates"]:
            items = soup.select(sel)
            if len(items) >= 2:
                return items, sel
        return [], "nenhum"

    def _parse_dom(
        self,
        html: str,
        keyword: str,
        keyword_category_map: dict,
        page: int,
        page_offset: int,
    ) -> List[Dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")

        if soup.select_one(_SELECTORS["bot_check"]):
            logger.warning(f"[{self.platform_name}] Bot-check detectado (página {page}).")
            return []

        items, sel_used = self._detect_items(soup)
        logger.info(
            f"[{self.platform_name}] {len(items)} itens encontrados na página "
            f"(seletor: {sel_used})"
        )

        if not items:
            self._dump_debug(html, page, keyword)
            return []

        records = []
        for idx, item in enumerate(items):
            title_el  = self._first_match(item, _SELECTORS["title_candidates"])
            price_el  = self._first_match(item, _SELECTORS["price_candidates"])
            rating_el = self._first_match(item, _SELECTORS["rating_candidates"])
            review_el = self._first_match(item, _SELECTORS["review_count_candidates"])
            tag_el    = self._first_match(item, _SELECTORS["tag_candidates"])
            pos = page_offset + idx + 1

            # URL do produto — âncora para /p/ ou /produto/
            url_produto = None
            link_el = (
                item.select_one('a[href*="/p/"]')
                or item.select_one('a[href*="/produto/"]')
                or item.select_one("a[href]")
            )
            if link_el and link_el.get("href"):
                href = link_el.get("href").strip()
                if href.startswith("/"):
                    href = f"https://www.leroymerlin.com.br{href}"
                url_produto = href

            records.append(self._build_record(
                keyword=keyword,
                keyword_category_map=keyword_category_map,
                title=title_el.get_text(strip=True) if title_el else None,
                position_general=pos,
                position_organic=pos,
                position_sponsored=None,
                price_raw=price_el.get_text(strip=True) if price_el else None,
                seller="Leroy Merlin",
                # No fallback DOM não há array de sellers da Algolia — o grid
                # renderizado é sempre sortimento próprio Leroy (1P).
                buy_box_seller="Leroy Merlin",
                tipo_seller="1P",
                is_fulfillment=False,
                rating=parse_rating(rating_el.get_text() if rating_el else None),
                review_count=parse_review_count(review_el.get_text() if review_el else None),
                tag_destaque=tag_el.get_text(strip=True) if tag_el else None,
                url_produto=url_produto,
            ))

        return records

    # ------------------------------------------------------------------
    # Debug dump
    # ------------------------------------------------------------------

    def _dump_debug(self, html: str, page: int, keyword: str) -> None:
        try:
            log_dir = Path(LOGS_DIR)
            log_dir.mkdir(parents=True, exist_ok=True)
            safe_kw = keyword[:30].replace(" ", "_").replace("/", "-")
            path = log_dir / f"leroy_debug_p{page}_{safe_kw}.html"
            path.write_text(html, encoding="utf-8")
            logger.warning(
                f"[{self.platform_name}] 0 itens — HTML salvo: {path}\n"
                "  → Nota: Leroy usa Algolia. Verifique logs de XHR acima."
            )
        except Exception as e:
            logger.debug(f"[{self.platform_name}] Erro ao salvar debug: {e}")

    # ------------------------------------------------------------------
    # Espera
    # ------------------------------------------------------------------

    def _wait_for_products(self, timeout_ms: int = 15_000) -> bool:
        for sel in _SELECTORS["item_candidates"][:6]:
            try:
                self._page.wait_for_selector(sel, timeout=timeout_ms)
                return True
            except Exception:
                continue
        return False

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    @retry(
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=6, max=18),
        reraise=False,
    )
    def search(
        self,
        keyword: str,
        keyword_category_map: dict,
        page_limit: int = MAX_PAGES,
    ) -> List[Dict[str, Any]]:
        """Busca um termo no Leroy Merlin via API Algolia.

        Intercepta o XHR do Algolia e classifica cada hit como 1P (sortimento
        próprio Leroy) ou 3P (marketplace), preenchendo ``buy_box_seller`` e
        ``tipo_seller``.

        Args:
            keyword: termo de busca.
            keyword_category_map: mapa keyword → categoria (para o registro).
            page_limit: nº máximo de páginas a coletar.

        Returns:
            Lista de registros normalizados (um por hit do Algolia).
        """
        all_records: List[Dict[str, Any]] = []
        self._setup_xhr_intercept()
        # Patrocinados: estado da keyword (os PDPs abertos durante o parse
        # anotam a prateleira de anúncio deles enquanto `_ads_kw` está setado).
        self._ads_kw = keyword
        self._ads_pdp_lidos = {}
        self._ads_pdp_rolados = set()
        html_busca_p1: Optional[str] = None

        for page in range(1, page_limit + 1):
            url = self._build_url(keyword, page)
            logger.info(f"[{self.platform_name}] Página {page}/{page_limit} → {url}")
            self._captured_products = []
            offset = (page - 1) * _ITEMS_PER_PAGE
            records: List[Dict[str, Any]] = []
            self._last_screenshot_busca = None  # reset antes de nova página

            # --- Estratégia 1: Algolia API direta (primário — mais rápido) ---
            # Prova-se mais confiável quando o DNS resolve (maioria dos casos).
            records = self._algolia_search(keyword, keyword_category_map, page, offset)
            veio_da_api = bool(records)
            if records:
                logger.info(f"[{self.platform_name}] {len(records)} itens via Algolia API")
                # A API Algolia não renderiza página — navega o browser apenas
                # para capturar o screenshot de evidência quando habilitado.
                if self.screenshot_manager is not None:
                    try:
                        self._page.goto(url, wait_until="domcontentloaded", timeout=40_000)
                        self._wait_for_products(timeout_ms=4_000)
                        self._human_scroll(steps=6, step_px=350)
                        shot = self.capture_screenshot(
                            identifier=f"{keyword}_p{page}", tipo="busca"
                        )
                        for rec in records:
                            rec["Screenshot Busca"] = shot
                    except Exception as exc:
                        logger.debug(
                            f"[{self.platform_name}] Screenshot (Algolia path) falhou: {exc}"
                        )

            # --- Estratégia 2: Browser + XHR (fallback para falha de DNS) ---
            # O browser tem seu próprio stack DNS — funciona mesmo quando
            # requests.post() falha com Errno 11001 no Windows.
            if not records:
                try:
                    self._page.goto(url, wait_until="domcontentloaded", timeout=40_000)
                    self._wait_for_products(timeout_ms=4_000)
                    self._wait_for_network_idle()
                    self._random_delay(min_s=2.5, max_s=5.0)
                    self._human_scroll(steps=8, step_px=350)
                    time.sleep(2.0)

                    # captura screenshot da página de busca
                    self._last_screenshot_busca = self.capture_screenshot(identifier=f"{keyword}_p{page}", tipo="busca")

                    html = self._page.content()
                    if page == 1:
                        html_busca_p1 = html

                    if self._captured_products:
                        logger.info(
                            f"[{self.platform_name}] {len(self._captured_products)} itens via XHR (browser)"
                        )
                        records = self._parse_captured_products(
                            keyword, keyword_category_map, offset
                        )

                    # --- Estratégia 3: DOM ---
                    if not records:
                        records = self._parse_dom(html, keyword, keyword_category_map, page, offset)

                except Exception as exc:
                    logger.warning(f"[{self.platform_name}] Erro no browser (pág {page}): {exc}")

            all_records.extend(records)

            if not records:
                logger.warning(
                    f"[{self.platform_name}] Página {page} retornou 0 itens. "
                    "Parando keyword."
                )
                break

            if page < page_limit:
                if not veio_da_api:
                    self._random_delay()
                else:
                    # A página veio da API do Algolia: não houve navegação para
                    # humanizar. 4–7s por keyword somavam ~4 min por turno.
                    self._random_delay(min_s=1.0, max_s=2.0)

        # --- Patrocinados (busca + PDP): a Algolia não tem anúncio nenhum ---
        # Roda mesmo com o orgânico vazio: anúncio sozinho na página também é
        # mídia (a amostra de PDP é que depende do orgânico, e para sozinha).
        try:
            ads = self._patrocinados_serp(keyword, html_busca_p1)
            novos = self._aplicar_patrocinados_serp(
                ads, all_records, keyword, keyword_category_map
            )
            self._amostrar_ads_pdp(all_records)
            all_records.extend(novos)
            all_records.extend(self._registros_ads_pdp(keyword))
        except Exception as exc:
            # Anúncio é camada extra: falha aqui nunca derruba o orgânico.
            logger.warning(f"[{self.platform_name}] Patrocinados de '{keyword}' falharam: {exc}")
        self._ads_kw = None

        self._log_search_result(keyword, len(all_records))
        logger.info(json.dumps({
            "plataforma": "Leroy Merlin",
            "keyword": keyword,
            "seller_metrics": self._seller_metrics,
            "timestamp": now_brt().isoformat(),
        }, ensure_ascii=False))
        self._seller_metrics = {k: 0 for k in self._seller_metrics}
        
        # ------------------------------------------------------------------
        # Sistema adaptativo: registra resultado para aprendizado contínuo
        # ------------------------------------------------------------------
        try:
            from utils.adaptive_scraper import AdaptiveScraperConfig
            
            # Leroy Merlin usa browser-first com fallback XHR/DOM
            strategy = "browser_first"
            
            duration_est = len(all_records) * 0.8  # Leroy é mais lento
            
            success = len(all_records) > 0
            error_type = None
            if not success:
                error_type = "no_results_or_block"
            
            AdaptiveScraperConfig.record_result(
                platform=self.platform_name,
                strategy=strategy,
                success=success,
                items_collected=len(all_records),
                duration_seconds=max(duration_est, 1.0),
                error_type=error_type,
                pages_attempted=page_limit,
                pages_successful=(page_limit if success else 0),
                wait_time_ms=3000,
                notes=f"Keyword: {keyword[:50]}" if keyword else None
            )
            
            # Registra evento WAF se houve bloqueio
            if error_type == "no_results_or_block":
                AdaptiveScraperConfig.record_waf_block(
                    platform=self.platform_name,
                    ip_type="residential",
                    strategy_used=strategy,
                    recovery_method="xhr_fallback"
                )
        except Exception as exc:
            logger.debug(f"[AdaptiveScraper] Erro ao registrar resultado: {exc}")
        
        return all_records
