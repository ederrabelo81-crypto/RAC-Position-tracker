"""
scripts/upload_csv.py — Envia um CSV de coleta para o Supabase.

Uso:
    python scripts/upload_csv.py output/rac_monitoramento_20260504_1037.csv
    python scripts/upload_csv.py output/*.csv          # vários arquivos
    python scripts/upload_csv.py arquivo.csv --dry-run # só valida, não envia
    python scripts/upload_csv.py arquivo.csv --run-id <uuid>  # run_id manual
    python scripts/upload_csv.py arquivo.csv --no-run-id      # import histórico (NULL)

O run_id padrão é gerado deterministicamente a partir do nome do arquivo,
então re-importar o mesmo CSV é sempre idempotente (duplicatas ignoradas).
"""

import argparse
import sys
from pathlib import Path

import pandas as pd
from loguru import logger

# Garante imports do projeto independente de onde o script é chamado
_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(_ROOT))

from utils.cli_args import expand_paths
from utils.supabase_client import upload_to_supabase, log_auditoria_run


def _derive_run_id(csv_path: Path) -> str:
    """run_id do CSV: o da coleta que o gerou, senão UUID5 do nome do arquivo.

    O `main.py` grava ``<csv>.run_id`` ao lado do CSV. Reusar esse id faz o
    reenvio (o "reforço" do .bat de coleta) cair na MESMA chave única e só
    completar o que faltou; derivar um id novo duplicava o turno inteiro —
    ver `utils/run_sidecar.py`.
    """
    from utils.run_sidecar import resolve_run_id

    run_id, origem = resolve_run_id(csv_path)
    logger.info(f"run_id ({origem}): {run_id}")
    return run_id


def _load_csv(csv_path: Path) -> list[dict]:
    """Lê o CSV e retorna lista de dicts no formato interno do bot."""
    try:
        df = pd.read_csv(csv_path, sep=";", encoding="utf-8-sig", dtype=str)
    except UnicodeDecodeError:
        df = pd.read_csv(csv_path, sep=";", encoding="latin-1", dtype=str)

    # Normaliza nome de coluna para compatibilidade com variantes históricas
    df.columns = [c.strip() for c in df.columns]
    col_aliases = {
        "Produto/SKU":   "Produto / SKU",
        "Seller":        "Seller / Vendedor",
        "Tipo":          "Tipo Plataforma",
        "Keyword":       "Keyword Buscada",
        "Categoria":     "Categoria Keyword",
        "Marca":         "Marca Monitorada",
        "Pos. Orgânica": "Posição Orgânica",
        "Pos. Patrocinada": "Posição Patrocinada",
        "Pos. Geral":    "Posição Geral",
        "Preço":         "Preço (R$)",
        "Fulfillment":   "Fulfillment?",
        "Qtd. Avaliações": "Qtd Avaliações",
        "Tag":           "Tag Destaque",
    }
    df.rename(columns=col_aliases, inplace=True)

    # `df.where(pd.notna(df), None)` NÃO substitui de forma confiável em
    # colunas object do pandas 2.x: célula vazia continua saindo como
    # float('nan'), que é TRUTHY e passa por checagens `if valor:` mundo
    # afora. Converter célula a célula é o que garante None de verdade.
    records = [
        {k: (None if v is None or v != v else v) for k, v in row.items()}
        for row in df.to_dict(orient="records")
    ]
    return records


def upload_csv(csv_path: Path, run_id: str | None, dry_run: bool) -> bool:
    """Carrega um CSV e envia para o Supabase. Retorna True em sucesso."""
    if not csv_path.exists():
        logger.error(f"Arquivo não encontrado: {csv_path}")
        return False

    logger.info(f"Lendo: {csv_path}")
    records = _load_csv(csv_path)
    logger.info(f"{len(records)} registros carregados do CSV.")

    if dry_run:
        logger.info(f"[DRY-RUN] Nenhum dado enviado. run_id seria: {run_id or 'NULL'}")
        return True

    ok = upload_to_supabase(records, run_id=run_id)

    if ok and run_id:
        log_auditoria_run(run_id, str(csv_path))

    return ok


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Envia CSV(s) de coleta para o Supabase."
    )
    parser.add_argument(
        "csv_files",
        nargs="+",
        metavar="CSV",
        help="Um ou mais arquivos CSV para enviar.",
    )
    parser.add_argument(
        "--run-id",
        metavar="UUID",
        help="run_id manual (UUID). Por padrão é derivado do nome do arquivo.",
    )
    parser.add_argument(
        "--no-run-id",
        action="store_true",
        help="Usa run_id=NULL (import histórico). Re-importar o mesmo CSV pode duplicar dados.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Valida e loga sem enviar dados ao Supabase.",
    )
    args = parser.parse_args()
    from utils.keep_awake import manter_acordado
    manter_acordado()

    # Curinga vindo do PowerShell/cmd chega literal (só o bash expande antes).
    paths, sem_match = expand_paths(args.csv_files)
    # Lista de pares, não dict por nome: um curinga pode casar arquivos
    # homônimos em diretórios diferentes, e aí um resultado sobrescreveria o
    # outro — uma falha sumiria do resumo e do código de saída.
    results: list[tuple[str, bool]] = []
    for padrao in sem_match:
        logger.error(f"Nenhum arquivo casou com o padrão: {padrao}")
        results.append((padrao, False))

    for csv_path in paths:
        if args.no_run_id:
            run_id = None
        elif args.run_id:
            run_id = args.run_id
        else:
            run_id = _derive_run_id(csv_path)

        ok = upload_csv(csv_path, run_id=run_id, dry_run=args.dry_run)
        results.append((str(csv_path), ok))

    # Resumo final (útil quando há múltiplos arquivos)
    if len(paths) > 1:
        ok_count = sum(1 for _, ok in results if ok)
        logger.info(f"\nResumo: {ok_count}/{len(paths)} arquivos enviados com sucesso.")
        for rotulo, ok in results:
            status = "✓" if ok else "✗"
            logger.info(f"  {status} {rotulo}")

    if not all(ok for _, ok in results):
        sys.exit(1)


if __name__ == "__main__":
    main()
