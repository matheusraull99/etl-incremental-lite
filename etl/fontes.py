"""Geradores das fontes ficticias, com seed fixa (mesmo dado toda vez).

Sao duas fontes, como na vida real:

* um **CSV de pedidos** que o sistema transacional despeja de tempos em tempos;
* um **banco de origem** (SQLite) com o cadastro de clientes.

As chatices classicas estao plantadas de proposito: chave duplicada dentro do
arquivo, campo obrigatorio nulo, valor impossivel de converter, cliente que
muda de cidade e -- o pior de todos -- registros alterados na fonte **sem que
o ``atualizado_em`` mude**.
"""
from __future__ import annotations

import csv
import os
import random
import sqlite3

SEED = 20261020

CABECALHO = ["pedido_id", "cliente_id", "data_pedido", "valor", "status", "atualizado_em"]

_CIDADES = [
    ("Campinas", "SP"), ("Sorocaba", "SP"), ("Curitiba", "PR"), ("Londrina", "PR"),
    ("Belo Horizonte", "MG"), ("Uberlandia", "MG"), ("Salvador", "BA"), ("Recife", "PE"),
    ("Porto Alegre", "RS"), ("Joinville", "SC"),
]
_NOMES = [
    "Aurora", "Bandeirante", "Cedro", "Delta", "Estrela", "Farol", "Guaruja", "Horizonte",
    "Ipe", "Jacaranda", "Kiron", "Lumine", "Marajo", "Nortec", "Oriente", "Paranapanema",
]
_SUFIXOS = ["Comercio", "Distribuidora", "Industria", "Servicos", "Logistica", "Atacado"]
_STATUS = ["novo", "separacao", "faturado", "enviado", "entregue"]

QTD_CLIENTES = 40
QTD_PEDIDOS_BASE = 900

# Chatices plantadas (ficam estaveis porque a seed e fixa).
PEDIDO_DUPLICADO = "PED-000411"
PEDIDO_CLIENTE_NULO = "PED-000117"
PEDIDO_VALOR_INVALIDO = "PED-000268"
PEDIDO_DATA_INVALIDA = "PED-000593"
PEDIDOS_MUDOS = ["PED-000042", "PED-000305"]  # mudam de status e NAO mexem no timestamp
CLIENTE_MUDA_CIDADE = "CLI-0007"
CLIENTE_MUDO = "CLI-0031"  # muda de nome e NAO mexe no timestamp


def _rng() -> random.Random:
    return random.Random(SEED)


def _dia(rng: random.Random, inicio: str, dias: int) -> str:
    from datetime import date

    d = date.fromisoformat(inicio).toordinal() + rng.randrange(dias)
    return date.fromordinal(d).isoformat()


def _pedidos_base() -> list[dict]:
    """Universo de pedidos da semana 1 (data de 2026-08-15 a 2026-09-07)."""
    rng = _rng()
    linhas = []
    for i in range(1, QTD_PEDIDOS_BASE + 1):
        data = _dia(rng, "2026-08-15", 24)
        linhas.append(
            {
                "pedido_id": f"PED-{i:06d}",
                "cliente_id": f"CLI-{rng.randrange(1, QTD_CLIENTES + 1):04d}",
                "data_pedido": data,
                "valor": f"{rng.uniform(120, 9800):.2f}".replace(".", ","),
                "status": rng.choice(_STATUS),
                "atualizado_em": f"{data} {rng.randrange(8, 19):02d}:{rng.randrange(60):02d}:00",
            }
        )
    return linhas


def _plantar_defeitos(linhas: list[dict]) -> list[dict]:
    """Insere os quatro defeitos classicos no lote."""
    por_id = {l["pedido_id"]: l for l in linhas}
    por_id[PEDIDO_CLIENTE_NULO]["cliente_id"] = ""
    por_id[PEDIDO_VALOR_INVALIDO]["valor"] = "R$ abc"
    por_id[PEDIDO_DATA_INVALIDA]["data_pedido"] = "2026-02-31"
    # Os pedidos que a fonte vai alterar "no mudo" precisam ser recentes: e assim
    # que se ve que a varredura por hash pegou o que o timestamp escondeu.
    for i, pid in enumerate(PEDIDOS_MUDOS):
        dia = f"2026-09-0{2 + i}"
        por_id[pid]["data_pedido"] = dia
        por_id[pid]["atualizado_em"] = f"{dia} 10:1{i}:00"
        por_id[pid]["status"] = "faturado"
    duplicada = dict(por_id[PEDIDO_DUPLICADO])
    duplicada["valor"] = "1000,00"
    saida = list(linhas)
    saida.insert(linhas.index(por_id[PEDIDO_DUPLICADO]) + 1, duplicada)
    return saida


def gerar_pedidos(destino_dir: str) -> tuple[str, str]:
    """Gera os dois extratos de pedidos e devolve os caminhos (semana 1, semana 2).

    O extrato da semana 2 traz: pedidos novos, alteracoes honestas (com
    ``atualizado_em`` novo) e alteracoes mudas (linha mudou, timestamp nao).
    """
    os.makedirs(destino_dir, exist_ok=True)
    rng = _rng()
    semana1 = _plantar_defeitos(_pedidos_base())

    semana2 = [dict(l) for l in semana1]
    por_id = {}
    for l in semana2:
        por_id.setdefault(l["pedido_id"], l)

    # 1) alteracoes honestas: status novo e timestamp novo.
    honestas = [f"PED-{n:06d}" for n in (77, 150, 231, 488, 640, 712, 803, 866)]
    for pid in honestas:
        l = por_id[pid]
        l["status"] = "entregue"
        l["atualizado_em"] = "2026-09-10 11:20:00"

    # 2) alteracoes mudas: o registro muda e o ``atualizado_em`` fica igual.
    for pid in PEDIDOS_MUDOS:
        por_id[pid]["status"] = "cancelado"

    # 3) pedidos novos da semana (2026-09-08 a 2026-09-14).
    for i in range(QTD_PEDIDOS_BASE + 1, QTD_PEDIDOS_BASE + 121):
        data = _dia(rng, "2026-09-08", 7)
        semana2.append(
            {
                "pedido_id": f"PED-{i:06d}",
                "cliente_id": f"CLI-{rng.randrange(1, QTD_CLIENTES + 1):04d}",
                "data_pedido": data,
                "valor": f"{rng.uniform(120, 9800):.2f}".replace(".", ","),
                "status": rng.choice(_STATUS),
                "atualizado_em": f"{data} {rng.randrange(8, 19):02d}:{rng.randrange(60):02d}:00",
            }
        )

    c1 = os.path.join(destino_dir, "pedidos_2026-09-07.csv")
    c2 = os.path.join(destino_dir, "pedidos_2026-09-14.csv")
    _escrever_csv(c1, semana1)
    _escrever_csv(c2, semana2)
    return c1, c2


def _escrever_csv(caminho: str, linhas: list[dict]) -> None:
    with open(caminho, "w", newline="", encoding="utf-8") as fp:
        w = csv.DictWriter(fp, fieldnames=CABECALHO, delimiter=";")
        w.writeheader()
        w.writerows(linhas)


def gerar_origem_clientes(caminho: str) -> str:
    """Cria o "banco de origem" de clientes no estado inicial."""
    if os.path.exists(caminho):
        os.remove(caminho)
    os.makedirs(os.path.dirname(caminho) or ".", exist_ok=True)
    rng = _rng()
    con = sqlite3.connect(caminho)
    con.execute(
        "CREATE TABLE clientes (cliente_id TEXT PRIMARY KEY, nome TEXT, cidade TEXT, "
        "uf TEXT, atualizado_em TEXT)"
    )
    for i in range(1, QTD_CLIENTES + 1):
        cidade, uf = _CIDADES[rng.randrange(len(_CIDADES))]
        nome = f"{_NOMES[rng.randrange(len(_NOMES))]} {_SUFIXOS[rng.randrange(len(_SUFIXOS))]}"
        con.execute(
            "INSERT INTO clientes VALUES (?, ?, ?, ?, ?)",
            (f"CLI-{i:04d}", nome, cidade, uf, "2026-08-01 09:00:00"),
        )
    con.commit()
    con.close()
    return caminho


def evoluir_origem_clientes(caminho: str) -> None:
    """Aplica as mudancas da semana 2 no cadastro de clientes.

    ``CLIENTE_MUDA_CIDADE`` muda de cidade avisando (timestamp novo);
    ``CLIENTE_MUDO`` muda de nome sem tocar no ``atualizado_em``.
    """
    con = sqlite3.connect(caminho)
    con.execute(
        "UPDATE clientes SET cidade = ?, uf = ?, atualizado_em = ? WHERE cliente_id = ?",
        ("Ribeirao Preto", "SP", "2026-09-09 14:05:00", CLIENTE_MUDA_CIDADE),
    )
    con.execute(
        "UPDATE clientes SET nome = ? WHERE cliente_id = ?",
        ("Kiron Distribuidora", CLIENTE_MUDO),
    )
    con.commit()
    con.close()


def preparar_tudo(dados_dir: str) -> dict:
    """Gera as duas fontes do zero e devolve os caminhos."""
    csv1, csv2 = gerar_pedidos(dados_dir)
    origem = gerar_origem_clientes(os.path.join(dados_dir, "origem_clientes.db"))
    return {"pedidos_semana1": csv1, "pedidos_semana2": csv2, "origem_clientes": origem}
