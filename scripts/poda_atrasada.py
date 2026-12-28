#!/usr/bin/env python3
"""
scripts/poda_atrasada.py — A poda do banco está atrasada?

Guarda do workflow `manutencao_banco.yml`: a poda (estágio D) só existia no PC
coletor. Com ele em manutenção de 17 a 28/12/2026, PriceTrack e Amazon seguiram
gravando do Actions e o banco foi a 640 MB, contra 500 MB da cota.

Escreve ``atrasada=true|false`` em ``$GITHUB_OUTPUT``. Se o livro-razão não puder
ser lido sai com erro: rodar a poda às cegas junto com a do PC não é opção.
"""
from __future__ import annotations

import os
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Iterable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

JOB = "local_tier_migration"


def poda_atrasada(batidas: Iterable[Mapping[str, object]], hoje: date) -> bool:
    """True se nenhuma poda SUCCESS é de ontem ou de hoje.

    ``data_ref`` é o dia do relógio na hora da poda: ~23:40 do próprio turno da
    noite ou ~00:40 do dia seguinte. As duas contam como em dia.
    """
    ontem = (hoje - timedelta(days=1)).isoformat()
    return not any(
        b.get("status") == "SUCCESS" and str(b.get("data_ref"))[:10] >= ontem
        for b in batidas
    )


def main() -> int:
    from utils.heartbeat import batidas_periodo
    from utils.text import now_brt

    hoje = now_brt().date()
    batidas = batidas_periodo(hoje - timedelta(days=7), hoje, [JOB])
    atrasada = poda_atrasada(batidas, hoje)
    ultima = max(
        (str(b["data_ref"]) for b in batidas if b["status"] == "SUCCESS"),
        default="nenhuma em 7 dias",
    )
    print(f"Última poda SUCCESS: {ultima} — {'ATRASADA' if atrasada else 'em dia'}")
    saida = os.getenv("GITHUB_OUTPUT")
    if saida:
        with open(saida, "a", encoding="utf-8") as fh:
            fh.write(f"atrasada={'true' if atrasada else 'false'}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
