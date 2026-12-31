"""
Pausa de dealers cronicamente zerados — tempo de coleta gasto onde há dado.

Por que existe
--------------
Entre 08 e 15/12/2026, 19 dos 33 dealers ativos voltaram **zerados em todos os
turnos** (21 de 21 no livro-razão), e a varredura deles segue custando página,
rolagem e espera três vezes ao dia, numa coleta que já passava da fronteira do
turno. Desligá-los em `DEALER_CONFIGS` (``on_hold``) resolveria o tempo, mas
ninguém perceberia quando o site voltasse a responder.

A regra: depois de ``LIMITE_ZEROS`` tentativas seguidas sem linha, o dealer
passa a ser tentado **uma vez por dia** (no primeiro turno que rodar) em vez de
três. A primeira tentativa com dado zera a contagem.

**Dealer com dado também é coletado uma vez por dia** (31/12/2026, decisão do
mantenedor): a vitrine de loja própria não tem disputa de buy box, e o bloco
custava ~25 min por turno. O primeiro turno do dia coleta; os seguintes só
tentam quem ainda não trouxe linha hoje. Assim, manhã perdida com o PC desligado
é recuperada à tarde, sem agenda própria.

O estado mora em ``data/dealer_health.json``, só na máquina que coleta. Vale
apenas em run agendado (``RAC_JOB_ID``): `python main.py --platforms dealers` na
mão tenta sempre todos. ``RAC_DEALER_PAUSA=0`` desliga.
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

from loguru import logger

#: Tentativas seguidas sem linha até a pausa (6 = dois dias de três turnos: um
#: bloqueio passageiro de um dia não pausa ninguém).
LIMITE_ZEROS = 6

ARQUIVO = Path(__file__).resolve().parent.parent / "data" / "dealer_health.json"

Estado = Dict[str, Dict[str, Any]]


def pausa_ligada() -> bool:
    """True em run agendado, salvo ``RAC_DEALER_PAUSA=0``."""
    desligada = os.getenv("RAC_DEALER_PAUSA", "1").strip().lower() in (
        "0", "false", "no", "nao", "off",
    )
    return bool(os.getenv("RAC_JOB_ID", "").strip()) and not desligada


def carregar(arquivo: Path = ARQUIVO) -> Estado:
    """Lê o estado; arquivo ausente ou corrompido vale como vazio (tenta todos)."""
    try:
        bruto = json.loads(arquivo.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning(f"[Dealers] {arquivo} ilegível ({exc}) — tentando todos.")
        return {}
    if not isinstance(bruto, dict):
        return {}
    return {
        nome: reg for nome, reg in bruto.items()
        if isinstance(reg, dict) and isinstance(reg.get("zeros"), int)
    }


def salvar(estado: Estado, arquivo: Path = ARQUIVO) -> None:
    """Grava o estado. Falha de disco vira aviso: nunca derruba a coleta."""
    try:
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        # Grava ao lado e troca: queda de energia no meio não zera a contagem.
        temporario = arquivo.with_suffix(".tmp")
        temporario.write_text(
            json.dumps(estado, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(temporario, arquivo)
    except OSError as exc:
        logger.warning(f"[Dealers] Não gravei {arquivo}: {exc}")


def separar(
    dealers: Iterable[str], estado: Estado, dia: date
) -> Tuple[List[str], List[str]]:
    """Divide os dealers entre os que rodam agora e os pulados neste turno.

    Pula quem, HOJE, já trouxe dado ou é crônico e já foi tentado.

    Args:
        dealers: Dealers ativos, na ordem de coleta.
        estado: Estado de :func:`carregar`.
        dia: Dia da coleta.

    Returns:
        (a tentar, pulados), ambos na ordem recebida.
    """
    tentar: List[str] = []
    pausados: List[str] = []
    for nome in dealers:
        reg = estado.get(nome, {})
        tentado_hoje = reg.get("ultima_tentativa") == dia.isoformat()
        zeros = reg.get("zeros", 0)
        if tentado_hoje and (zeros == 0 or zeros >= LIMITE_ZEROS):
            pausados.append(nome)
        else:
            tentar.append(nome)
    return tentar, pausados


def registrar(
    estado: Estado, tentados: Iterable[str], com_dado: Iterable[str], dia: date
) -> Estado:
    """Novo estado depois de um run (não altera o recebido).

    Se NENHUM dealer tentado trouxe dado, a causa provável é a máquina (rede,
    browser), não os sites: nada muda, nem a data da tentativa — a única do dia
    não pode ser gasta numa pane, e o turno seguinte tenta todos de novo.
    """
    tentados = list(tentados)
    vivos = set(com_dado)
    if not vivos.intersection(tentados):
        return dict(estado)
    novo = dict(estado)
    for nome in tentados:
        zeros = 0 if nome in vivos else estado.get(nome, {}).get("zeros", 0) + 1
        novo[nome] = {"zeros": zeros, "ultima_tentativa": dia.isoformat()}
    return novo
