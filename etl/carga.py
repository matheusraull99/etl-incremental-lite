"""Motor da carga incremental.

As sete pecas que separam um ETL de verdade de um ``DELETE FROM`` seguido de
``INSERT``:

1. **watermark** por fonte, gravado na mesma transacao dos dados;
2. **captura de mudanca** por timestamp *e* por hash de linha (para a fonte que
   altera o registro e nao mexe no ``atualizado_em``);
3. **upsert idempotente** pela chave de negocio;
4. **SCD tipo 2** na dimensao de clientes, com vigencia;
5. **quarentena** -- linha invalida nao derruba a carga;
6. **replay** de uma janela especifica sem duplicar;
7. **relatorio de carga** com numeros de verdade.
"""
from __future__ import annotations

import csv
import json
import sqlite3
import time
from dataclasses import dataclass, field

from .destino import gravar_watermark, ler_watermark
from .util import (
    VIGENCIA_ABERTA,
    data_valida,
    decimal_valido,
    hash_linha,
    normalizar_chave,
    somar_dias,
)

FONTE_PEDIDOS = "pedidos_csv"
FONTE_CLIENTES = "clientes_origem"

#: Quantos dias antes do watermark ainda sao varridos por hash. E o seguro
#: contra a fonte que altera a linha sem atualizar o carimbo de tempo.
RETRO_DIAS = 14


@dataclass
class Relatorio:
    """Numeros de uma execucao de carga, por fonte."""

    fonte: str
    modo: str = "incremental"
    janela_de: str | None = None
    janela_ate: str | None = None
    lidos: int = 0
    inseridos: int = 0
    atualizados: int = 0
    ignorados: int = 0
    quarentena: int = 0
    por_timestamp: int = 0
    por_hash: int = 0
    duracao_ms: int = 0
    motivos: dict = field(default_factory=dict)

    def _quarentenar(self, motivo: str) -> None:
        self.quarentena += 1
        self.motivos[motivo] = self.motivos.get(motivo, 0) + 1

    def como_linhas(self) -> list[str]:
        """Formata o relatorio em linhas de terminal (rotulo ... valor)."""
        pares = [
            ("lidos da fonte", self.lidos),
            ("inseridos", self.inseridos),
            ("atualizados", self.atualizados),
            ("ignorados (sem mudanca)", self.ignorados),
            ("quarentena", self.quarentena),
        ]
        linhas = [f"{r} {'.' * (28 - len(r))} {v:>6}" for r, v in pares]
        linhas.append(f"{'duracao':<28} {self.duracao_ms / 1000:>6.2f}s")
        return linhas


def _registrar_execucao(con: sqlite3.Connection, rel: Relatorio, agora: str) -> int:
    cur = con.execute(
        "INSERT INTO etl_execucao (fonte, modo, janela_de, janela_ate, lidos, inseridos, "
        "atualizados, ignorados, quarentena, duracao_ms, executado_em) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            rel.fonte, rel.modo, rel.janela_de, rel.janela_ate, rel.lidos, rel.inseridos,
            rel.atualizados, rel.ignorados, rel.quarentena, rel.duracao_ms, agora,
        ),
    )
    return int(cur.lastrowid)


def _quarentenar(
    con: sqlite3.Connection, fonte: str, chave: str, motivo: str, payload: dict, agora: str
) -> None:
    con.execute(
        "INSERT INTO etl_quarentena (execucao_id, fonte, chave, motivo, payload, detectado_em) "
        "VALUES (0, ?, ?, ?, ?, ?)",
        (fonte, chave, motivo, json.dumps(payload, ensure_ascii=False), agora),
    )


# --------------------------------------------------------------------------
# Fonte 1: CSV de pedidos -> fato_pedido
# --------------------------------------------------------------------------

def _candidatos_pedidos(
    linhas: list[dict], watermark: str, de: str | None, ate: str | None
) -> list[tuple[dict, str]]:
    """Seleciona o que sera lido e por qual criterio ('timestamp' ou 'hash').

    Em replay a janela manda: pega tudo que caiu nela, independente do
    watermark. Fora de replay, pega o que mudou depois do watermark (barato) e
    ainda varre por hash uma janela de retrovisor de ``RETRO_DIAS``.
    """
    if de and ate:
        return [(l, "janela") for l in linhas if de <= (l.get("data_pedido") or "") <= ate]
    if not watermark:
        return [(l, "carga-inicial") for l in linhas]

    limite_retro = somar_dias(watermark[:10], -RETRO_DIAS)
    escolhidos = []
    for l in linhas:
        if (l.get("atualizado_em") or "") > watermark:
            escolhidos.append((l, "timestamp"))
        elif (l.get("data_pedido") or "") >= limite_retro:
            escolhidos.append((l, "hash"))
    return escolhidos


def carregar_pedidos(
    con: sqlite3.Connection,
    caminho_csv: str,
    agora: str,
    de: str | None = None,
    ate: str | None = None,
) -> Relatorio:
    """Carrega o CSV de pedidos no fato, de forma incremental e idempotente."""
    inicio = time.perf_counter()
    replay = bool(de and ate)
    rel = Relatorio(
        fonte=FONTE_PEDIDOS,
        modo="replay" if replay else "incremental",
        janela_de=de,
        janela_ate=ate,
    )

    with open(caminho_csv, newline="", encoding="utf-8") as fp:
        linhas = list(csv.DictReader(fp, delimiter=";"))

    watermark = ler_watermark(con, FONTE_PEDIDOS)
    if not watermark:
        rel.modo = "carga-inicial" if not replay else rel.modo
    candidatos = _candidatos_pedidos(linhas, watermark, de, ate)
    rel.lidos = len(candidatos)

    vistos: set[str] = set()
    maior_ts = watermark

    for linha, criterio in candidatos:
        chave = normalizar_chave(linha.get("pedido_id"))
        ts = (linha.get("atualizado_em") or "").strip()
        if ts > maior_ts:
            maior_ts = ts

        if not chave:
            _quarentenar(con, FONTE_PEDIDOS, "(vazia)", "chave de negocio ausente", linha, agora)
            rel._quarentenar("chave de negocio ausente")
            continue
        if chave in vistos:
            _quarentenar(
                con, FONTE_PEDIDOS, chave, "chave de negocio duplicada no lote", linha, agora
            )
            rel._quarentenar("chave de negocio duplicada no lote")
            continue
        vistos.add(chave)

        cliente = normalizar_chave(linha.get("cliente_id"))
        if not cliente:
            _quarentenar(con, FONTE_PEDIDOS, chave, "cliente_id obrigatorio nulo", linha, agora)
            rel._quarentenar("cliente_id obrigatorio nulo")
            continue
        data = data_valida(linha.get("data_pedido"))
        if data is None:
            _quarentenar(
                con, FONTE_PEDIDOS, chave,
                f"data_pedido invalida: {linha.get('data_pedido')!r}", linha, agora,
            )
            rel._quarentenar("data_pedido invalida")
            continue
        valor = decimal_valido(linha.get("valor"))
        if valor is None:
            _quarentenar(
                con, FONTE_PEDIDOS, chave,
                f"valor nao numerico: {linha.get('valor')!r}", linha, agora,
            )
            rel._quarentenar("valor nao numerico")
            continue

        status = (linha.get("status") or "").strip()
        h = hash_linha(chave, cliente, data, f"{valor:.2f}", status)

        atual = con.execute(
            "SELECT hash_linha FROM fato_pedido WHERE pedido_id = ?", (chave,)
        ).fetchone()
        if atual is None:
            con.execute(
                "INSERT INTO fato_pedido (pedido_id, cliente_id, data_pedido, valor, status, "
                "hash_linha, atualizado_em_fonte, carregado_em, atualizado_em) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (chave, cliente, data, valor, status, h, ts, agora, agora),
            )
            rel.inseridos += 1
        elif atual["hash_linha"] == h:
            rel.ignorados += 1
        else:
            con.execute(
                "UPDATE fato_pedido SET cliente_id = ?, data_pedido = ?, valor = ?, status = ?, "
                "hash_linha = ?, atualizado_em_fonte = ?, atualizado_em = ? WHERE pedido_id = ?",
                (cliente, data, valor, status, h, ts, agora, chave),
            )
            rel.atualizados += 1
            if criterio == "hash":
                rel.por_hash += 1
            else:
                rel.por_timestamp += 1

    if not replay and maior_ts:
        gravar_watermark(con, FONTE_PEDIDOS, maior_ts, agora)

    rel.duracao_ms = int((time.perf_counter() - inicio) * 1000)
    exec_id = _registrar_execucao(con, rel, agora)
    con.execute(
        "UPDATE etl_quarentena SET execucao_id = ? WHERE execucao_id = 0", (exec_id,)
    )
    con.commit()  # dados + quarentena + watermark: tudo ou nada
    return rel


# --------------------------------------------------------------------------
# Fonte 2: banco de clientes -> dim_cliente (SCD tipo 2)
# --------------------------------------------------------------------------

def carregar_clientes(con: sqlite3.Connection, caminho_origem: str, agora: str) -> Relatorio:
    """Carrega a dimensao de clientes preservando historia (SCD tipo 2)."""
    inicio = time.perf_counter()
    rel = Relatorio(fonte=FONTE_CLIENTES)

    origem = sqlite3.connect(f"file:{caminho_origem}?mode=ro", uri=True)
    origem.row_factory = sqlite3.Row
    linhas = [dict(r) for r in origem.execute("SELECT * FROM clientes ORDER BY cliente_id")]
    origem.close()

    watermark = ler_watermark(con, FONTE_CLIENTES)
    if not watermark:
        rel.modo = "carga-inicial"

    correntes = {
        r["cliente_id"]: r
        for r in con.execute(
            "SELECT cliente_id, hash_atributos, vigencia_inicio FROM dim_cliente WHERE corrente = 1"
        )
    }

    maior_ts = watermark
    for linha in linhas:
        chave = normalizar_chave(linha.get("cliente_id"))
        ts = (linha.get("atualizado_em") or "").strip()
        nome = (linha.get("nome") or "").strip()
        cidade = (linha.get("cidade") or "").strip()
        uf = (linha.get("uf") or "").strip()
        h = hash_linha(nome, cidade, uf)

        atual = correntes.get(chave)
        novo_por_timestamp = ts > watermark
        # A dimensao e pequena: varremos o hash de todas as linhas. E assim que
        # a mudanca muda (sem timestamp novo) e pega.
        mudou = atual is None or atual["hash_atributos"] != h
        if not novo_por_timestamp and not mudou:
            continue

        rel.lidos += 1
        if ts > maior_ts:
            maior_ts = ts

        if not chave or not cidade:
            _quarentenar(
                con, FONTE_CLIENTES, chave or "(vazia)",
                "cidade obrigatoria nula", linha, agora,
            )
            rel._quarentenar("cidade obrigatoria nula")
            continue

        if atual is None:
            con.execute(
                "INSERT INTO dim_cliente (cliente_id, nome, cidade, uf, hash_atributos, "
                "vigencia_inicio, vigencia_fim, corrente) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                (chave, nome, cidade, uf, h, ts[:10] or agora[:10], VIGENCIA_ABERTA),
            )
            rel.inseridos += 1
            continue
        if not mudou:
            rel.ignorados += 1
            continue

        # Mudanca honesta vale a data da fonte; mudanca muda vale a data de hoje,
        # porque a fonte nao contou quando aconteceu.
        inicio_vig = ts[:10] if novo_por_timestamp else agora[:10]
        if inicio_vig <= atual["vigencia_inicio"]:
            inicio_vig = somar_dias(atual["vigencia_inicio"], 1)
        con.execute(
            "UPDATE dim_cliente SET vigencia_fim = ?, corrente = 0 "
            "WHERE cliente_id = ? AND corrente = 1",
            (somar_dias(inicio_vig, -1), chave),
        )
        con.execute(
            "INSERT INTO dim_cliente (cliente_id, nome, cidade, uf, hash_atributos, "
            "vigencia_inicio, vigencia_fim, corrente) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
            (chave, nome, cidade, uf, h, inicio_vig, VIGENCIA_ABERTA),
        )
        rel.atualizados += 1
        if novo_por_timestamp:
            rel.por_timestamp += 1
        else:
            rel.por_hash += 1

    if maior_ts:
        gravar_watermark(con, FONTE_CLIENTES, maior_ts, agora)

    rel.duracao_ms = int((time.perf_counter() - inicio) * 1000)
    exec_id = _registrar_execucao(con, rel, agora)
    con.execute("UPDATE etl_quarentena SET execucao_id = ? WHERE execucao_id = 0", (exec_id,))
    con.commit()
    return rel


def historico_cliente(con: sqlite3.Connection, cliente_id: str) -> list[sqlite3.Row]:
    """Devolve todas as vigencias de um cliente na dimensao, em ordem."""
    return list(
        con.execute(
            "SELECT sk, cliente_id, nome, cidade, uf, vigencia_inicio, vigencia_fim, corrente "
            "FROM dim_cliente WHERE cliente_id = ? ORDER BY vigencia_inicio",
            (normalizar_chave(cliente_id),),
        )
    )
