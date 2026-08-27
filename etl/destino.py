"""Esquema do armazem de destino (SQLite) e helpers de conexao.

Tudo aqui e stdlib: o "data warehouse" e um arquivo .db, o que basta para
provar as ideias de carga incremental sem subir infraestrutura nenhuma.
"""
from __future__ import annotations

import sqlite3

ESQUEMA = """
PRAGMA journal_mode = WAL;

-- Fato: uma linha por pedido, chaveada pela chave de negocio.
CREATE TABLE IF NOT EXISTS fato_pedido (
    pedido_id           TEXT PRIMARY KEY,
    cliente_id          TEXT NOT NULL,
    data_pedido         TEXT NOT NULL,
    valor               REAL NOT NULL,
    status              TEXT NOT NULL,
    hash_linha          TEXT NOT NULL,
    atualizado_em_fonte TEXT NOT NULL,
    carregado_em        TEXT NOT NULL,
    atualizado_em       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_fato_pedido_data ON fato_pedido (data_pedido);

-- Dimensao SCD tipo 2: a historia do cliente fica preservada por vigencia.
CREATE TABLE IF NOT EXISTS dim_cliente (
    sk              INTEGER PRIMARY KEY AUTOINCREMENT,
    cliente_id      TEXT NOT NULL,
    nome            TEXT NOT NULL,
    cidade          TEXT NOT NULL,
    uf              TEXT NOT NULL,
    hash_atributos  TEXT NOT NULL,
    vigencia_inicio TEXT NOT NULL,
    vigencia_fim    TEXT NOT NULL,
    corrente        INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_dim_cliente_id ON dim_cliente (cliente_id, corrente);

-- Watermark por fonte: ate onde ja processamos, gravado na mesma transacao.
CREATE TABLE IF NOT EXISTS etl_watermark (
    fonte         TEXT PRIMARY KEY,
    valor         TEXT NOT NULL,
    atualizado_em TEXT NOT NULL
);

-- Quarentena: linha invalida nao derruba a carga, fica aqui com o motivo.
CREATE TABLE IF NOT EXISTS etl_quarentena (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    execucao_id  INTEGER NOT NULL,
    fonte        TEXT NOT NULL,
    chave        TEXT NOT NULL,
    motivo       TEXT NOT NULL,
    payload      TEXT NOT NULL,
    detectado_em TEXT NOT NULL
);

-- Relatorio de carga: uma linha por execucao, por fonte.
CREATE TABLE IF NOT EXISTS etl_execucao (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    fonte        TEXT NOT NULL,
    modo         TEXT NOT NULL,
    janela_de    TEXT,
    janela_ate   TEXT,
    lidos        INTEGER NOT NULL DEFAULT 0,
    inseridos    INTEGER NOT NULL DEFAULT 0,
    atualizados  INTEGER NOT NULL DEFAULT 0,
    ignorados    INTEGER NOT NULL DEFAULT 0,
    quarentena   INTEGER NOT NULL DEFAULT 0,
    duracao_ms   INTEGER NOT NULL DEFAULT 0,
    executado_em TEXT NOT NULL
);
"""


def conectar(caminho: str) -> sqlite3.Connection:
    """Abre a conexao com o destino ja com ``row_factory`` de dicionario."""
    con = sqlite3.connect(caminho)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def criar_esquema(con: sqlite3.Connection) -> None:
    """Cria (idempotentemente) todas as tabelas do destino."""
    con.executescript(ESQUEMA)
    con.commit()


def ler_watermark(con: sqlite3.Connection, fonte: str, padrao: str = "") -> str:
    """Le o watermark da fonte, ou ``padrao`` se ela nunca foi processada."""
    linha = con.execute(
        "SELECT valor FROM etl_watermark WHERE fonte = ?", (fonte,)
    ).fetchone()
    return linha["valor"] if linha else padrao


def gravar_watermark(con: sqlite3.Connection, fonte: str, valor: str, agora: str) -> None:
    """Grava o watermark. Nunca anda para tras (replay nao rebobina a fonte)."""
    atual = ler_watermark(con, fonte)
    if atual and valor <= atual:
        return
    con.execute(
        "INSERT INTO etl_watermark (fonte, valor, atualizado_em) VALUES (?, ?, ?) "
        "ON CONFLICT(fonte) DO UPDATE SET valor = excluded.valor, "
        "atualizado_em = excluded.atualizado_em",
        (fonte, valor, agora),
    )
