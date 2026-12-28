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

#: O fato vem junto: se só ele falhou no PC, a poda em dia esconderia o atraso.
JOBS = ("local_seller_fact", "local_tier_migration")


def poda_atrasada(batidas: Iterable[Mapping[str, object]], hoje: date) -> bool:
    """True se o fato ou a poda não tem SUCCESS de ontem ou de hoje.

    ``data_ref`` é o dia do relógio na hora da poda: ~23:40 do próprio turno da
    noite ou ~00:40 do dia seguinte. As duas contam como em dia.
    """
    ontem = (hoje - timedelta(days=1)).isoformat()
    em_dia = {
        b.get("job_id") for b in batidas
        if b.get("status") == "SUCCESS" and str(b.get("data_ref"))[:10] >= ontem
    }
    return not em_dia.issuperset(JOBS)


def main() -> int:
    from utils.heartbeat import batidas_periodo
    from utils.text import now_brt

    hoje = now_brt().date()
    batidas = batidas_periodo(
        hoje - timedelta(days=7), hoje, list(JOBS), exigir_tabela=True
    )
    atrasada = poda_atrasada(batidas, hoje)
    for job in JOBS:
        ultima = max(
            (str(b["data_ref"]) for b in batidas
             if b["job_id"] == job and b["status"] == "SUCCESS"),
            default="nenhum em 7 dias",
        )
        print(f"Último SUCCESS de {job}: {ultima}")
    print("ATRASADA" if atrasada else "em dia")
    saida = os.getenv("GITHUB_OUTPUT")
    if saida:
        with open(saida, "a", encoding="utf-8") as fh:
            fh.write(f"atrasada={'true' if atrasada else 'false'}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
