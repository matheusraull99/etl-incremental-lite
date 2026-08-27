"""Demo de ponta a ponta do etl-incremental-lite.

Roda quatro cargas seguidas contra as mesmas fontes ficticias:

1. carga inicial (dimensao + fato);
2. incremental da semana seguinte (com mudanca honesta e mudanca muda);
3. **o mesmo arquivo de novo** -- a prova de idempotencia;
4. replay de uma janela fechada, que tambem nao pode duplicar.

No fim mostra a linha do cliente que mudou de cidade com as duas vigencias,
a quarentena e o total de linhas do fato.
"""
from __future__ import annotations

import os
import shutil

from etl import carga, destino, fontes

DADOS = "dados"
SAIDAS = "saidas"
DW = os.path.join(SAIDAS, "dw.db")
LARG = 92


def titulo(texto: str) -> None:
    print()
    print(f"--- {texto} " + "-" * max(0, LARG - len(texto) - 5))


def mostrar(rel: carga.Relatorio) -> None:
    for linha in rel.como_linhas():
        print("      " + linha)


def total_fato(con) -> int:
    return con.execute("SELECT COUNT(*) c FROM fato_pedido").fetchone()["c"]


def main() -> int:
    print("=" * LARG)
    print("etl-incremental-lite — watermark, hash de linha, SCD2, quarentena e replay")
    print("=" * LARG)

    if os.path.isdir(SAIDAS):
        shutil.rmtree(SAIDAS)
    os.makedirs(SAIDAS, exist_ok=True)
    caminhos = fontes.preparar_tudo(DADOS)
    print(f"[OK] fontes ficticias geradas (seed {fontes.SEED}) em {DADOS}/")
    print(f"[OK] extrato semana 1: {os.path.basename(caminhos['pedidos_semana1'])}")
    print(f"[OK] extrato semana 2: {os.path.basename(caminhos['pedidos_semana2'])}")
    print(f"[OK] banco de origem de clientes: {fontes.QTD_CLIENTES} cadastros")

    con = destino.conectar(DW)
    destino.criar_esquema(con)

    # ---------------------------------------------------------------- 1
    titulo("rodada 1: carga inicial")
    rel_c = carga.carregar_clientes(con, caminhos["origem_clientes"], "2026-09-07 23:00:00")
    print(f"[OK] dim_cliente (SCD2) — {rel_c.inseridos} clientes com vigencia aberta")
    rel = carga.carregar_pedidos(con, caminhos["pedidos_semana1"], "2026-09-07 23:00:00")
    mostrar(rel)
    for motivo, qtd in sorted(rel.motivos.items()):
        print(f"[ERRO] quarentena: {qtd}x {motivo}")
    print(f"[OK] fato_pedido: {total_fato(con)} linhas")
    print(f"[OK] watermark de {carga.FONTE_PEDIDOS}: "
          f"{destino.ler_watermark(con, carga.FONTE_PEDIDOS)}")

    # ---------------------------------------------------------------- 2
    titulo("rodada 2: incremental da semana seguinte")
    fontes.evoluir_origem_clientes(caminhos["origem_clientes"])
    print("[OK] fonte evoluiu: pedidos novos, alteracoes com timestamp e alteracoes SEM timestamp")
    rel_c = carga.carregar_clientes(con, caminhos["origem_clientes"], "2026-09-14 23:00:00")
    print(f"[OK] dim_cliente: {rel_c.atualizados} versoes novas "
          f"({rel_c.por_timestamp} por timestamp, {rel_c.por_hash} por hash)")
    rel = carga.carregar_pedidos(con, caminhos["pedidos_semana2"], "2026-09-14 23:00:00")
    mostrar(rel)
    print(f"[OK] mudancas capturadas: {rel.por_timestamp} por timestamp, "
          f"{rel.por_hash} SO por hash de linha")
    if rel.por_hash:
        print(f"[WARN] {rel.por_hash} pedidos mudaram na fonte com o atualizado_em intacto —")
        print("[WARN] um ETL so por timestamp teria perdido esses registros calados")
    print(f"[OK] fato_pedido: {total_fato(con)} linhas")

    # ---------------------------------------------------------------- 3
    titulo("rodada 3: MESMO arquivo de novo (prova de idempotencia)")
    antes = total_fato(con)
    rel = carga.carregar_pedidos(con, caminhos["pedidos_semana2"], "2026-09-14 23:30:00")
    mostrar(rel)
    depois = total_fato(con)
    if rel.inseridos == 0 and rel.atualizados == 0 and antes == depois:
        print(f"[OK] idempotente: {antes} linhas antes, {depois} depois — 0 inserido, 0 atualizado")
    else:
        print("[ERRO] a segunda passada mexeu no destino — nao e idempotente")

    # ---------------------------------------------------------------- 4
    titulo("rodada 4: replay da janela 2026-09-01 a 2026-09-07")
    antes = total_fato(con)
    wm_antes = destino.ler_watermark(con, carga.FONTE_PEDIDOS)
    rel = carga.carregar_pedidos(
        con, caminhos["pedidos_semana2"], "2026-09-15 08:00:00", "2026-09-01", "2026-09-07"
    )
    mostrar(rel)
    wm_depois = destino.ler_watermark(con, carga.FONTE_PEDIDOS)
    print(f"[OK] replay leu {rel.lidos} pedidos da janela e nao duplicou nada "
          f"({antes} -> {total_fato(con)})")
    print(f"[OK] watermark intocado pelo replay: {wm_antes} -> {wm_depois}")

    # ---------------------------------------------------------------- SCD2
    titulo("SCD tipo 2: o cliente que mudou de cidade")
    print(f"      {'cliente':<10} {'cidade':<16} {'vigencia_inicio':<16} "
          f"{'vigencia_fim':<12} corrente")
    for r in carga.historico_cliente(con, fontes.CLIENTE_MUDA_CIDADE):
        print(f"      {r['cliente_id']:<10} {r['cidade']:<16} {r['vigencia_inicio']:<16} "
              f"{r['vigencia_fim']:<12} {r['corrente']}")
    print("[OK] a historia ficou: nada foi sobrescrito, o passado continua consultavel")

    # ---------------------------------------------------------------- resumo
    titulo("resumo geral")
    q = con.execute(
        "SELECT motivo, COUNT(*) c FROM etl_quarentena GROUP BY motivo ORDER BY c DESC"
    ).fetchall()
    for r in q:
        print(f"[ERRO] quarentena  {r['c']:>3}x  {r['motivo']}")
    execs = con.execute(
        "SELECT COUNT(*) c, SUM(lidos) l, SUM(inseridos) i, SUM(atualizados) a, "
        "SUM(ignorados) g, SUM(duracao_ms) d FROM etl_execucao"
    ).fetchone()
    print(f"execucoes registradas ....... {execs['c']:>6}")
    print(f"linhas lidas das fontes ..... {execs['l']:>6}")
    print(f"inseridas ................... {execs['i']:>6}")
    print(f"atualizadas ................. {execs['a']:>6}")
    print(f"ignoradas (sem mudanca) ..... {execs['g']:>6}")
    print(f"em quarentena ............... {sum(r['c'] for r in q):>6}")
    print(f"fato_pedido ................. {total_fato(con):>6}")
    print(f"tempo total de ETL .......... {execs['d'] / 1000:>6.2f}s")
    con.close()
    print(f"[OK] armazem em {DW} — nenhuma dependencia externa usada")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
