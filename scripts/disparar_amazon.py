#!/usr/bin/env python3
"""
scripts/disparar_amazon.py — Dispara a coleta Amazon do Actions NA HORA do turno.

O cron do GitHub Actions é best effort: entre 08 e 28/12/2026 a "Abertura"
(08:07 BRT) da Amazon começou de 4,7h a 21,4h atrasada. O turno e o dia são
cravados, mas a buy box gravada como "Abertura" era a da noite. O
`workflow_dispatch` não passa pela fila do cron: o PC coletor o chama no início
de cada turno, e o cron fica de reserva (a guarda do workflow pula o turno que
já bateu SUCCESS).

Requer no `.env` do PC: ``RAC_GH_PAT`` — token *fine-grained* restrito a este
repositório, com permissão **Actions: Read and write** e nada mais. Sem ele o
script só avisa e sai 0: a Amazon continua vindo pelo cron, como antes.

Uso:
    python scripts/disparar_amazon.py manha|tarde|noite [--dry-run]
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from loguru import logger  # noqa: E402

WORKFLOW = "collect_amazon_sellers.yml"

#: slot do PC → (turno gravado, job no livro-razão)
SLOTS = {
    "manha": ("Abertura", "gh_amazon_abertura"),
    "tarde": ("Tarde", "gh_amazon_tarde"),
    "noite": ("Fechamento", "gh_amazon_fechamento"),
}


#: Teto do job no workflow (timeout-minutes: 180). STARTED mais velho que isso é
#: run que morreu sem fechar a batida.
MAX_EM_ANDAMENTO = timedelta(minutes=180)


def ja_em_andamento(batida: Optional[Dict[str, Any]], agora: datetime) -> bool:
    """True se o turno já rodou bem ou está rodando — disparar duplicaria.

    Args:
        batida: Última batida do job no dia, ou None.
        agora: Instante atual, com fuso.
    """
    if not batida:
        return False
    if batida.get("status") != "STARTED":
        return batida.get("status") == "SUCCESS"
    try:
        inicio = datetime.fromisoformat(str(batida["started_at"]).replace("Z", "+00:00"))
        return agora - inicio < MAX_EM_ANDAMENTO
    except (KeyError, TypeError, ValueError):
        return True


def _ultima_batida(job: str) -> Optional[Dict[str, Any]]:
    """Última batida de hoje; livro-razão fora do ar vale como "não rodou".

    Mesma escolha da guarda do workflow: uma coleta a mais é melhor que o turno
    entregue ao cron atrasado.
    """
    from utils.heartbeat import LivroRazaoIndisponivel, ultimas_batidas
    from utils.text import data_coleta

    try:
        return ultimas_batidas(data_coleta(), [job]).get(job)
    except LivroRazaoIndisponivel as exc:
        logger.warning(f"[Amazon] Livro-razão indisponível ({exc}) — disparo mesmo assim.")
        return None


def repo_do_remote(url: str) -> Optional[str]:
    """``owner/repo`` a partir da URL do remote ``origin``."""
    casou = re.search(r"[/:]([^/:]+/[^/]+?)(?:\.git)?/?$", url.strip())
    return casou.group(1) if casou else None


def main(argv: Optional[List[str]] = None) -> int:
    """Sempre 0: falha aqui não pode impedir a coleta do PC."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slot", choices=sorted(SLOTS))
    parser.add_argument("--dry-run", action="store_true", help="Não dispara.")
    args = parser.parse_args(argv)
    turno, job = SLOTS[args.slot]

    try:
        from dotenv import load_dotenv

        load_dotenv(_ROOT / ".env")
    except ImportError:
        pass

    if not (os.getenv("RAC_GH_PAT") or os.getenv("GH_PAT") or "").strip():
        logger.warning(
            "[Amazon] RAC_GH_PAT ausente no .env — a Amazon segue só pelo cron do "
            "Actions, que atrasa horas (docs/RETORNO_PC_COLETOR.md)."
        )
        return 0

    try:
        from scripts.pipeline_heal import _dispatch_workflow

        if ja_em_andamento(_ultima_batida(job), datetime.now(timezone.utc)):
            logger.info(f"[Amazon] {turno} já rodou ou está rodando — não disparo.")
            return 0
        if not os.getenv("GITHUB_REPOSITORY"):
            remote = subprocess.run(
                ["git", "remote", "get-url", "origin"],
                cwd=_ROOT, capture_output=True, text=True, timeout=15, check=True,
            ).stdout
            os.environ["GITHUB_REPOSITORY"] = repo_do_remote(remote) or ""
        if args.dry_run:
            logger.info(f"[Amazon] dry-run: dispararia {WORKFLOW} turno={turno}")
            return 0
        _dispatch_workflow(WORKFLOW, inputs={"turno": turno, "pages": "2"})
    except Exception as exc:
        logger.warning(f"[Amazon] Disparo não feito ({exc}) — o cron é a reserva.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
