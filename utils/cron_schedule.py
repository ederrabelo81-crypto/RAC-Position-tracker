"""
Dia previsto (BRT) de um run agendado do GitHub Actions.

Por que existe
--------------
O cron do Actions é best effort. Em 07/12/2026 os turnos Tarde (17:00 UTC) e
Fechamento (23:00 UTC) da coleta Amazon dispararam 12,5h e 9h atrasados — já
em 08/12 no relógio. ``RAC_TURNO`` cravava o turno, mas a data saía do
relógio: o run gravou "Tarde de 08/12" com o mercado da noite de 07/12, o
07/12 ficou sem Tarde e a guarda de idempotência passaria a PULAR o Tarde
real de 08/12 (já havia um SUCCESS "de hoje").

A data certa é a da ocorrência do cron que AGENDOU o run: a última vez em que
``minuto hora`` (UTC) aconteceu até o instante atual, convertida para BRT.

Limite conhecido: um atraso de 24h ou mais aponta para a ocorrência mais
recente (o dia seguinte). Nunca observado — os piores atrasos foram ~13h.

Uso no workflow::

    python -m utils.cron_schedule "0 17 * * *"   # imprime AAAA-MM-DD
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

BRT = ZoneInfo("America/Sao_Paulo")


def dia_previsto_brt(cron: str, agora_utc: Optional[datetime] = None) -> date:
    """
    Dia BRT da última ocorrência diária de ``cron`` até ``agora_utc``.

    Args:
        cron: Expressão de 5 campos com minuto e hora fixos e os demais ``*``
            (``"0 17 * * *"``) — a forma de todo cron diário deste projeto.
        agora_utc: Instante de referência (aware ou naive-UTC). Ausente → agora.

    Returns:
        A data, no fuso de Brasília, em que aquele disparo estava previsto.

    Raises:
        ValueError: Cron que não é diário de minuto/hora fixos. Cálculo errado
            gravaria o dia errado com cara de certo — melhor falhar alto.
    """
    campos = cron.split()
    if len(campos) != 5 or campos[2:] != ["*", "*", "*"]:
        raise ValueError(f"cron não é diário de hora fixa: {cron!r}")
    try:
        minuto, hora = int(campos[0]), int(campos[1])
    except ValueError as exc:
        raise ValueError(f"cron com minuto/hora não fixos: {cron!r}") from exc
    if not (0 <= minuto <= 59 and 0 <= hora <= 23):
        raise ValueError(f"cron fora do intervalo: {cron!r}")

    if agora_utc is None:
        agora_utc = datetime.now(timezone.utc)
    elif agora_utc.tzinfo is None:
        agora_utc = agora_utc.replace(tzinfo=timezone.utc)
    agora_utc = agora_utc.astimezone(timezone.utc)

    previsto = agora_utc.replace(hour=hora, minute=minuto, second=0, microsecond=0)
    if previsto > agora_utc:
        previsto -= timedelta(days=1)
    return previsto.astimezone(BRT).date()


def main(argv: list[str]) -> int:
    """CLI: imprime o dia previsto do cron passado como único argumento."""
    if len(argv) != 1:
        print("uso: python -m utils.cron_schedule '<cron>'", file=sys.stderr)
        return 2
    print(dia_previsto_brt(argv[0]).isoformat())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
