"""Linha de comando da carga.

Exemplos::

    python -m etl --csv dados/pedidos_2026-09-14.csv
    python -m etl --csv dados/pedidos_2026-09-14.csv --de 2026-09-01 --ate 2026-09-07
    python -m etl --clientes dados/origem_clientes.db
"""
from __future__ import annotations

import argparse
import os
from datetime import datetime

from . import carga, destino


def _agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def construir_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="etl", description="ETL incremental em stdlib + SQLite")
    p.add_argument("--csv", help="extrato CSV de pedidos a carregar")
    p.add_argument("--clientes", help="banco de origem de clientes (SQLite)")
    p.add_argument("--destino", default=os.path.join("saidas", "dw.db"), help="armazem de destino")
    p.add_argument("--de", help="replay: inicio da janela (YYYY-MM-DD)")
    p.add_argument("--ate", help="replay: fim da janela (YYYY-MM-DD)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = construir_parser().parse_args(argv)
    if not args.csv and not args.clientes:
        construir_parser().error("informe --csv e/ou --clientes")
    if bool(args.de) != bool(args.ate):
        construir_parser().error("--de e --ate andam juntos")

    os.makedirs(os.path.dirname(args.destino) or ".", exist_ok=True)
    con = destino.conectar(args.destino)
    destino.criar_esquema(con)
    agora = _agora()

    relatorios = []
    if args.clientes:
        relatorios.append(carga.carregar_clientes(con, args.clientes, agora))
    if args.csv:
        relatorios.append(carga.carregar_pedidos(con, args.csv, agora, args.de, args.ate))

    for rel in relatorios:
        print(f"--- {rel.fonte} ({rel.modo}) ---")
        for linha in rel.como_linhas():
            print(linha)
    con.close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
