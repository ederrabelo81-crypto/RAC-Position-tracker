"""
Impede que o Windows suspenda o PC por inatividade durante a coleta.

Em 01/01/2027 o PC dormiu às 13:08, entre o CSV e o upload, e só acordou às
15:54: a tarde começou 2h atrasada e Mais Vendidos não rodou. CPU e disco não
contam como atividade para o Windows; o programa precisa avisar que trabalha
(`SetThreadExecutionState`).

Não segura suspensão pedida pela pessoa (fechar a tampa, botão de energia): isso
só muda nas opções de energia. Fora do Windows não faz nada.
"""

from __future__ import annotations

import atexit
import sys

from loguru import logger

_ES_SYSTEM_REQUIRED = 0x00000001
_ES_CONTINUOUS = 0x80000000


def _definir_estado(flags: int) -> bool:
    """Chama a API do Windows; False se ela recusar."""
    import ctypes

    funcao = ctypes.windll.kernel32.SetThreadExecutionState  # type: ignore[attr-defined]
    funcao.argtypes = [ctypes.c_uint]
    funcao.restype = ctypes.c_uint
    return bool(funcao(flags))


def _liberar() -> None:
    """Solta o pedido e zera o relógio de inatividade (folga até o próximo estágio)."""
    try:
        _definir_estado(_ES_SYSTEM_REQUIRED)
        _definir_estado(_ES_CONTINUOUS)
    except Exception:  # no encerramento não há o que fazer
        pass


def manter_acordado() -> bool:
    """
    Pede ao Windows para não suspender por inatividade até o processo terminar.

    Chame na thread principal. A tela pode apagar. Falha vira aviso: nunca
    derruba a coleta.

    Returns:
        True se o pedido foi aceito.
    """
    if sys.platform != "win32":
        return False
    try:
        aceito = _definir_estado(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
    except Exception as exc:
        logger.warning(f"[Energia] Não pedi ao Windows para ficar acordado: {exc}")
        return False
    if not aceito:
        logger.warning("[Energia] O Windows recusou o pedido para ficar acordado.")
        return False
    atexit.register(_liberar)
    return True
