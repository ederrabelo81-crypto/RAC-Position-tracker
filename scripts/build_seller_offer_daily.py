#!/usr/bin/env python3
"""
scripts/build_seller_offer_daily.py — Materializa o fato com sujeito seller.

Fase 1 do Track Position Seller (`docs/TRACK_POSITION_SELLER.md`). Chama a
função `refresh_seller_offer_daily(data)` no servidor: nenhuma linha de
`coletas` sai do banco, e a execução é idempotente por data.

Antes do fato, sincroniza as duas tabelas de referência que a SQL precisa e
cuja fonte de verdade é Python:

  * `plataforma_superficie` ← `utils.seller_surface.mapa_superficies()`
  * `seller_depara`         ← `utils.seller_names.SELLER_GROUPS`

Sem a segunda, Web Continental vira cinco sellers e o share mente sobre quem
lidera. Sem a primeira, loja própria entra no denominador de buy box e o
dealer aparece ganhando 100% de um campeonato que joga sozinho.

Uso:
    python scripts/build_seller_offer_daily.py                  # últimos 3 dias + os que faltam
    python scripts/build_seller_offer_daily.py --data 2026-09-03
    python scripts/build_seller_offer_daily.py --desde 2026-08-28
    python scripts/build_seller_offer_daily.py --so-sync        # só referências

Requer `SUPABASE_URL` e uma chave `service_role` em `SUPABASE_KEY`: a escrita
nestas tabelas é negada por ausência de policy (migração 016), então a chave
`anon` grava nada em silêncio — o mesmo modo de falha da migração 012.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date, timedelta
from typing import List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from loguru import logger  # noqa: E402

from utils.seller_names import SELLER_GROUPS, seller_key  # noqa: E402
from utils.seller_surface import mapa_superficies, validar_registro  # noqa: E402
from utils.text import now_brt  # noqa: E402


#: Id do job no livro-razão (utils/pipeline_registry.py). É o mesmo nos três
#: turnos: o supervisor cobra a última batida do dia.
JOB_ID = "local_seller_fact"


def _cliente():
    """Client do Supabase, exigindo chave de escrita.

    Carrega o `.env` da raiz antes de ler as variáveis: no PC coletor as
    credenciais moram lá (não no ambiente do Task Scheduler), então sem isto o
    build agendado morreria com "SUPABASE_KEY ausente" mesmo com o `.env` certo.
    """
    try:
        from dotenv import load_dotenv

        load_dotenv(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), ".env"))
    except ImportError:
        pass  # python-dotenv opcional — as variáveis podem vir do ambiente

    # Janela quente fora do Supabase (Set/2026): com RAC_DB_DSN definido, o
    # fato é materializado no Postgres novo. A função SQL
    # `refresh_seller_offer_daily` é chamada por .rpc() nos dois caminhos.
    from utils.db import DBError, get_client, resolve_backend_name

    if resolve_backend_name() == "postgres":
        try:
            return get_client("postgres")
        except DBError as exc:
            raise SystemExit(f"Falha ao conectar no Postgres: {exc}")

    from supabase import create_client

    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_KEY")
    if not url or not key:
        raise SystemExit(
            "Nenhuma credencial de banco. Defina RAC_DB_DSN (Postgres novo) "
            "ou SUPABASE_URL/SUPABASE_KEY."
        )
    return create_client(url, key)


def sincronizar_referencias(client) -> None:
    """Reescreve `plataforma_superficie` e `seller_depara` a partir do Python."""
    validar_registro()

    mapa = mapa_superficies()
    superficies = [{"plataforma": p, "superficie": s} for p, s in sorted(mapa.items())]
    client.table("plataforma_superficie").upsert(
        superficies, on_conflict="plataforma"
    ).execute()
    # Upsert não remove: plataforma tirada do Python continuaria classificada no
    # banco, e o fato seguiria usando a classificação velha sem ninguém ver.
    removidas = _apagar_ausentes(client, "plataforma_superficie", "plataforma", set(mapa))
    logger.success(
        f"[superfície] {len(superficies)} plataformas sincronizadas"
        + (f" · {removidas} removidas" if removidas else "")
    )

    # Uma linha por grafia observada, mais o próprio canônico — a chave é
    # normalizada, então grafias que só diferem em caixa/acento colapsam aqui
    # mesmo e não geram linha a mais.
    pares = {}
    for canonico, variantes in SELLER_GROUPS.items():
        for grafia in list(variantes) + [canonico]:
            chave = seller_key(grafia)
            if chave:
                pares[chave] = canonico
    depara = [{"variante_key": k, "canonical": v} for k, v in sorted(pares.items())]
    client.table("seller_depara").upsert(depara, on_conflict="variante_key").execute()
    removidas = _apagar_ausentes(client, "seller_depara", "variante_key", set(pares))
    logger.success(
        f"[de-para] {len(depara)} variantes de seller sincronizadas"
        + (f" · {removidas} removidas" if removidas else "")
    )


def _apagar_ausentes(client, tabela: str, chave: str, atuais: set) -> int:
    """Remove da tabela de referência as chaves que saíram do Python.

    Args:
        client: client do Supabase (precisa de chave de escrita).
        tabela: tabela de referência a limpar.
        chave: coluna de chave primária.
        atuais: conjunto de chaves que o Python ainda declara.

    Returns:
        Quantidade de linhas removidas.
    """
    existentes = {
        linha[chave]
        for linha in (client.table(tabela).select(chave).execute().data or [])
    }
    obsoletas = sorted(existentes - atuais)
    if obsoletas:
        client.table(tabela).delete().in_(chave, obsoletas).execute()
    return len(obsoletas)


def materializar(client, dia: date) -> int:
    """Roda a transformação para um dia, loga o que ela devolveu e devolve as ofertas."""
    resp = client.rpc("refresh_seller_offer_daily", {"p_data": dia.isoformat()}).execute()
    linha = (resp.data or [{}])[0] if isinstance(resp.data, list) else (resp.data or {})
    ofertas = linha.get("ofertas", 0)
    suspeitas = linha.get("suspeitas", 0)
    coberturas = linha.get("coberturas", 0)

    logger.success(
        f"[{dia}] {ofertas} ofertas · {coberturas} coberturas "
        f"· {suspeitas} com identidade suspeita"
    )
    if suspeitas:
        # WARNING, não INFO: chave colapsada é dado que NÃO entra em nenhum KPI,
        # e um volume grande aqui significa que o produto está enxergando menos
        # mercado do que parece. Silenciar isso é o modo de falha do §2.9.
        pct = 100.0 * suspeitas / ofertas if ofertas else 0.0
        logger.warning(
            f"[{dia}] {suspeitas} ofertas ({pct:.1f}%) com offer_key colapsada — "
            "fora de win rate e de share. Causa conhecida: canonical_url de "
            "rodapé no Google Shopping e em parte do Mercado Livre."
        )
    return ofertas


#: Dias para trás que a janela padrão re-materializa, além de hoje. Precisa
#: cobrir o ATRASO da coleta Amazon-only do Actions (buy box via PDP), que
#: chega horas depois dos turnos locais e às vezes só no dia seguinte: se a
#: janela fecha um dia antes de a Amazon daquele dia aterrissar, esse dia nunca
#: mais é reprocessado e a Amazon some do fato (e do KPI/ranking do seller_app).
#: Reprocessar os últimos 2 dias dá à Amazon tardia uma segunda e terceira
#: chance de ser dobrada — barato porque a materialização é idempotente por data.
_LOOKBACK_DIAS = 2


def _dias(args) -> List[date]:
    """Dias a materializar, sempre no fuso da COLETA (BRT), nunca no do host.

    O turno de Fechamento roda às 20:00 BRT, que é 23:00 UTC. Num host UTC,
    `date.today()` já virou o dia seguinte às 21:00 BRT — a janela padrão
    materializaria amanhã e pularia a data brasileira recém-fechada.

    A janela padrão cobre HOJE e os `_LOOKBACK_DIAS` dias anteriores: a coleta
    Amazon do Actions chega atrasada e um único par `[ontem, hoje]` fechava o
    dia antes de ela aterrissar, deixando a Amazon daquele dia fora do fato
    para sempre. Como a materialização é idempotente por data, reprocessar
    alguns dias a mais só custa tempo e recupera a Amazon tardia.
    """
    hoje = now_brt().date()
    if args.data:
        return [date.fromisoformat(args.data)]
    if args.desde:
        inicio = date.fromisoformat(args.desde)
        return [inicio + timedelta(days=i) for i in range((hoje - inicio).days + 1)]
    return [hoje - timedelta(days=i) for i in range(_LOOKBACK_DIAS, -1, -1)]


def _dia_extremo(client, tabela: str, recente: bool) -> Optional[date]:
    """Dia mais antigo (ou mais recente) com linha na tabela; None se vazia."""
    linhas = (
        client.table(tabela).select("data").order("data", desc=recente)
        .limit(1).execute().data
    )
    return date.fromisoformat(str(linhas[0]["data"])[:10]) if linhas else None


def _tem_coleta(client, dia: date) -> bool:
    """True se `coletas` ainda tem linha do dia.

    O dia mais antigo não basta: a poda segue adiante quando um dia falha, então
    pode restar um dia velho com buracos já podados depois dele.
    """
    return bool(
        client.table("coletas").select("data").eq("data", dia.isoformat())
        .limit(1).execute().data
    )


def ajustar_dias(
    dias: List[date],
    primeiro_coletas: Optional[date],
    ultimo_fato: Optional[date],
    janela_padrao: bool,
) -> List[date]:
    """Recupera dias que faltam no fato e protege os que já saíram de `coletas`.

    * **Recupera** (só na janela padrão): o PC coletor ficou desligado de 17 a
      28/12/2026 e a Amazon do Actions seguiu gravando em `coletas`. "Ontem e
      hoje" não alcançaria esses dias, e a poda da noite os apagaria do banco
      sem nunca terem virado fato. A janela recomeça no último dia
      materializado — inclusive, porque ele pode ter fechado sem a Amazon tardia.
    * **Protege** (sempre): `refresh_seller_offer_daily` apaga do fato o que não
      acha em `coletas`. Dia anterior ao mais antigo de `coletas` já foi podado;
      reprocessá-lo zeraria o histórico do lojista.

    Args:
        dias: Dias pedidos, em ordem crescente.
        primeiro_coletas: Dia mais antigo ainda em `coletas`.
        ultimo_fato: Dia mais recente em `seller_offer_daily`.
        janela_padrao: False quando o operador escolheu os dias.

    Returns:
        Dias a materializar, em ordem crescente (vazio se `coletas` está vazia).
    """
    if primeiro_coletas is None or not dias:
        return []
    if janela_padrao:
        inicio = min(dias[0], ultimo_fato or primeiro_coletas)
        dias = [inicio + timedelta(days=i) for i in range((dias[-1] - inicio).days + 1)]
    return [dia for dia in dias if dia >= primeiro_coletas]


def _executar(client, args) -> int:
    """Sincroniza referências, materializa os dias pedidos e devolve o total de ofertas."""
    sincronizar_referencias(client)
    if args.so_sync:
        return 0
    pedidos = _dias(args)
    padrao = not (args.data or args.desde)
    ultimo_fato = _dia_extremo(client, "seller_offer_daily", recente=True)
    dias = ajustar_dias(
        pedidos, _dia_extremo(client, "coletas", recente=False), ultimo_fato, padrao
    )
    dias = [d for d in dias if _tem_coleta(client, d)]
    # Do primeiro dia pedido OU do último fato: a lacuna antiga que a poda já levou
    # não volta, e isso precisa aparecer no log.
    inicio = min(pedidos[0], ultimo_fato or pedidos[0]) if padrao else pedidos[0]
    janela = [inicio + timedelta(days=i) for i in range((pedidos[-1] - inicio).days + 1)]
    ausentes = [d.isoformat() for d in janela if d not in dias]
    if ausentes:
        logger.warning(
            f"Dia(s) sem linha em `coletas`, fato não alterado: {', '.join(ausentes)}"
        )
    if len(dias) > len(pedidos):
        logger.info(f"Recuperando dias sem fato: {dias[0]} → {dias[-1]}")
    total = 0
    for dia in dias:
        total += materializar(client, dia)
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", help="Um dia (YYYY-MM-DD)")
    parser.add_argument("--desde", help="De um dia até hoje (YYYY-MM-DD)")
    parser.add_argument("--so-sync", action="store_true",
                        help="Só sincroniza as tabelas de referência")
    parser.add_argument(
        "--heartbeat", action="store_true",
        help="Bate ponto no livro-razão (job local_seller_fact) — usar no "
             "agendamento, para que a ausência do build vire alarme.")
    args = parser.parse_args()
    from utils.keep_awake import manter_acordado
    manter_acordado()

    client = _cliente()

    if not args.heartbeat:
        _executar(client, args)
        return

    # Com batida de ponto: STARTED na entrada, SUCCESS/PARTIAL/FAILED na saída.
    # PARTIAL (zero oferta) não é sucesso — é o modo de falha do §2.9, e o
    # supervisor precisa distinguir "materializou" de "rodou e não achou nada".
    from utils.heartbeat import batida

    with batida(JOB_ID) as ctx:
        ctx["rows"] = _executar(client, args)


if __name__ == "__main__":
    main()
