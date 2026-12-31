"""
scrapers/dealers.py — Scraper para varejistas/dealers especializados em ar condicionado.

Diferente dos scrapers de marketplace, navega diretamente em páginas de
categoria (sem busca por keyword). Cada dealer é identificado pelo nome e
mapeado para uma URL fixa de catálogo.

Estratégia de extração (em ordem de prioridade):
  1. Extração via window.__RUNTIME__ / window.__STATE__ (VTEX)
  2. Parse DOM com cadeia de seletores — cobre VTEX IO, WooCommerce, genérico
  3. Debug HTML dump quando 0 itens encontrados

Paginação por tipo:
  - vtex        → ?page=2  (acrescenta ao final; mantém query string existente)
  - param_zero  → page=0 → page=1 → ... (troca o param na URL, 0-indexed)
  - woocommerce → /page/2/ (insere no path antes de query string)
  - query       → ?page=2 (genérico, igual vtex)
"""

import json
import re
import time
import random
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse, urlunparse

from bs4 import BeautifulSoup, Tag
from loguru import logger
from tenacity import retry, stop_after_attempt, wait_exponential

from config import LOGS_DIR, PLATFORM_TYPE
from scrapers.base import BaseScraper
from utils.text import parse_price, parse_rating, parse_review_count, parse_price_brazil, is_valid_product

# ---------------------------------------------------------------------------
# Dealer-specific configs with enhanced handling for problematic sites
# ---------------------------------------------------------------------------

# Ordem "mais vendidos" (31/12/2026): só onde o site OBEDECE ao parâmetro —
# conferido comparando a lista com e sem ele (Belmicro, FrioPecas, Bemol, Fujioka;
# Climario já usava). WebContinental, PoloAr e GBarbosa ignoram e seguem na ordem
# da loja. Não acrescente `order=` sem repetir essa comparação.
DEALER_CONFIGS: Dict[str, Dict] = {
    "Frigelar": {
        # FIX PROBLEMA #1: Oracle Commerce Cloud (SPA) - requer validação de CEP/sessão
        "url":        "https://www.frigelar.com.br/split-inverter/c",
        "pagination": "vtex",
        "max_pages":  5,
        "requires_cep": True,       # Exige injeção de CEP para liberar preços
        "default_cep":  "01310-100",  # CEP padrão (Av. Paulista, SP)
        "price_wait_selector": ".vtex-product-price-1-x-sellingPriceValue, [class*='sellingPrice']",
        "block_indicators": ["Valide seu acesso", "Insira um CEP do Brasil", "Código de acesso expirado"],
        # CORREÇÃO: Seletor específico para produtos OCC (knockout.js)
        "item_selector": ".product-box-container",
        "wait_for_js": True,        # Aguardar renderização JavaScript
        "wait_timeout": 10000,      # 10s timeout para renderização
    },
    "FerreiraCosta": {
        # FIX PROBLEMA #2: Next.js com SSR/CSR misturado - preços concatenados no DOM
        "url":             "https://www.ferreiracosta.com/Destaque/split-inverter-subcategoria",
        "pagination":      "query",
        "max_pages":       5,
        "infinite_scroll": True,   # carrega produtos via scroll; paginação tradicional ausente
        "nextjs_site": True,       # Site usa Next.js - extrair __NEXT_DATA__ se disponível
        "name_selector": "h2.product-name, .product-name a, [class*='ProductName']",
        "price_selector": "[class*='Price'], .price, [data-price]",
        # FIX: Usar get_text(separator=' ') para evitar concatenação
        "text_separator": " ",
        # CORREÇÃO: Seletor específico para produtos OCC (Oracle Commerce Cloud)
        "item_selector": "[data-testid^='product-card']",
        "wait_for_js": True,        # Aguardar renderização JavaScript
        "wait_timeout": 10000,      # 10s timeout para renderização
    },
    "PoloAr": {
        # FIX PROBLEMA #3: Preços injetados via XHR após carregamento inicial
        "url": (
            "https://www.poloar.com.br/ar-condicionado/inverter"
            "?category-1=ar-condicionado&category-2=inverter&fuzzy=0&operator=and"
            "&facets=category-1%2Ccategory-2%2Cfuzzy%2Coperator&sort=score_desc&page=0"
        ),
        "pagination": "param_zero",   # page=0 → page=1 → page=2 …
        "max_pages":  5,
        "ajax_prices": True,         # Preços carregados assincronamente
        "extended_wait": 15000,      # Timeout estendido para aguardar XHR (ms)
    },
    "ArCerto": {
        # FIX PROBLEMA #3: WooCommerce com preços lazy-load
        "url":        "https://www.arcerto.com/categoria/ar-condicionado-inverter/",
        "pagination": "woocommerce",
        "max_pages":  1,   # página 2+ dispara Cloudflare challenge — limitado a 1
        "ajax_prices": True,
        "extended_wait": 12000,
    },
    "Belmicro": {
        # URL atualizada (Mai/2026) com params VTEX explícitos — caminho lowercase
        # + initialMap/map para forçar a navegação pela categoria correta.
        # Volume base anterior: ~14-15 itens/dia (URL Ar-Condicionado-Split).
        "url": (
            "https://www.belmicro.com.br/climatizacao/ar-condicionado-split"
            "?initialMap=c&initialQuery=climatizacao&map=category-1,category-2"
            "&order=OrderByTopSaleDESC"
        ),
        "pagination": "vtex",
        "max_pages":  5,
    },
    "GoCompras": {
        "url":        "https://www.gocompras.com.br/ar-condicionado/split-hi-wall/",
        "pagination": "query",
        "max_pages":  5,
    },
    "FrioPecas": {
        # Mai/2026: dealer voltou a coletar (~12-15 itens/dia). URL atualizada
        # com params VTEX explícitos (initialMap/map/query) — equivalente VTEX
        # ao caminho `/ar-condicionado/ar-condicionado-split-inverter`, deixa
        # a navegação determinística pra Search VTEX.
        "url": (
            "https://www.friopecas.com.br/ar-condicionado"
            "?initialMap=c&initialQuery=ar-condicionado"
            "&map=category-1,category-2"
            "&query=/ar-condicionado/ar-condicionado-split-inverter"
            "&order=OrderByTopSaleDESC&searchState"
        ),
        "pagination": "vtex",
        "max_pages":  5,
        "prefer_jsonld": True,
    },
    "WebContinental": {
        # Review Mai/2026: dealer parado 20-31 dias (VTEX IO). Mesma estratégia
        # de fallback via JSON-LD.
        "url": (
            "https://www.webcontinental.com.br/climatizacao"
            "/ar-condicionado/ar-condicionado-split-hi-wall"
        ),
        "pagination": "vtex",
        "max_pages":  5,
        "prefer_jsonld": True,
    },
    "Dufrio": {
        # FIX PROBLEMA DUFRIO: Preços concatenados sem separador decimal
        # Ex: 182900 em vez de 1829,00 - corrigido em _extract_vtex_split_price()
        # FIX 2026-05-02: Seletor .product-item detectado no DOM (42 itens)
        "url":        "https://www.dufrio.com.br/ar-condicionado/ar-condicionado-split-inverter",
        "pagination": "vtex",
        "max_pages":  5,
        "vtex_split_price": True,  # Usa extração especial VTEX split price
        "item_selector": ".product-item",  # Seletor específico para container de produto
        "prefer_jsonld": True,  # JSON-LD tem 21 Products — fonte mais confiável
    },
    "Leveros": {
        # FIX PROBLEMA #4: Parser incompatível - 0 produtos extraídos
        # Adicionado seletor específico [data-sku] e priorização de JSON-LD
        "url":        "https://www.leveros.com.br/ar-condicionado/inverter",
        "pagination": "vtex",
        "max_pages":  5,
        # Priorizar JSON-LD como fonte primária (118 preços detectados)
        "prefer_jsonld": True,
        # Seletores customizados para o layout Leveros
        "item_selector_candidates": [
            # Seletor principal detectado no DOM
            "[data-sku]",
            # Seletores restritivos ao container principal
            "main [class*='product-item']",
            ".products-grid [class*='product-item']",
            "[class*='product-list'] [class*='product-item']",
            "[class*='shelf'] [class*='product-item']",
            "section[class*='shelf'] > div > div",
            # Fallback: product-card dentro de container principal apenas
            "main [class*='product-card']",
            ".products-grid [class*='product-card']",
            ".shelf-item",
            ".product-list-item",
        ],
    },
    "CentralAr": {
        # Maior dealer especializado em AC do Brasil — SAP Hybris (não VTEX)
        # FIX 2026-05-02: Seletor .pdc_product-item detectado no DOM (20 itens)
        # Plataforma SAP Hybris usa .pdc_product-item (Product Display Container)
        #
        # URL atualizada (Mai/2026): restringe à faixa 11-12k BTU (faixa mais
        # vendida do mercado residencial). Volume base anterior: ~17-21
        # itens/dia (URL ampla `/inverter/c/INVERTER`). MONITORAR — se o
        # volume cair sem ganho de qualidade, reverter.
        "url":        "https://www.centralar.com.br/ar-condicionado/inverter/11000-12000-btus/c/INVERTER_11000_12000",
        "pagination": "vtex",
        "max_pages":  5,

        # Seletor primário (SAP Hybris específico)
        "item_selector": ".pdc_product-item",

        # Seletores fallback se SAP redesenhar
        "item_selector_candidates": [
            ".pdc_product-item",                    # Primary SAP selector
            "[class*='pdc'][class*='product']",     # Broader SAP match
            "[class*='product-item']",              # Generic fallback
            "[class*='product'][class*='card']",    # Card style
            "div[data-product-id]",                 # Data attribute fallback
        ],

        # Price extraction (SAP Hybris usa estrutura diferente)
        "price_selector": "[class*='pdc'][class*='price'], [data-price], [itemprop='price']",
        "price_wait_selector": "[class*='price']",

        # Estratégia de extração
        "prefer_jsonld": False,  # JSON-LD é Organization, não Product em CentralAr
        "requires_cep": False,   # Cobertura nacional — sem bloqueio por CEP

        # SAP pode necessitar espera um pouco mais
        "wait_timeout": 8000,
    },
    "Climario": {
        # FIX PROBLEMA #3: URL desatualizada - faltam filtros VTEX para Hi-Wall Inverter
        # URL corrigida com map=category-2 para isolar produtos específicos
        # Review Mai/2026: parado 20-31 dias — priorizar JSON-LD como fallback.
        "url": (
            "https://www.climario.com.br/ar-condicionado"
            "?initialMap=c&initialQuery=ar-condicionado"
            "&map=category-1,category-2"
            "&query=/ar-condicionado/ar-condicionado-hi-wall-inverter"
            "&order=OrderByTopSaleDESC&searchState"
        ),
        "pagination": "vtex",
        "max_pages":  5,
        "prefer_jsonld": True,
    },
    "EngageEletro": {
        # FIX PROBLEMA #5: Ruído "Ofer Seman" - filtro anti-ruído muito agressivo
        # URL corrigida e configuração para priorizar JSON-LD (15 produtos limpos)
        "url":           "https://www.engageeletro.com.br/ar-e-clima/ar-condicionado/",
        "pagination":    "query",
        "max_pages":     5,
        # Priorizar JSON-LD como fonte primária (produtos já filtrados)
        "prefer_jsonld": True,
        # Plataforma customizada — usa classe "cardprod" (não VTEX/WooCommerce)
        "item_selector": ".cardprod",
        # Seletores específicos para nome e preço na plataforma customizada
        "name_selector": "a[title], .cardprod a",
        "price_selector": ".cardprod [class*='price'], .cardprod [class*='Price']",
    },

    # ── SPRINT 1 ── Nacional/Grande Porte ───────────────────────────────────

    "Carrefour": {
        # Nacional Retail — plataforma própria VTEX com WAF Akamai
        # Categoria específica de ar condicionado split inverter
        "url": (
            "https://www.carrefour.com.br/eletrodomesticos/climatizacao/"
            "ar-condicionado/split?order=OrderByTopSaleDESC"
        ),
        "pagination": "vtex",
        "max_pages":  8,
        # Akamai WAF — aguarda JS antes de extrair
        "wait_for_js":   True,
        "wait_timeout":  15_000,
        "block_indicators": ["Access Denied", "Please Wait", "checking your browser"],
    },

    # ── SPRINT 2 ── Regional Médio Porte ────────────────────────────────────

    "GrupoMateus": {
        # Norte/Nordeste — VTEX IO
        "url": (
            "https://www.grupoMateus.com.br/ar-condicionado/ar-condicionado-split"
            "?order=OrderByTopSaleDESC"
        ),
        "pagination": "vtex",
        "max_pages":  5,
    },
    "Eletrozema": {
        # MG/GO/ES — VTEX IO
        # Review Mai/2026: parado desde 26/04 (par com CentralAr, mesma causa
        # raiz VTEX IO). Priorizar JSON-LD e aguardar render JS, pois o WAF
        # tem retornado HTML incompleto em DOMContentLoaded.
        "url": "https://www.eletrozema.com.br/ar-condicionado/split-inverter/c",
        "pagination": "vtex",
        "max_pages":  5,
        "prefer_jsonld": True,
        "wait_for_js":   True,
        "wait_timeout":  12_000,
    },
    "Angeloni": {
        # Sul (SC/PR/RS) — plataforma própria WooCommerce-like
        "url": "https://www.angeloni.com.br/super/c/eletrodomesticos/climatizacao/ar-condicionado",
        "pagination": "query",
        "max_pages":  5,
    },
    "ImperioDigital": {
        # Nordeste — VTEX IO
        "url": (
            "https://www.imperiodigital.com.br/ar-condicionado/split"
            "?order=OrderByTopSaleDESC"
        ),
        "pagination": "vtex",
        "max_pages":  5,
    },

    # ── SPRINT 3 ── Regional Pequeno Porte ──────────────────────────────────

    "NossoLar": {
        # Norte/Centro-Oeste — VTEX IO
        "url": "https://www.nossolar.com.br/ar-condicionado/split-inverter/c",
        "pagination": "vtex",
        "max_pages":  5,
    },
    "Bemol": {
        # Amazonas — VTEX IO
        # URL atualizada (Mai/2026): 0 registros históricos com caminho
        # `/ar-condicionado/split`. Caminho mais profundo com hierarquia
        # completa de categorias + params VTEX explícitos.
        "url": (
            "https://www.bemol.com.br/ar-e-ventilacao/ar-condicionado/ar-condicionado-split"
            "?initialMap=c&initialQuery=ar-e-ventilacao"
            "&map=category-1,category-2,category-3"
            "&order=OrderByTopSaleDESC"
        ),
        "pagination":    "vtex",
        "max_pages":     5,
        "prefer_jsonld": True,
    },
    "CasasDAgua": {
        # Sul (SC/RS) — VTEX IO
        "url": (
            "https://www.casasdagua.com.br/ar-condicionado/split"
            "?order=OrderByTopSaleDESC"
        ),
        "pagination": "vtex",
        "max_pages":  5,
    },
    "TVLar": {
        # Nordeste — VTEX IO
        "url": "https://www.tvlar.com.br/ar-condicionado/split-inverter/c",
        "pagination": "vtex",
        "max_pages":  5,
    },
    "Zenir": {
        # Nordeste/Norte — plataforma própria
        "url": "https://www.zenir.com.br/ar-condicionado/",
        "pagination": "query",
        "max_pages":  5,
    },
    "CenterKennedy": {
        # Nordeste — VTEX IO
        "url": "https://www.centerkennedy.com.br/ar-condicionado/split-inverter/c",
        "pagination": "vtex",
        "max_pages":  5,
    },
    "NorteRefrigeracao": {
        # Norte — especializado em climatização
        "url": "https://www.norterefrigeracao.com.br/ar-condicionado/",
        "pagination": "query",
        "max_pages":  5,
    },
    "ArmazemParaiba": {
        # Nordeste (PI/MA/CE/RN) — VTEX IO
        "url": (
            "https://www.armazemparaiba.com.br/ar-condicionado/split"
            "?order=OrderByTopSaleDESC"
        ),
        "pagination": "vtex",
        "max_pages":  5,
    },
    "ADias": {
        # Nordeste (PE/AL) — VTEX IO
        "url": "https://www.adias.com.br/ar-condicionado/split-inverter/c",
        "pagination": "vtex",
        "max_pages":  5,
    },

    # ── SPRINT 4 ── Regional Especializado/Nicho ────────────────────────────

    "Carajas": {
        # Norte (PA/AP/AM) — VTEX IO
        "url": (
            "https://www.carajas.com.br/ar-condicionado/split"
            "?order=OrderByTopSaleDESC"
        ),
        "pagination": "vtex",
        "max_pages":  5,
    },
    "QueroQuero": {
        # Sul (RS/SC/PR) — VTEX IO
        "url": "https://www.queroquero.com.br/eletrodomesticos/climatizacao/ar-condicionado/c",
        "pagination": "vtex",
        "max_pages":  5,
    },
    "Fujioka": {
        # Centro-Oeste (GO/DF) — varejo de eletro; plataforma VTEX
        # (URLs de produto terminam em `/p`, padrão clássico VTEX).
        # Domínio real é fujioka.com.br — a entrada anterior usava o typo
        # `fijioka.com.br`, que não resolve.
        "url": (
            "https://www.fujioka.com.br/eletrodomesticos/ar-condicionado"
            "?order=OrderByTopSaleDESC"
        ),
        "pagination": "vtex",
        "max_pages":  5,
        "prefer_jsonld": True,
    },
    "Edimil": {
        # ON HOLD — domínio edimil.com.br não resolve (ERR_NAME_NOT_RESOLVED).
        # Candidato: lojasedmil.com.br (Lojas Edmil, MG). Caminho da categoria
        # de AC ainda não validado — reativar após confirmar URL definitiva.
        "url": "https://www.lojasedmil.com.br/ar-e-ventilacao/arcondicionado/",
        "pagination": "vtex",
        "max_pages":  5,
        "on_hold": True,
    },
    "UnicaAR": {
        # ON HOLD — domínio unicaar.com.br não resolve (ERR_NAME_NOT_RESOLVED).
        # Candidato: unicaarcondicionado.com.br (Única Ar Condicionado, RJ).
        # Caminho da categoria de AC ainda não validado — reativar após
        # confirmar URL definitiva.
        "url": "https://www.unicaarcondicionado.com.br/ar-condicionado",
        "pagination": "vtex",
        "max_pages":  5,
        "on_hold": True,
    },
    "TopMoveis": {
        # ON HOLD — domínio topmoveiseletro.com.br não resolve
        # (ERR_NAME_NOT_RESOLVED). Candidato: lojastopmoveis.com.br (Lojas
        # Top Móveis e Eletros). Caminho da categoria de AC ainda não
        # validado — reativar após confirmar URL definitiva.
        "url": "https://www.lojastopmoveis.com.br/ar-condicionado",
        "pagination": "vtex",
        "max_pages":  5,
        "on_hold": True,
    },

    # ── SPRINT 5 ── Novos Varejos (Mai/2026) ────────────────────────────────

    "Martinello": {
        # Sul (RS/SC) — varejo de eletro; URLs de produto têm sufixo numérico
        # (ex: `-79285`) sem `/p` — plataforma não-VTEX (provável Linx/Wake
        # ou customizada). JSON-LD costuma estar disponível em sites neste
        # padrão; priorizar essa fonte como primária.
        "url":           "https://www.martinello.com.br/ar-e-ventilacao/ar-condicionado",
        "pagination":    "query",
        "max_pages":     5,
        "prefer_jsonld": True,
    },
    "GBarbosa": {
        # Nordeste (SE/AL/BA) — rede de supermercados; e-commerce VTEX
        # (URLs de produto terminam em `/p`). Categoria específica de AC
        # dentro do hub de climatização.
        "url":           "https://www.gbarbosa.com.br/eletro/climatizacao/ar-condicionado",
        "pagination":    "vtex",
        "max_pages":     5,
        "prefer_jsonld": True,
    },
    "Gazin": {
        # Centro-Oeste/Sul (MS/MT/PR/etc) — varejo de eletro com e-commerce
        # próprio (não VTEX). URL com `filtro=d:category:...` + `sortBy`
        # indica plataforma customizada / Linx-like. Sufixo `Ar Condicionado
        # Split` no filtro restringe à categoria correta.
        "url": (
            "https://www.gazin.com.br/categoria/ar-condicionado"
            "?filtro=d:category:Ar%20Condicionado%20Split&sortBy=relevancia"
        ),
        "pagination":    "query",
        "max_pages":     5,
        "prefer_jsonld": True,
    },
}

# ---------------------------------------------------------------------------
# Strings de UI que não são produtos — filtradas antes de registrar
# ---------------------------------------------------------------------------
_JUNK_STRINGS: frozenset = frozenset({
    "favoritar esse produto", "adicionar ao carrinho", "comparar",
    "ver detalhes", "comprar", "saiba mais", "adicionar", "ver produto",
    "ver oferta", "adicionar à lista", "lista de desejos", "wishlist",
    "favoritar", "adicionar à sacola", "ir para o produto",
    "ver mais detalhes", "selecione", "escolha",
})

# ---------------------------------------------------------------------------
# Filtro RAC Residencial — inclui apenas splits/janeleiros residenciais BTU 7k-30k
# ---------------------------------------------------------------------------

# Termos FORTES — presença de qualquer um confirma produto RAC residencial
_RAC_INCLUDE_STRONG: frozenset = frozenset({
    "btu", "ar condicionado", "ar-condicionado",
    "split", "inverter", "hi-wall", "hi wall", "hiwall",
    "piso teto", "piso-teto", "cassete", "janeleiro",
    "evaporadora", "condensadora",
    "quente frio", "quente-frio", "só frio", "so frio",
})

# Termos FRACOS — necessários pelo menos 2 para confirmar
_RAC_INCLUDE_WEAK: frozenset = frozenset({
    "climatizador", "clima", "refrigeração", "refrigeracao",
    "frio", "gelagem", "btus", "kw",
    "monofasico", "monofásico", "bifasico", "bifásico",
    "r32", "r410a", "r-32", "r-410a",
})

# Termos de EXCLUSÃO — presença de qualquer um exclui o produto
_RAC_EXCLUDE: frozenset = frozenset({
    # Produto errado — eletrodomésticos e eletrônicos
    "geladeira", "refrigerador", "freezer", "frigobar",
    "lavadora", "máquina de lavar", "maquina de lavar",
    "secadora", "lava-louças", "lava louças",
    "micro-ondas", "microondas", "forno",
    "fogão", "fogao", "cooktop",
    "televisão", "televisao", "tv ", " tv,", "monitor",
    "notebook", "computador", "celular", "smartphone",
    "tablet", "iphone", "ipad", "galaxy",
    "fone", "headset", "headphone",
    # Categoria errada — ventilação não-AC
    "ventilador", "circulador", "purificador",
    "umidificador", "desumidificador",
    # Partes/acessórios — não são produtos RAC completos
    "controle remoto", "suporte", "filtro hepa",
    "capa para ar", "cobertura para ar",
    "fralda", "calcinha", "cueca", "roupa",
    "tênis", "sapato", "bolsa",
    # Comercial/industrial — fora do escopo residencial
    "chiller", "central de ar", "fan coil", "fancoil",
    "self-contained", "self contained",
    "vrv", "vrf", "condensadora central",
})

# Faixa de BTUs válida para RAC residencial
_BTU_RANGE = (7_000, 60_000)

# Regex compilados para performance
_RAC_INCLUDE_RE = re.compile(
    r"\b(" + "|".join(re.escape(t) for t in _RAC_INCLUDE_STRONG) + r")\b",
    re.IGNORECASE,
)
_RAC_WEAK_RE = re.compile(
    r"\b(" + "|".join(re.escape(t) for t in _RAC_INCLUDE_WEAK) + r")\b",
    re.IGNORECASE,
)
_RAC_EXCLUDE_RE = re.compile(
    r"\b(" + "|".join(re.escape(t) for t in _RAC_EXCLUDE) + r")\b",
    re.IGNORECASE,
)
_BTU_RE = re.compile(r"\b(\d{4,6})\s*(?:btu|btus)\b", re.IGNORECASE)

# ---------------------------------------------------------------------------
# Seletores CSS — cadeia de fallback cobrindo VTEX IO, WooCommerce e genérico
# ---------------------------------------------------------------------------

_SELECTORS = {
    "item_candidates": [
        # ── VTEX IO (2020+) ──────────────────────────────────────────────
        'article[class*="vtex-product-summary-2-x-element"]',
        'section[class*="vtex-product-summary-2-x-element"]',
        'div[class*="vtex-product-summary-2-x-element"]',
        '[class*="vtex-product-summary-2-x-container"]',
        # ── VTEX legacy / styled-components ─────────────────────────────
        'li.product-summary',
        'div[class*="productSummary"]',
        '.prateleira li',
        '.shelves li',
        'li[class*="ProductCard"]',
        'div[class*="ProductCard__Wrapper"]',
        # ── WooCommerce ──────────────────────────────────────────────────
        'ul.products li.product',
        'ul.products li[class*="product"]',
        'li.product-type-simple',
        'li.type-product',
        # ── Genérico ─────────────────────────────────────────────────────
        '[class*="product-card"]:not(script)',
        '[class*="ProductCard"]:not(script)',
        'li[class*="product-item"]',
        'div[class*="product-item"]',
        '[data-product-id]',
        '[data-sku]',
        'article[class*="product"]',
        # ── EngageEletro (plataforma customizada) ────────────────────────
        '.cardprod',
        '[class*="cardprod"]',
    ],
    "title_candidates": [
        # VTEX IO
        '[class*="vtex-product-summary-2-x-productNameContainer"]',
        '[class*="productNameContainer"]',
        '[class*="ProductName__Link"]',
        '[class*="ProductName"]',
        '[class*="productName"]',
        '[class*="nameContainer"]',
        # WooCommerce
        '.woocommerce-loop-product__title',
        'h2.product-title',
        'h3.product-title',
        # Ferrreira Costa e genéricos
        'h2.product-name',
        '.product-name a',
        '[class*="product-title"]',
        '[class*="product-name"]',
        # Fallback headings
        'h2[class*="title"]', 'h3[class*="title"]', 'h4[class*="title"]',
        'h2[class*="name"]',  'h3[class*="name"]',
        'h2', 'h3',
    ],
    "price_candidates": [
        # ── VTEX IO — valor montado ──────────────────────────────────────
        '[class*="vtex-product-price-1-x-sellingPriceValue"]',
        '[class*="vtex-product-price-1-x-sellingPrice"]:not([class*="Container"])',
        '[class*="sellingPriceValue"]',
        '[class*="sellingPrice"]:not([class*="Container"])',
        '[class*="spotPriceValue"]',
        '[class*="spotPrice"]:not([class*="Container"])',
        # ── VTEX IO — partes do preço (integer + decimal) ────────────────
        # Tratadas em _extract_vtex_split_price(); listadas aqui como fallback
        '[class*="currencyContainer"]',
        '[class*="currencyInteger"]',
        # ── VTEX legacy ──────────────────────────────────────────────────
        '.price .skuBestPrice',
        '.product-summary-price .skuBestPrice',
        '.skuBestPrice',
        # ── WooCommerce ──────────────────────────────────────────────────
        '.price ins .woocommerce-Price-amount',
        '.price .woocommerce-Price-amount bdi',
        'span.woocommerce-Price-amount',
        # ── Atributos de dados / microdata ───────────────────────────────
        '[itemprop="price"]',
        '[data-price]',
        # ── Genérico ─────────────────────────────────────────────────────
        '.price strong',
        '.price > span',
        'span.price-value',
        '[class*="sale-price"]',
        '[class*="salePrice"]',
        '[class*="price-value"]',
        '[class*="PriceValue"]',
        '[class*="product-price"]',
        '[class*="ProductPrice"]',
        '[class*="BestPrice"]',
        '[class*="bestPrice"]',
        '[class*="price"]',
    ],
    "rating_candidates": [
        '[class*="vtex-product-review"]',
        '[class*="rating"]',
        '[class*="Rating"]',
        '.star-rating',
        '[class*="stars"]',
        '[class*="review-score"]',
    ],
    "review_count_candidates": [
        '[class*="review-count"]',
        '[class*="reviewCount"]',
        '[class*="ReviewCount"]',
        '[class*="ratings-count"]',
        '[class*="totalReviews"]',
    ],
    # Indicadores de "próxima página" para detecção de fim de catálogo
    "next_page_candidates": [
        'a[aria-label*="próxima" i]',
        'a[aria-label*="next" i]',
        'a[class*="pagination-next"]:not([disabled])',
        'a[class*="paginationNext"]:not([disabled])',
        '.woocommerce-pagination a.next',
        '[class*="pagination"] a[rel="next"]',
        'a[class*="next"]:not([disabled])',
    ],
}

# Número mínimo de itens para considerar a página válida
_MIN_ITEMS = 3
_MIN_TITLE_LEN = 8    # títulos menores que isso são UI/lixo
_MAX_TITLE_LEN = 300


class DealerScraper(BaseScraper):
    """
    Scraper para varejistas/dealers especializados em ar condicionado.

    Cada chamada a search() corresponde a um dealer (identificado pelo nome).
    A URL de catálogo e estratégia de paginação são definidas em DEALER_CONFIGS.
    """

    platform_name = "Dealer"   # sobrescrito dinamicamente por search()

    def __init__(self, headless: bool = True) -> None:
        super().__init__(headless=headless)
        self._current_dealer: str = ""

    # ------------------------------------------------------------------
    # URL builders
    # ------------------------------------------------------------------

    @staticmethod
    def _build_page_url(base_url: str, page: int, pagination: str) -> str:
        """
        Gera a URL para a página N do catálogo de acordo com a estratégia
        de paginação do dealer.

        Args:
            base_url:   URL da primeira página (conforme DEALER_CONFIGS)
            page:       número da página (1-indexed)
            pagination: "vtex" | "param_zero" | "woocommerce" | "query"

        Returns:
            URL da página N.
        """
        if page == 1:
            return base_url

        if pagination == "woocommerce":
            # Insere /page/N/ no path antes de qualquer query string
            parsed = urlparse(base_url)
            path = parsed.path.rstrip("/")
            new_path = f"{path}/page/{page}/"
            return urlunparse(parsed._replace(path=new_path))

        if pagination == "param_zero":
            # 0-indexed: page 1 → page=0, page 2 → page=1, …
            return re.sub(r"(page=)\d+", rf"\g<1>{page - 1}", base_url)

        # "vtex" e "query": acrescenta ?page=N ou &page=N
        sep = "&" if "?" in base_url else "?"
        return f"{base_url}{sep}page={page}"

    # ------------------------------------------------------------------
    # Detecção de itens no DOM
    # ------------------------------------------------------------------

    @staticmethod
    def _detect_items(
        soup: BeautifulSoup,
        item_selector: Optional[str] = None,
        item_selector_candidates: Optional[List[str]] = None,
        max_items: int = 120,
    ) -> Tuple[List[Tag], str]:
        """
        Itera pelos seletores de container até encontrar entre _MIN_ITEMS e max_items
        resultados.

        Ordem de prioridade:
          1. item_selector (string única do config)
          2. item_selector_candidates (lista do config, ex: Leveros)
          3. _SELECTORS["item_candidates"] (cadeia genérica)

        O sanity check max_items evita que seletores genéricos como
        [class*="product-card"] retornem centenas de elementos de UI (Leveros: 775 itens).
        O override de uma string única (item_selector) ignora o sanity check pois
        foi confirmado manualmente.
        """
        # 1. Override único (ex: EngageEletro ".cardprod")
        if item_selector:
            items = soup.select(item_selector)
            if len(items) >= _MIN_ITEMS:
                return items, item_selector
            logger.debug(
                f"item_selector override '{item_selector}' retornou {len(items)} — "
                "usando cadeia genérica"
            )

        # 2. Lista de candidatos específicos do dealer (ex: Leveros)
        if item_selector_candidates:
            for sel in item_selector_candidates:
                items = soup.select(sel)
                if _MIN_ITEMS <= len(items) <= max_items:
                    return items, sel
            logger.debug("item_selector_candidates não retornaram resultado válido")

        # 3. Cadeia genérica com sanity check de max_items
        for sel in _SELECTORS["item_candidates"]:
            items = soup.select(sel)
            if _MIN_ITEMS <= len(items) <= max_items:
                return items, sel

        return [], "nenhum"

    @staticmethod
    def _first_match(item: Tag, candidates: List[str]) -> Optional[Tag]:
        for sel in candidates:
            el = item.select_one(sel)
            if el:
                return el
        return None

    # ------------------------------------------------------------------
    # Validação de título
    # ------------------------------------------------------------------

    @staticmethod
    def _is_junk_title(text: Optional[str]) -> bool:
        """
        CORREÇÃO PROBLEMA #2: Retorna True para strings que claramente não são nomes de produto.
        Protege contra None e usa safe_lower para evitar AttributeError.
        """
        if not text:
            return True
        t = text.strip()
        if len(t) < _MIN_TITLE_LEN or len(t) > _MAX_TITLE_LEN:
            return True
        # CORREÇÃO: usar safe_lower para proteger contra None
        if DealerScraper._safe_lower(t) in _JUNK_STRINGS:
            return True
        # String só com dígitos/símbolos não é título de produto
        if re.match(r'^[\d\s.,R$%\-/]+$', t):
            return True
        return False

    @staticmethod
    def _safe_lower(text: Optional[str]) -> str:
        """
        CORREÇÃO PROBLEMA #2: Converte texto para lowercase com segurança.
        Evita AttributeError quando text é None.
        
        Args:
            text: Texto para converter (pode ser None)
        
        Returns:
            String em lowercase ou string vazia se text for None
        """
        if text is None:
            return ""
        if not isinstance(text, str):
            return str(text).lower()
        return text.lower()

    # ------------------------------------------------------------------
    # Extração de preço — VTEX split e meta[itemprop]
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_vtex_split_price(item: Tag) -> Optional[str]:
        """
        VTEX IO fragmenta o preço em três elementos:
          currencyInteger + currencyDecimalSeparator + currencyDecimalDigits
        Este método os une e retorna a string "R$ NNNN,NN".
        Retorna None se o padrão não for encontrado.
        
        CORREÇÃO: Garante inserção de vírgula decimal mesmo quando separador
        está ausente no DOM (caso comum na Dufrio e outros sites VTEX).
        Assume últimos 2 dígitos como centavos quando separador não encontrado.
        """
        int_el = item.select_one('[class*="currencyInteger"]')
        if not int_el:
            return None
        price_str = int_el.get_text(strip=True)
        sep_el = item.select_one('[class*="currencyDecimalSeparator"]')
        dec_el = item.select_one('[class*="currencyDecimalDigits"]')
        
        # Extrai texto do separador e decimais
        sep_text = sep_el.get_text(strip=True) if sep_el else ""
        dec_text = dec_el.get_text(strip=True) if dec_el else ""
        
        # CORREÇÃO DUFRIO: Se não há separador mas há decimais, insere vírgula
        if not sep_text and dec_text:
            sep_text = ","
        
        # Monta string de preço no formato brasileiro
        price_str = price_str + sep_text + dec_text

        # NOTE: não inserir vírgula em strings puramente numéricas sem decimais
        # (ex: currencyInteger="1829" sem dec_el → preço é 1829,00, não 18,29)
        # O Python float guard em parse_price_brazil cobre o caso "1829.0".

        return f"R$ {price_str}" if price_str else None

    @staticmethod
    def _extract_price_el(item: Tag) -> Optional[str]:
        """
        Extrai o preço de um item tentando, em ordem:
          1. Seletores CSS da cadeia _SELECTORS["price_candidates"]
          2. VTEX split price (currencyInteger + partes)
          3. meta[itemprop="price"] (valor no atributo content)
          4. [data-price] atributo
          5. Regex R$ no texto completo do item
        
        CORREÇÃO PROBLEMA #2: Usa get_text(separator=' ') para evitar concatenação
        de strings sem espaço. Aplica sanitização robusta antes de retornar.
        """
        # 1. Seletores CSS
        for sel in _SELECTORS["price_candidates"]:
            el = item.select_one(sel)
            if el:
                # meta e elementos com atributo data-price → valor no atributo
                if el.name == "meta":
                    val = el.get("content", "").strip()
                    if val:
                        return f"R$ {val}"
                    continue
                # CORREÇÃO: usa separator=' ' para evitar "13% OFFR$ 1.994,91no pix"
                text = el.get_text(separator=' ', strip=True)
                # Evita capturar container vazio ou texto sem dígito
                if text and re.search(r'\d', text):
                    return text

        # 2. VTEX split
        split = DealerScraper._extract_vtex_split_price(item)
        if split:
            return split

        # 3. [data-price] atributo direto
        for el in item.select("[data-price]"):
            val = el.get("data-price", "").strip()
            if val and re.search(r'\d', val):
                return f"R$ {val}"

        # 4. Regex R$ no texto completo — CORREÇÃO: extrai primeiro valor válido
        item_text = item.get_text(" ", strip=True)
        m = re.search(r'R\$\s*([\d.,]+)', item_text)
        if m:
            return f"R$ {m.group(1)}"

        return None

    # ------------------------------------------------------------------
    # Aguarda carregamento de preços (JS lazy-load)
    # ------------------------------------------------------------------

    def _wait_for_prices(self) -> None:
        """
        Aguarda renderização de preços e produtos da página.

        Estratégia em 3 camadas:
        1. Aguarda produtos renderizarem (usando _wait_for_products)
        2. Aguarda preços carregarem (fetch separado em VTEX)
        3. Se ajax_prices=True, aguarda networkidle (XHR em PoloAr, etc)

        Respeita wait_timeout e ajax_prices do config do dealer.
        """
        config = DEALER_CONFIGS.get(self._current_dealer, {})
        wait_timeout = config.get("wait_timeout", 10_000)  # default 10s
        ajax_prices = config.get("ajax_prices", False)
        extended_wait = config.get("extended_wait", 15_000)  # para PoloAr

        # Camada 1: Aguardar produtos renderizarem (DOM)
        self._wait_for_products(timeout=wait_timeout)

        # Camada 2: Se AJAX prices, aguardar XHR completar
        if ajax_prices:
            logger.debug(f"[{self.platform_name}] Aguardando XHR (AJAX prices)...")
            try:
                self._page.wait_for_load_state("networkidle", timeout=extended_wait)
                logger.debug(f"[{self.platform_name}] XHR completo")
            except Exception as e:
                logger.debug(f"[{self.platform_name}] Timeout XHR: {e} — continuando assim mesmo")

        # Camada 3: Aguardar preços carregarem via fetch (VTEX IO)
        price_wait_selectors = [
            '[class*="sellingPrice"]',
            '[class*="currencyInteger"]',
            '[class*="currencyDecimal"]',
            '[class*="skuBestPrice"]',
            '.price',
            '[data-price]',
            '[itemprop="price"]',
            '.woocommerce-Price-amount',
            'span[class*="Price"]',
        ]

        for sel in price_wait_selectors:
            try:
                self._page.wait_for_selector(sel, timeout=3_000)  # timeout curto por seletor
                logger.debug(f"[{self.platform_name}] Preços renderizados ({sel})")
                return
            except Exception:
                continue

        logger.debug(f"[{self.platform_name}] Nenhum preço encontrado — extraindo HTML assim mesmo")

    # ------------------------------------------------------------------
    # Infinite scroll (FerreiraCosta e similares)
    # ------------------------------------------------------------------

    def _scroll_to_load_all(self, max_scrolls: int = 15) -> None:
        """
        Rola a página até o fim repetidamente para disparar infinite scroll.
        Para quando a altura da página não cresce mais ou atinge max_scrolls.
        """
        prev_height = 0
        for _ in range(max_scrolls):
            curr_height = self._page.evaluate("document.body.scrollHeight")
            if curr_height == prev_height:
                break
            prev_height = curr_height
            self._page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            time.sleep(random.uniform(1.5, 2.5))
        # Volta ao topo para estabilizar o DOM
        self._page.evaluate("window.scrollTo(0, 0)")
        time.sleep(0.5)

    # ------------------------------------------------------------------
    # Deduplicação defensiva
    # ------------------------------------------------------------------

    @staticmethod
    def _deduplicate(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Remove duplicatas por (Plataforma, Produto/SKU normalizado).
        Chave deliberadamente SEM posição — cobre carrosséis onde o mesmo
        produto aparece em posições consecutivas diferentes.
        Quando há colisão, mantém o registro com preço preenchido.
        Reatribui posição orgânica e geral em sequência limpa após dedup.
        """
        seen: Dict[tuple, Dict[str, Any]] = {}

        for row in records:
            # CORREÇÃO PROBLEMA #2: usar safe_lower para proteger contra None
            title = DealerScraper._safe_lower(row.get("Produto / SKU")).strip()
            key = (row.get("Plataforma", ""), title)
            if key in seen:
                if not seen[key].get("Preço (R$)") and row.get("Preço (R$)"):
                    seen[key] = row
            else:
                seen[key] = row

        result = list(seen.values())

        # Reatribui posições em sequência limpa (1, 2, 3, …)
        for i, row in enumerate(result, start=1):
            row["Posição Orgânica"] = i
            row["Posição Geral"]    = i

        no_price = sum(1 for r in result if not r.get("Preço (R$)"))
        if no_price:
            logger.warning(
                f"{no_price}/{len(result)} registros sem preço após dedup"
            )
        return result

    # ------------------------------------------------------------------
    # Correção de título com marca concatenada (ArCerto bug)
    # ------------------------------------------------------------------

    @staticmethod
    def _fix_brand_concat(title: str) -> str:
        """
        Corrige casos onde o texto de um elemento de marca foi concatenado
        diretamente ao nome do produto sem espaço, ex:
          "ElginAr Condicionado Split..." → "Ar Condicionado Split..."
          "MideaAr Condicionado..."      → "Ar Condicionado..."

        Isso ocorre quando o seletor captura um container que tem tanto o
        elemento de marca quanto o de título como filhos, e get_text() os une.
        """
        from config import BRANDS
        for brand in BRANDS:
            if title.startswith(brand) and len(title) > len(brand):
                next_char = title[len(brand)]
                # Concatenação sem espaço: "ElginAr" — próximo char é maiúscula ou dígito
                if next_char.isupper() or next_char.isdigit():
                    return title[len(brand):]
        return title

    # ------------------------------------------------------------------
    # Validação de produto — filtro de ruído (PROBLEMA #5)
    # ------------------------------------------------------------------

    @staticmethod
    def _is_rac_residential(title: str) -> bool:
        """
        Valida se o título corresponde a um produto RAC residencial (split/janeleiro, 7k-60k BTU).

        Estratégia:
          1. Exclusão imediata — termos que indicam categoria errada (geladeira, TV, etc.)
          2. Inclusão forte — qualquer termo forte (BTU, split, inverter, hi-wall…)
          3. Inclusão fraca — 2+ termos fracos (kW, R-32, bifásico…)
          4. Validação de faixa BTU quando detectado no título

        Returns:
            True se for produto RAC residencial válido.
        """
        if not title or len(title.strip()) < 10:
            return False

        t = title.lower()

        # 1. Exclusão imediata
        if _RAC_EXCLUDE_RE.search(t):
            logger.debug(f"[RACFilter] Excluído (blocklist): '{title[:60]}'")
            return False

        # 2. Inclusão forte — qualquer match confirma produto
        if _RAC_INCLUDE_RE.search(t):
            # Valida faixa de BTU quando explicitamente mencionado
            m = _BTU_RE.search(t)
            if m:
                btu = int(m.group(1))
                if not (_BTU_RANGE[0] <= btu <= _BTU_RANGE[1]):
                    logger.debug(
                        f"[RACFilter] BTU fora da faixa ({btu}): '{title[:60]}'"
                    )
                    return False
            return True

        # 3. Inclusão fraca — exige 2+ termos
        weak_matches = _RAC_WEAK_RE.findall(t)
        if len(weak_matches) >= 2:
            return True

        logger.debug(f"[RACFilter] Sem keywords suficientes: '{title[:60]}'")
        return False

    @staticmethod
    def _is_valid_product_title(title: str) -> bool:
        """
        Valida se o título corresponde a um produto real de ar-condicionado,
        filtrando banners, promoções e elementos de UI.

        Delega a validação substantiva para _is_rac_residential() e adiciona
        apenas filtros de formato (comprimento, junk strings exactas).

        Args:
            title: Título do produto extraído do DOM/JSON-LD

        Returns:
            True se for produto válido, False se for ruído/UI
        """
        if not title:
            return False

        name = DealerScraper._safe_lower(title).strip()

        # 1. LISTA NEGRA EXATA - rejeita banners/promoções conhecidos
        exact_blacklist = {
            'ofer seman', 'oferta semana', 'oferta da semana',
            'banner', 'promoção', 'promo', 'destaque', 'mais vendidos', '',
        }
        if name in exact_blacklist:
            logger.debug(f"[BlacklistExata] Rejeitado: '{title[:60]}'")
            return False

        # 2. Comprimento mínimo
        if len(title.strip()) < 10:
            logger.debug(f"[ProdutoInválido] Muito curto ({len(title)} chars): '{title}'")
            return False

        # 3. Filtro RAC residencial
        return DealerScraper._is_rac_residential(title)

    # ------------------------------------------------------------------
    # Extração de preço via JSON-LD (schema.org/Product)
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Normalização e matching JSON-LD
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_for_match(text: str) -> str:
        """Normaliza string para comparação: minúsculo, sem acentos, sem pontuação."""
        import unicodedata
        text = unicodedata.normalize("NFKD", text)
        text = "".join(c for c in text if not unicodedata.combining(c))
        text = re.sub(r"[^\w\s]", " ", text.lower())
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def _jsonld_match(title: str, jsonld_prices: Dict[str, float]) -> Optional[float]:
        """
        Tenta casar um título de produto com as entradas do dict JSON-LD.

        Estratégias em ordem:
          1. Exact match (após normalização)
          2. Containment: um é substring do outro
          3. Word intersection ≥ 60% (Jaccard sobre palavras >2 chars)
        Retorna o preço do melhor match ou None.
        """
        if not jsonld_prices or not title:
            return None

        norm_title = DealerScraper._normalize_for_match(title)
        title_words = {w for w in norm_title.split() if len(w) > 2}

        best_price: Optional[float] = None
        best_score: float = 0.0

        for jname, jprice in jsonld_prices.items():
            norm_jname = DealerScraper._normalize_for_match(jname)

            # 1. Exact
            if norm_title == norm_jname:
                return jprice

            # 2. Containment (um contém o outro)
            if len(norm_title) > 15 and (norm_title in norm_jname or norm_jname in norm_title):
                return jprice

            # 3. Word intersection
            j_words = {w for w in norm_jname.split() if len(w) > 2}
            if not title_words or not j_words:
                continue
            common = len(title_words & j_words)
            score = common / min(len(title_words), len(j_words))
            if score > best_score:
                best_score = score
                best_price = jprice

        # Retorna apenas se score ≥ 60% (evita falsos positivos)
        return best_price if best_score >= 0.60 else None

    @staticmethod
    def _jsonld_match_by_index(
        title: str,
        jsonld_prices: Dict[str, float],
        jsonld_price_list: List[float],
        item_index: int,
    ) -> Optional[float]:
        """
        Fallback: tenta atribuir preço por posição quando o matching por nome falha.
        Usado quando JSON-LD e DOM têm número similar de itens mas os nomes não batem.
        """
        if not jsonld_price_list or item_index >= len(jsonld_price_list):
            return None
        # Só usa fallback por índice se tiver pelo menos 1 preço no JSON-LD
        if len(jsonld_prices) == 0:
            return None
        return jsonld_price_list[item_index]

    @staticmethod
    def _extract_jsonld_prices(html: str) -> Dict[str, float]:
        """
        Lê scripts application/ld+json e constrói um dict {nome_lower: preco}.
        Funciona em VTEX, WooCommerce e qualquer site com schema.org/Product.
        Usado como fallback quando seletores CSS não capturam o preço.
        """
        prices: Dict[str, float] = {}
        soup = BeautifulSoup(html, "html.parser")
        for script in soup.find_all("script", {"type": "application/ld+json"}):
            try:
                raw = (script.string or "").strip()
                if not raw:
                    continue
                data = json.loads(raw)
                # Pode ser um único objeto ou uma lista
                entries = data if isinstance(data, list) else [data]
                for entry in entries:
                    # ItemList → percorre os itemListElement
                    if entry.get("@type") == "ItemList":
                        entries.extend(entry.get("itemListElement") or [])
                        continue
                    if entry.get("@type") != "Product":
                        # Tenta "item" (BreadcrumbList ou ListItem wrapping Product)
                        inner = entry.get("item") or {}
                        if inner.get("@type") == "Product":
                            entry = inner
                        else:
                            continue
                    name = entry.get("name", "")
                    offers = entry.get("offers") or {}
                    if isinstance(offers, list):
                        offers = offers[0] if offers else {}
                    price_raw = (
                        offers.get("price")
                        or offers.get("lowPrice")
                        or offers.get("highPrice")
                    )
                    if name and price_raw is not None:
                        try:
                            prices[name.lower().strip()] = float(price_raw)
                        except (ValueError, TypeError):
                            pass
            except Exception:
                pass
        return prices

    def _extract_jsonld_products(
        self,
        html: str,
        dealer: str,
        keyword_category_map: dict,
        page: int,
        base_position: int,
    ) -> List[Dict[str, Any]]:
        """
        Extrai produtos diretamente de JSON-LD (schema.org/Product ou ItemList).
        Usado como fonte primária quando prefer_jsonld=True no config do dealer.
        
        Args:
            html: HTML da página
            dealer: nome do dealer
            keyword_category_map: mapa de keywords para categoria
            page: número da página atual
            base_position: posição base para cálculo de posição geral
            
        Returns:
            Lista de registros extraídos do JSON-LD
        """
        records: List[Dict[str, Any]] = []
        soup = BeautifulSoup(html, "html.parser")
        seen_titles: Set[str] = set()
        org_ctr = 0
        # Diagnóstico: contadores de funil JSON-LD pra identificar onde produtos somem
        diag_scripts = 0
        diag_entries_seen = 0
        diag_rejected_junk = 0
        diag_rejected_not_rac = 0
        diag_dup_titles = 0

        for script in soup.find_all("script", {"type": "application/ld+json"}):
            diag_scripts += 1
            try:
                raw = (script.string or "").strip()
                if not raw:
                    continue
                data = json.loads(raw)
                
                # Normaliza para lista de entradas
                entries = data if isinstance(data, list) else [data]
                processed_entries = []
                
                for entry in entries:
                    # ItemList → expande itemListElement
                    if entry.get("@type") == "ItemList":
                        item_list = entry.get("itemListElement") or []
                        for item in item_list:
                            # Pode ser ListItem com "item" ou Product direto
                            inner = item.get("item") if isinstance(item, dict) else item
                            if inner:
                                processed_entries.append(inner)
                        continue
                    
                    # ListItem wrapper
                    if isinstance(entry, dict) and entry.get("item"):
                        processed_entries.append(entry["item"])
                        continue
                    
                    processed_entries.append(entry)
                
                for entry in processed_entries:
                    if not isinstance(entry, dict):
                        continue
                        
                    entry_type = entry.get("@type", "")
                    
                    # Aceita Product ou ItemListElement
                    if entry_type not in ("Product", "ListItem", "Offer"):
                        # Tenta encontrar Product aninhado
                        inner = entry.get("item") or entry.get("product") or {}
                        if isinstance(inner, dict) and inner.get("@type") == "Product":
                            entry = inner
                        elif entry_type and entry_type not in ("Product", "ListItem", "Offer"):
                            continue
                    
                    name = entry.get("name", "")
                    if not name or DealerScraper._is_junk_title(name):
                        diag_rejected_junk += 1
                        continue
                    diag_entries_seen += 1

                    # Valida título como produto real
                    if not DealerScraper._is_valid_product_title(name):
                        diag_rejected_not_rac += 1
                        continue

                    # Dedup por título
                    name_key = DealerScraper._safe_lower(name).strip()
                    if name_key in seen_titles:
                        diag_dup_titles += 1
                        continue
                    seen_titles.add(name_key)
                    
                    # Extrai preço
                    # Extrai preço — passa float direto para evitar o bug "R$ 1829.0" → 18290
                    # (parse_price_brazil trata o ponto de "1829.0" como separador de milhar)
                    price_float_direct: Optional[float] = None
                    offers = entry.get("offers") or {}
                    if isinstance(offers, list):
                        offers = offers[0] if offers else {}
                    if isinstance(offers, dict):
                        price_val = (
                            offers.get("price")
                            or offers.get("lowPrice")
                            or offers.get("highPrice")
                        )
                        if price_val is not None:
                            try:
                                price_float_direct = float(price_val)
                            except (ValueError, TypeError):
                                pass
                    
                    # Corrige marca concatenada
                    name = DealerScraper._fix_brand_concat(name)

                    # URL do produto — campo padrão schema.org/Product
                    url_produto = entry.get("url") or entry.get("@id")
                    if isinstance(offers, dict) and not url_produto:
                        url_produto = offers.get("url")
                    if isinstance(url_produto, str):
                        url_produto = url_produto.strip() or None
                    else:
                        url_produto = None

                    org_ctr += 1
                    pos_general = base_position + org_ctr

                    records.append(self._build_record(
                        keyword=dealer,
                        keyword_category_map=keyword_category_map,
                        title=name,
                        position_general=pos_general,
                        position_organic=org_ctr,
                        position_sponsored=None,
                        price_float=price_float_direct,  # float direto — evita bug ×10
                        seller=dealer,
                        is_fulfillment=False,
                        rating=None,
                        review_count=None,
                        url_produto=url_produto,
                    ))
                    
            except Exception as exc:
                logger.debug(f"[{dealer}] Erro ao parsear JSON-LD: {exc}")
                continue

        # Funil de extração JSON-LD — em WARNING quando script existe mas zero produtos
        # (ajuda a diagnosticar Leveros, EngageEletro, Eletrozema)
        if diag_scripts > 0 and not records:
            logger.warning(
                f"[{dealer}] JSON-LD funil: {diag_scripts} scripts, "
                f"{diag_entries_seen} candidatos válidos, "
                f"rejeitados: junk={diag_rejected_junk} not_rac={diag_rejected_not_rac} dup={diag_dup_titles} "
                f"→ 0 produtos"
            )
        elif records:
            logger.debug(
                f"[{dealer}] JSON-LD funil: {diag_scripts} scripts → {len(records)} produtos "
                f"(rejeitados: junk={diag_rejected_junk} not_rac={diag_rejected_not_rac} dup={diag_dup_titles})"
            )

        return records

    # ------------------------------------------------------------------
    # Validação de resultados — alertas de qualidade antes do CSV
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_results(dealer: str, records: List[Dict[str, Any]]) -> None:
        """
        CORREÇÃO PROBLEMA #3 e #6: Emite warnings de qualidade dos dados.
        Detecta: sem preço, sem produto, duplicatas, marca concatenada.
        
        Validação adicional para Posição Patrocinada (PROBLEMA #3):
        - Verifica se campo está sempre vazio e alerta para possível falha de detecção
        """
        total = len(records)
        if total == 0:
            logger.error(f"[{dealer}] ALERTA: nenhum produto extraído!")
            return

        sem_preco   = sum(1 for r in records if not r.get("Preço (R$)"))
        sem_produto = sum(1 for r in records if not (r.get("Produto / SKU") or "").strip())
        
        # CORREÇÃO PROBLEMA #3: Valida campos de posição patrocinada
        pos_patrocinada_vazios = sum(
            1 for r in records 
            if r.get("Posição Patrocinada") is None or r.get("Posição Patrocinada") == ""
        )
        pct_patrocinada_vazio = 100 * pos_patrocinada_vazios / total

        chaves = [(r.get("Produto / SKU", "").lower(), r.get("Posição Orgânica")) for r in records]
        dupes  = total - len(set(chaves))

        from config import BRANDS
        concat_bugs = sum(
            1 for r in records
            if any(
                (r.get("Produto / SKU") or "").startswith(b)
                and len(r.get("Produto / SKU", "")) > len(b)
                and r["Produto / SKU"][len(b)].isupper()
                for b in BRANDS
            )
        )
        
        # Validação de avaliação (PROBLEMA #3)
        sem_avaliacao = sum(1 for r in records if not r.get("Avaliação"))
        sem_qtd_avaliacoes = sum(1 for r in records if not r.get("Qtd Avaliações"))

        pct_sem_preco = 100 * sem_preco / total
        logger.info(
            f"[{dealer}] Validação: {total} registros | "
            f"sem preço: {sem_preco} ({pct_sem_preco:.0f}%) | "
            f"sem produto: {sem_produto} | pos.patrocinada vazia: {pos_patrocinada_vazios} ({pct_patrocinada_vazio:.0f}%) | "
            f"dupes: {dupes} | concat brand: {concat_bugs}"
        )
        if pct_sem_preco > 20:
            logger.warning(f"[{dealer}] {pct_sem_preco:.0f}% dos produtos sem preço ({sem_preco}/{total})")
        if sem_produto > 0:
            logger.warning(f"[{dealer}] {sem_produto} linhas com Produto/SKU vazio")
        # Alerta se TODAS as posições patrocinadas estão vazias (possível falha de detecção)
        if pct_patrocinada_vazio == 100:
            logger.warning(f"[{dealer}] 100% das Posições Patrocinadas vazias — verificar seletores de anúncio")
        if dupes > 0:
            logger.warning(f"[{dealer}] {dupes} entradas duplicadas após dedup final")
        if concat_bugs > 0:
            logger.warning(f"[{dealer}] {concat_bugs} nomes com marca concatenada detectados")
        if sem_avaliacao > total * 0.7:
            logger.debug(f"[{dealer}] {sem_avaliacao} produtos sem Avaliação ({100*sem_avaliacao/total:.0f}%) — comum em dealers")
        if sem_qtd_avaliacoes > total * 0.7:
            logger.debug(f"[{dealer}] {sem_qtd_avaliacoes} produtos sem Qtd Avaliações — comum em dealers")

    # ------------------------------------------------------------------
    # Extração via VTEX __RUNTIME__ (JS state injection)
    # ------------------------------------------------------------------

    def _try_vtex_runtime(
        self,
        dealer: str,
        keyword_category_map: dict,
        page: int,
        page_offset: int,
    ) -> List[Dict[str, Any]]:
        """
        Tenta extrair produtos do objeto window.__RUNTIME__ ou window.__STATE__
        injetado pelo VTEX IO na página. Retorna lista vazia se não encontrado.
        
        CORREÇÃO: Adicionado suporte para window.__STATE__ (VTEX IO mais recente)
        que armazena produtos diretamente em chaves como "Product:sp-12345".
        """
        # 1. Tentar window.__RUNTIME__ (método original)
        try:
            runtime = self._page.evaluate("window.__RUNTIME__")
        except Exception:
            runtime = None

        if runtime:
            # Procura o queryData que contém os produtos
            query_data = (
                runtime.get("queryData")
                or runtime.get("initialState", {}).get("queryData")
            )
            if query_data:
                # queryData é um dict cujas chaves são strings de query hash
                products_raw = []
                for _key, val in query_data.items():
                    if not isinstance(val, dict):
                        continue
                    data = val.get("data") or {}
                    product_search = (
                        data.get("productSearch")
                        or data.get("search")
                        or data.get("searchResult")
                    )
                    if not product_search:
                        continue
                    products_raw = (
                        product_search.get("products")
                        or product_search.get("items")
                        or []
                    )
                    if products_raw:
                        break

                if products_raw:
                    return self._build_records_from_vtex_products(
                        products_raw, dealer, keyword_category_map, page_offset
                    )

        # 2. Tentar window.__STATE__ (VTEX IO mais recente)
        try:
            state = self._page.evaluate("window.__STATE__")
        except Exception:
            state = None
        
        if state and isinstance(state, dict):
            # Extrair todos os produtos do formato "Product:sp-XXXXX"
            products_raw = []
            for key, val in state.items():
                if key.startswith("Product:") and isinstance(val, dict):
                    products_raw.append(val)
            
            if products_raw:
                logger.info(
                    f"[{self.platform_name}] {len(products_raw)} itens via VTEX __STATE__"
                )
                return self._build_records_from_vtex_products(
                    products_raw, dealer, keyword_category_map, page_offset
                )

        return []

    # Origem do dealer corrente (scheme://host) — setada em search()
    _current_dealer_origin: str = ""

    def _absolutize_url(self, href: Optional[str]) -> Optional[str]:
        """Converte um href relativo em URL absoluta usando a origem do dealer."""
        if not href or not isinstance(href, str):
            return None
        href = href.strip()
        if not href:
            return None
        if href.startswith("http://") or href.startswith("https://"):
            return href
        if href.startswith("//"):
            return f"https:{href}"
        origin = self._current_dealer_origin or ""
        if href.startswith("/"):
            return f"{origin}{href}"
        return f"{origin}/{href}"

    @staticmethod
    def _extract_vtex_url(prod: Dict) -> Optional[str]:
        """Extrai a URL do PDP de um produto VTEX (link absoluto ou linkText)."""
        link = prod.get("link") or prod.get("url")
        if link and isinstance(link, str) and link.strip():
            return link.strip()
        link_text = prod.get("linkText") or prod.get("slug")
        if link_text and isinstance(link_text, str) and link_text.strip():
            return f"{link_text.strip('/')}/p"
        return None

    def _build_records_from_vtex_products(
        self,
        products_raw: List[Dict],
        dealer: str,
        keyword_category_map: dict,
        page_offset: int,
    ) -> List[Dict[str, Any]]:
        """
        Constrói registros a partir da lista bruta de produtos VTEX.
        Usado por _try_vtex_runtime para __RUNTIME__ e __STATE__.
        
        CORREÇÃO PROBLEMA #1: Implementa extração robusta de preços com múltiplos fallbacks
        para lidar com estruturas JSON diferentes entre dealers VTEX.
        """
        records = []
        org_ctr = spo_ctr = 0
        for idx, prod in enumerate(products_raw):
            sponsored = prod.get("advertisement") is not None

            if sponsored:
                spo_ctr += 1
                pos_organic, pos_sponsored = None, spo_ctr
            else:
                org_ctr += 1
                pos_organic, pos_sponsored = org_ctr, None

            # Título — CORREÇÃO: garantir que não seja None
            title = prod.get("productName") or prod.get("name") or ""
            if not title or not isinstance(title, str):
                logger.debug(f"[{self.platform_name}] Produto sem título válido, pulando: {prod.get('id', 'SEM_ID')}")
                continue

            # Preço — CORREÇÃO: extrai com fallbacks múltiplos para diferentes estruturas VTEX
            price_float = self._extract_vtex_price(prod)

            # Pula produtos sem preço (não são válidos para coleta)
            if price_float is None or price_float <= 0:
                logger.debug(f"[{self.platform_name}] Produto sem preço válido: '{title[:60]}' (SKU: {prod.get('productId', 'N/A')})")
                continue

            # Seller (primeiro seller do primeiro item)
            seller_name = dealer
            items = prod.get("items") or []
            if items:
                sellers = items[0].get("sellers") or []
                if sellers:
                    seller_name = sellers[0].get("sellerName", dealer)

            records.append(self._build_record(
                keyword=dealer,
                keyword_category_map=keyword_category_map,
                title=title,
                position_general=page_offset + idx + 1,
                position_organic=pos_organic,
                position_sponsored=pos_sponsored,
                price_float=price_float,
                seller=seller_name,
                is_fulfillment=False,
                url_produto=self._absolutize_url(self._extract_vtex_url(prod)),
            ))

        # Log de produtos sem preço após dedup — CRÍTICO para debugging
        no_price_count = len(products_raw) - len(records)
        if no_price_count > 0:
            logger.warning(f"[{self.platform_name}] {no_price_count}/{len(products_raw)} registros sem preço após dedup")
        
        logger.info(
            f"[{self.platform_name}] {len(records)} itens via VTEX __STATE__/__RUNTIME__"
        )
        return records

    @staticmethod
    def _extract_vtex_price(prod: Dict) -> Optional[float]:
        """
        CORREÇÃO PROBLEMA #1: Extrai preço de produtos VTEX com múltiplos fallbacks.
        
        Dealers VTEX podem usar estruturas JSON diferentes para armazenar preços.
        Esta função tenta múltiplos caminhos até encontrar um preço válido.
        
        Args:
            prod: Dicionário do produto VTEX
        
        Returns:
            float do preço ou None se não encontrado
        """
        items = prod.get("items") or []
        
        # Estratégias de extração em ordem de prioridade
        price_fields = [
            # Caminho padrão VTEX: items[].sellers[].commercialOffer.Price
            lambda item, seller: seller.get("commercialOffer", {}).get("Price"),
            # Fallback: ListPrice
            lambda item, seller: seller.get("commercialOffer", {}).get("ListPrice"),
            # Fallback: spotPrice
            lambda item, seller: seller.get("commercialOffer", {}).get("spotPrice"),
            # Fallback: teasers (promoções)
            lambda item, seller: seller.get("commercialOffer", {}).get("teasers", [{}])[0].get("price") if seller.get("commercialOffer", {}).get("teasers") else None,
        ]
        
        lowest_price = None
        
        for item in items:
            sellers = item.get("sellers") or []
            for seller in sellers:
                for field_extractor in price_fields:
                    try:
                        price_value = field_extractor(item, seller)
                        if price_value is not None and isinstance(price_value, (int, float)) and price_value > 0:
                            if lowest_price is None or price_value < lowest_price:
                                lowest_price = float(price_value)
                    except (KeyError, TypeError, IndexError, AttributeError):
                        continue
        
        # Fallback adicional: buscar qualquer campo com "price" no nome em commercialOffer
        if lowest_price is None:
            for item in items:
                sellers = item.get("sellers") or []
                for seller in sellers:
                    offer = seller.get("commercialOffer") or {}
                    for key, value in offer.items():
                        if "price" in key.lower() and isinstance(value, (int, float)) and value > 0:
                            if lowest_price is None or value < lowest_price:
                                lowest_price = float(value)
                                logger.debug(f"[{self.platform_name}] Preço encontrado em campo alternativo: {key} = {value}")
        
        return lowest_price

    # ------------------------------------------------------------------
    # Parse DOM — cadeia de fallback
    # ------------------------------------------------------------------

    def _parse_results_dom(
        self,
        html: str,
        dealer: str,
        keyword_category_map: dict,
        page: int,
        base_position: int,
        item_selector: Optional[str] = None,
        item_selector_candidates: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")
        items, sel_used = self._detect_items(
            soup, item_selector, item_selector_candidates
        )

        logger.info(
            f"[{self.platform_name}] {len(items)} itens no DOM "
            f"(seletor: {sel_used})"
        )

        if not items:
            self._dump_debug_html(html, page, dealer)
            return []

        # Pré-carrega preços via JSON-LD (schema.org/Product)
        jsonld_prices = DealerScraper._extract_jsonld_prices(html)
        jsonld_price_list: List[float] = list(jsonld_prices.values())  # para fallback por índice
        if jsonld_prices:
            logger.info(
                f"[{self.platform_name}] JSON-LD: {len(jsonld_prices)} preços carregados"
            )

        records = []
        org_ctr = 0
        # Dedup por título dentro desta página — evita duplicatas de carrossel/galeria
        # (ex: Leveros exibe N imagens por produto, gerando N elementos idênticos no DOM)
        seen_titles_this_page: Set[str] = set()

        for item in items:
            # ── Título ────────────────────────────────────────────────
            title_el = DealerScraper._first_match(item, _SELECTORS["title_candidates"])
            # CORREÇÃO PROBLEMA #2: usa separator=' ' para evitar concatenação
            title = title_el.get_text(separator=' ', strip=True) if title_el else None

            # Fallback: img[alt]
            if not title or DealerScraper._is_junk_title(title):
                img = item.select_one("img[alt]")
                if img:
                    title = img.get("alt", "").strip() or None

            # Fallback: a[title]
            if not title or DealerScraper._is_junk_title(title):
                link = item.select_one("a[title]")
                if link:
                    title = link.get("title", "").strip() or None

            # Descarta itens de UI (botões, labels) sem título real
            if DealerScraper._is_junk_title(title):
                continue

            # CORREÇÃO PROBLEMA #5: Validação de produto — exige termos mínimos
            # para evitar falsos positivos (banners, promoções, UI)
            if not self._is_valid_product_title(title):
                logger.debug(f"[{self.platform_name}] Produto inválido (ruído): '{title[:60]}'")
                continue

            # Corrige "MarcaNome do produto" → "Nome do produto" (ArCerto bug)
            title = self._fix_brand_concat(title)

            # Dedup de carrossel/galeria: mesmo título já visto nesta página → skip
            # CORREÇÃO PROBLEMA #2: usar safe_lower para proteger contra None
            title_key = DealerScraper._safe_lower(title).strip()
            if title_key in seen_titles_this_page:
                continue
            seen_titles_this_page.add(title_key)

            org_ctr += 1
            pos_general = base_position + org_ctr

            # ── Preço: seletores CSS → JSON-LD word-match → fallback por índice ──
            price_raw = DealerScraper._extract_price_el(item)
            # JSON-LD prices are stored as Python floats (e.g. 1829.0).
            # Passing them as price_float bypasses parse_price_brazil entirely,
            # which would otherwise strip the dot in "1829.0" → 18290.0 (×10 bug).
            price_float_jsonld: Optional[float] = None

            if not price_raw and jsonld_prices:
                matched = DealerScraper._jsonld_match(title, jsonld_prices)
                if matched is not None:
                    price_float_jsonld = matched  # float direto — evita bug ×10

            # Fallback por índice: se o matching por nome falhou mas temos JSON-LD,
            # tenta atribuir preço pela posição (item_index) na lista de preços
            if not price_raw and price_float_jsonld is None and jsonld_price_list:
                item_index = len(records)
                matched_by_idx = DealerScraper._jsonld_match_by_index(
                    title, jsonld_prices, jsonld_price_list, item_index
                )
                if matched_by_idx is not None:
                    price_float_jsonld = matched_by_idx  # float direto — mesma correção
                    logger.debug(
                        f"[{self.platform_name}] Preço atribuído por índice [{item_index}]: "
                        f"'{title[:40]}' → R$ {matched_by_idx}"
                    )

            if not price_raw and price_float_jsonld is None:
                logger.debug(f"[{self.platform_name}] Sem preço CSS/JSON-LD: '{title[:50]}'")

            # ── Rating / reviews ──────────────────────────────────────
            rating_el = DealerScraper._first_match(item, _SELECTORS["rating_candidates"])
            review_el = DealerScraper._first_match(item, _SELECTORS["review_count_candidates"])

            # ── URL do produto ────────────────────────────────────────
            url_el = (
                item.select_one('a[href*="/p/"]')
                or item.select_one('a[href*="/produto"]')
                or item.select_one("a[href]")
            )
            url_produto = self._absolutize_url(url_el.get("href")) if url_el else None

            records.append(self._build_record(
                keyword=dealer,
                keyword_category_map=keyword_category_map,
                title=title,
                position_general=pos_general,
                position_organic=org_ctr,
                position_sponsored=None,
                price_raw=price_raw,
                price_float=price_float_jsonld,  # usado quando CSS não encontrou preço
                seller=dealer,
                is_fulfillment=False,
                rating=parse_rating(rating_el.get_text() if rating_el else None),
                review_count=parse_review_count(review_el.get_text() if review_el else None),
                url_produto=url_produto,
            ))

        # Fallback por índice (pós-loop): se os counts batem (±15%) e ainda há 
        # registros sem preço, atribui prices pela posição na lista JSON-LD.
        # Cobre casos onde nomes diferem muito (BTU "9.000" vs "9000", etc.)
        # OU quando o matching por nome falha mas a ordem dos produtos é consistente.
        no_price_idx = [i for i, r in enumerate(records) if not r.get("Preço (R$)")]
        if no_price_idx and jsonld_price_list:
            ratio = len(records) / len(jsonld_price_list)
            if 0.85 <= ratio <= 1.15:   # contagens similares (±15%)
                for i in no_price_idx:
                    if i < len(jsonld_price_list):
                        records[i]["Preço (R$)"] = jsonld_price_list[i]
                logger.info(
                    f"[{self.platform_name}] Fallback por índice (pós-loop): "
                    f"{len(no_price_idx)} preços atribuídos"
                )

        return records

    # ------------------------------------------------------------------
    # Detecção de bloqueios anti-bot
    # ------------------------------------------------------------------

    def _is_blocked_page(self, extra_indicators: Optional[List[str]] = None) -> Optional[str]:
        """
        Verifica se a página atual é um bloqueio anti-bot.

        Além dos padrões genéricos (Cloudflare, reCAPTCHA), verifica
        `extra_indicators` — lista de strings do config do dealer (ex: Frigelar,
        Carrefour) para detectar bloqueios/prompts específicos da plataforma.

        Returns:
            String com tipo de bloqueio ("cloudflare", "recaptcha", "custom") ou None.
        """
        try:
            title = self._page.title().lower()
        except Exception:
            title = ""

        # Cloudflare challenge ("Um momento…" / "Just a moment…")
        if "um momento" in title or "just a moment" in title or "checking your browser" in title:
            return "cloudflare"

        try:
            html_snippet = self._page.content()[:8000]
        except Exception:
            html_snippet = ""

        html_lower = html_snippet.lower()

        # reCAPTCHA
        if "recaptcha" in html_lower and "grecaptcha.render" in html_lower:
            return "recaptcha"
        if "challenge-platform" in html_snippet or "cf-challenge" in html_snippet:
            return "cloudflare"

        # Per-dealer custom block indicators (Frigelar CEP prompt, Carrefour WAF, etc.)
        if extra_indicators:
            for indicator in extra_indicators:
                if indicator.lower() in html_lower or indicator.lower() in title:
                    return f"custom:{indicator[:40]}"

        return None

    def _inject_cep(self, cep: str) -> bool:
        """
        Injeta CEP em sites que bloqueiam preços sem localização (ex: Frigelar / OCC).

        Estratégia:
          1. Procura input de CEP visível na página
          2. Preenche e submete (Enter ou botão)
          3. Aguarda reload/fetch dos preços

        Returns:
            True se o CEP foi injetado com sucesso, False caso contrário.
        """
        cep_clean = re.sub(r"\D", "", cep)
        cep_input_selectors = [
            'input[placeholder*="CEP" i]',
            'input[name*="cep" i]',
            'input[id*="cep" i]',
            'input[type="text"][maxlength="8"]',
            'input[type="text"][maxlength="9"]',
        ]
        try:
            for sel in cep_input_selectors:
                try:
                    el = self._page.wait_for_selector(sel, timeout=3_000)
                    if el:
                        el.fill(cep_clean)
                        el.press("Enter")
                        self._random_delay(min_s=2.0, max_s=4.0)
                        self._wait_for_prices()
                        logger.info(f"[{self.platform_name}] CEP {cep} injetado via '{sel}'")
                        return True
                except Exception:
                    continue
        except Exception as exc:
            logger.debug(f"[{self.platform_name}] _inject_cep falhou: {exc}")
        return False

    # ------------------------------------------------------------------
    # CORREÇÃO PROBLEMA #1: Detecção de páginas de erro (404, indisponível)
    # ------------------------------------------------------------------

    @staticmethod
    def _is_error_page(html: str, dealer: str) -> bool:
        """
        CORREÇÃO PROBLEMA #1: Detecta se o HTML contém mensagens de erro
        ao invés de produtos válidos.
        
        ATENÇÃO: Não usar "404" isolado como critério — muitos sites VTEX/e-commerce
        exibem "404" em rodapés/menus mesmo em páginas válidas.
        
        Strings detectadas (apenas em contexto explícito de erro):
          - Título/headings com "Página não encontrada"
          - "Indisponível" em contexto de categoria/produto
          - "Oops!", "Not Found" em headings principais
          - Mensagens específicas por dealer
        
        Retorna True se for página de erro, False caso contrário.
        """
        html_lower = html.lower()
        soup = BeautifulSoup(html, "html.parser")
        
        # Extrair título da página e headings principais (h1, h2)
        page_title = soup.title.get_text(strip=True).lower() if soup.title else ""
        headings = []
        for tag in soup.find_all(["h1", "h2"]):
            text = tag.get_text(strip=True).lower()
            if text:
                headings.append(text)
        headings_text = " ".join(headings)
        
        # Contextos críticos onde erro é mais provável
        critical_contexts = [page_title, headings_text]
        
        # Strings de erro genéricas — apenas em títulos/headings (contexto crítico)
        error_strings_critical = [
            "página não encontrada",
            "pagina não encontrada",  # sem acento
            "page not found",
            "not found",
            "indisponível",
            "indisponivel",  # sem acento
            "página ausente",
            "link está incorreto",
            "produto indisponível",
            "categoria indisponível",
            "acesso negado",
            "access denied",
        ]
        
        for ctx in critical_contexts:
            for err in error_strings_critical:
                if err in ctx:
                    logger.warning(
                        f"[{dealer}] Erro detectado no título/heading: '{err}' em '{ctx[:80]}'"
                    )
                    return True
        
        # "Oops!" é menos específico — verificar apenas se estiver sozinho no h1
        if "oops!" in headings_text:
            logger.warning(f"[{dealer}] Erro detectado: 'oops!' no heading")
            return True
        
        # Heurística adicional: página muito curta (<500 chars) sem "product" ou "item"
        if len(html) < 500:
            if "product" not in html_lower and "item" not in html_lower:
                logger.warning(f"[{dealer}] Página muito curta ({len(html)} chars) — possível erro")
                return True
        
        return False

    # ------------------------------------------------------------------
    # Detecção de fim de catálogo
    # ------------------------------------------------------------------

    def _has_next_page(self, soup: BeautifulSoup) -> bool:
        """
        Verifica se existe botão/link de próxima página ativo.
        Retorna True se ainda há mais páginas.
        """
        for sel in _SELECTORS["next_page_candidates"]:
            el = soup.select_one(sel)
            if el:
                return True
        return False

    # ------------------------------------------------------------------
    # Debug dump
    # ------------------------------------------------------------------

    def _dump_debug_html(self, html: str, page: int, dealer: str) -> None:
        try:
            log_dir = Path(LOGS_DIR)
            log_dir.mkdir(parents=True, exist_ok=True)
            safe_name = dealer[:30].replace(" ", "_")
            path = log_dir / f"dealer_debug_{safe_name}_p{page}.html"
            path.write_text(html, encoding="utf-8")
            logger.warning(
                f"[{self.platform_name}] 0 itens — HTML salvo para diagnóstico: {path}"
            )
        except Exception as e:
            logger.debug(f"[{self.platform_name}] Erro ao salvar debug: {e}")

    # ------------------------------------------------------------------
    # search() — interface principal compatível com BaseScraper
    # ------------------------------------------------------------------

    @retry(
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=8, max=30),
        reraise=True,
    )
    def search(
        self,
        keyword: str,
        keyword_category_map: dict,
        page_limit: int = 3,
    ) -> List[Dict[str, Any]]:
        """
        Scrapa o catálogo de um dealer.

        Args:
            keyword:              nome do dealer (chave de DEALER_CONFIGS)
            keyword_category_map: não usado; mantido por compatibilidade
            page_limit:           limite de páginas (sobrescrito por max_pages do dealer)

        Returns:
            Lista de registros no formato padrão _build_record.
        """
        dealer = keyword
        config = DEALER_CONFIGS.get(dealer)
        if not config:
            logger.error(
                f"[DealerScraper] Dealer '{dealer}' não encontrado em DEALER_CONFIGS"
            )
            return []

        if config.get("on_hold"):
            logger.warning(
                f"[DealerScraper] Dealer '{dealer}' está on hold — pulado na coleta"
            )
            return []

        # Atualiza platform_name dinamicamente para logs e registros
        self.platform_name = dealer
        self._current_dealer = dealer

        base_url   = config["url"]
        # Origem (scheme://host) do dealer — usada para absolutizar URLs de produto
        _parsed_base = urlparse(base_url)
        self._current_dealer_origin = f"{_parsed_base.scheme}://{_parsed_base.netloc}"
        pagination = config.get("pagination", "query")
        max_pages  = min(config.get("max_pages", 5), page_limit)

        all_records: List[Dict[str, Any]] = []
        # keyword_category_map para _build_record
        _cat_map = {"Dealers": [dealer]}
        infinite_scroll          = config.get("infinite_scroll", False)
        item_selector            = config.get("item_selector")
        item_selector_candidates = config.get("item_selector_candidates")
        name_selector            = config.get("name_selector")
        price_selector           = config.get("price_selector")
        prefer_jsonld            = config.get("prefer_jsonld", False)
        block_indicators         = config.get("block_indicators")        # per-dealer WAF/CEP strings
        requires_cep             = config.get("requires_cep", False)
        default_cep              = config.get("default_cep", "01310-100")
        wait_for_js              = config.get("wait_for_js", False)
        wait_timeout_ms          = config.get("wait_timeout", 10_000)
        _cep_injected            = False   # inject only once per dealer run

        for page in range(1, max_pages + 1):
            url = self._build_page_url(base_url, page, pagination)
            logger.info(f"[{self.platform_name}] Página {page}/{max_pages} → {url}")

            try:
                wait_until = "networkidle" if wait_for_js else "domcontentloaded"
                self._page.goto(url, wait_until=wait_until, timeout=wait_timeout_ms + 30_000)
                self._wait_for_network_idle()
                self._random_delay(min_s=3.0, max_s=7.0)

                # Detecta bloqueios anti-bot genéricos + indicadores per-dealer
                block_type = self._is_blocked_page(extra_indicators=block_indicators)

                # Sites que exigem CEP para liberar preços (ex: Frigelar OCC)
                if block_type and requires_cep and not _cep_injected:
                    logger.info(
                        f"[{self.platform_name}] Prompt de CEP detectado — "
                        f"injetando CEP {default_cep}"
                    )
                    _cep_injected = self._inject_cep(default_cep)
                    if _cep_injected:
                        # Re-verifica bloqueio após injeção
                        block_type = self._is_blocked_page(extra_indicators=block_indicators)

                if block_type:
                    logger.warning(
                        f"[{self.platform_name}] Bloqueio detectado: {block_type} "
                        f"(página {page}) — interrompendo coleta do dealer"
                    )
                    self._dump_debug_html(self._page.content(), page, dealer)
                    break

                # Infinite scroll: carrega todos os itens antes de extrair
                if infinite_scroll:
                    self._scroll_to_load_all(max_scrolls=12)
                else:
                    self._human_scroll(steps=8, step_px=300)

                # Aguarda preços carregarem (fetch separado em VTEX/SPAs)
                self._wait_for_prices()
                self._random_delay(min_s=1.0, max_s=2.5)

                # captura screenshot da página de catálogo do dealer
                self._last_screenshot_busca = self.capture_screenshot(
                    identifier=f"{dealer}_p{page}", tipo="busca"
                )

                # base_position = quantos itens já coletamos (posição contínua)
                base_position = len(all_records)

                # 1. Tenta VTEX __RUNTIME__
                vtex_records = self._try_vtex_runtime(
                    dealer, _cat_map, page, base_position
                )
                if vtex_records:
                    all_records.extend(vtex_records)
                else:
                    # CORREÇÃO PROBLEMA #1: Validação de HTTP/Conteúdo antes de parsear
                    html = self._page.content()
                    
                    # Detecta páginas de erro 404 ou mensagens de fallback
                    if self._is_error_page(html, dealer):
                        logger.warning(
                            f"[{self.platform_name}] Página {page} contém erro (404/indisponível) — "
                            "skipando extração"
                        )
                        break
                    
                    # 2. Parse JSON-LD como fonte primária se prefer_jsonld=True
                    if prefer_jsonld:
                        jsonld_records = self._extract_jsonld_products(
                            html, dealer, _cat_map, page, base_position
                        )
                        if jsonld_records:
                            logger.info(
                                f"[{self.platform_name}] JSON-LD: {len(jsonld_records)} produtos extraídos"
                            )
                            all_records.extend(jsonld_records)
                        else:
                            logger.debug(
                                f"[{self.platform_name}] JSON-LD não retornou produtos — fallback para DOM"
                            )
                            dom_records = self._parse_results_dom(
                                html, dealer, _cat_map, page,
                                base_position=base_position,
                                item_selector=item_selector,
                                item_selector_candidates=item_selector_candidates,
                            )
                            all_records.extend(dom_records)
                    else:
                        # 3. Parse DOM (fallback padrão)
                        dom_records = self._parse_results_dom(
                            html, dealer, _cat_map, page,
                            base_position=base_position,
                            item_selector=item_selector,
                            item_selector_candidates=item_selector_candidates,
                        )
                        all_records.extend(dom_records)

                    if not all_records or (prefer_jsonld and not jsonld_records and not dom_records) or (not prefer_jsonld and not dom_records):
                        logger.warning(
                            f"[{self.platform_name}] 0 itens na página {page} — "
                            "possível bloqueio ou fim do catálogo."
                        )
                        break

                # Sites com infinite scroll expõem tudo em página única
                if infinite_scroll:
                    break

                # Verifica se há próxima página
                soup = BeautifulSoup(self._page.content(), "html.parser")
                if not self._has_next_page(soup) and page < max_pages:
                    logger.info(
                        f"[{self.platform_name}] Sem próxima página detectada — "
                        f"encerrando em página {page}"
                    )
                    break

                if page < max_pages:
                    self._random_delay(min_s=2.5, max_s=6.0)

            except Exception as exc:
                logger.error(
                    f"[{self.platform_name}] Erro na página {page}: {exc}"
                )
                raise

        # Deduplicação defensiva final — remove residuais entre páginas
        all_records = self._deduplicate(all_records)

        # Validação de qualidade — loga alertas antes de entregar ao CSV
        self._validate_results(dealer, all_records)

        self._log_search_result(dealer, len(all_records))
        return all_records
