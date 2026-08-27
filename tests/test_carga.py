"""Testes do motor de carga incremental."""
from __future__ import annotations

import csv
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from etl import carga, destino, fontes  # noqa: E402
from etl.util import VIGENCIA_ABERTA  # noqa: E402

AGORA1 = "2026-09-07 23:00:00"
AGORA2 = "2026-09-14 23:00:00"


def escrever_csv(caminho: str, linhas: list[dict]) -> str:
    with open(caminho, "w", newline="", encoding="utf-8") as fp:
        w = csv.DictWriter(fp, fieldnames=fontes.CABECALHO, delimiter=";")
        w.writeheader()
        w.writerows(linhas)
    return caminho


def pedido(pid: str, cliente="CLI-0001", data="2026-09-03", valor="100,00",
           status="novo", ts="2026-09-03 10:00:00") -> dict:
    return {
        "pedido_id": pid, "cliente_id": cliente, "data_pedido": data,
        "valor": valor, "status": status, "atualizado_em": ts,
    }


class BaseETL(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.dw = os.path.join(self.dir, "dw.db")
        self.con = destino.conectar(self.dw)
        destino.criar_esquema(self.con)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.con.close)

    def total(self) -> int:
        return self.con.execute("SELECT COUNT(*) c FROM fato_pedido").fetchone()["c"]


class TestIdempotencia(BaseETL):
    def test_segunda_passada_nao_duplica_nem_altera(self) -> None:
        arq = escrever_csv(
            os.path.join(self.dir, "p.csv"), [pedido(f"PED-{i:04d}") for i in range(1, 21)]
        )
        r1 = carga.carregar_pedidos(self.con, arq, AGORA1)
        self.assertEqual(r1.inseridos, 20)
        r2 = carga.carregar_pedidos(self.con, arq, AGORA2)
        self.assertEqual((r2.inseridos, r2.atualizados), (0, 0))
        self.assertEqual(r2.ignorados, r2.lidos)
        self.assertEqual(self.total(), 20)

    def test_dez_passadas_seguidas_mantem_o_mesmo_destino(self) -> None:
        arq = escrever_csv(os.path.join(self.dir, "p.csv"), [pedido("PED-0001")])
        for _ in range(10):
            carga.carregar_pedidos(self.con, arq, AGORA1)
        self.assertEqual(self.total(), 1)

    def test_chave_de_negocio_e_a_chave_do_fato(self) -> None:
        arq = escrever_csv(os.path.join(self.dir, "p.csv"), [pedido("PED-0001", valor="10,00")])
        carga.carregar_pedidos(self.con, arq, AGORA1)
        # mesma chave, valor diferente e timestamp novo -> update, nao insert
        arq2 = escrever_csv(
            os.path.join(self.dir, "p2.csv"),
            [pedido("PED-0001", valor="99,00", ts="2026-09-10 10:00:00")],
        )
        rel = carga.carregar_pedidos(self.con, arq2, AGORA2)
        self.assertEqual((rel.inseridos, rel.atualizados), (0, 1))
        self.assertEqual(self.total(), 1)
        linha = self.con.execute("SELECT valor FROM fato_pedido").fetchone()
        self.assertAlmostEqual(linha["valor"], 99.0)


class TestWatermarkEHash(BaseETL):
    def test_watermark_grava_o_maior_timestamp_lido(self) -> None:
        arq = escrever_csv(
            os.path.join(self.dir, "p.csv"),
            [pedido("PED-0001", ts="2026-09-01 08:00:00"),
             pedido("PED-0002", ts="2026-09-05 17:30:00")],
        )
        carga.carregar_pedidos(self.con, arq, AGORA1)
        self.assertEqual(
            destino.ler_watermark(self.con, carga.FONTE_PEDIDOS), "2026-09-05 17:30:00"
        )

    def test_mudanca_sem_novo_timestamp_e_pega_pelo_hash(self) -> None:
        """O classico: a fonte altera o registro e nao mexe no atualizado_em."""
        base = [pedido("PED-0001", status="novo", ts="2026-09-03 10:00:00")]
        arq = escrever_csv(os.path.join(self.dir, "p.csv"), base)
        carga.carregar_pedidos(self.con, arq, AGORA1)

        mudo = escrever_csv(
            os.path.join(self.dir, "p2.csv"),
            [pedido("PED-0001", status="cancelado", ts="2026-09-03 10:00:00")],
        )
        rel = carga.carregar_pedidos(self.con, mudo, AGORA2)
        self.assertEqual(rel.atualizados, 1)
        self.assertEqual(rel.por_hash, 1)
        self.assertEqual(rel.por_timestamp, 0)
        linha = self.con.execute("SELECT status FROM fato_pedido").fetchone()
        self.assertEqual(linha["status"], "cancelado")

    def test_fora_da_janela_de_retrovisor_nao_e_lido(self) -> None:
        antigo = pedido("PED-0900", data="2026-01-05", ts="2026-01-05 09:00:00")
        novo = pedido("PED-0901", data="2026-09-05", ts="2026-09-05 09:00:00")
        arq = escrever_csv(os.path.join(self.dir, "p.csv"), [antigo, novo])
        carga.carregar_pedidos(self.con, arq, AGORA1)
        rel = carga.carregar_pedidos(self.con, arq, AGORA2)
        self.assertEqual(rel.lidos, 1)  # so o recente entra na varredura por hash

    def test_watermark_nunca_anda_para_tras(self) -> None:
        destino.gravar_watermark(self.con, "x", "2026-09-10 00:00:00", AGORA1)
        destino.gravar_watermark(self.con, "x", "2026-01-01 00:00:00", AGORA2)
        self.assertEqual(destino.ler_watermark(self.con, "x"), "2026-09-10 00:00:00")


class TestQuarentena(BaseETL):
    def setUp(self) -> None:
        super().setUp()
        linhas = [
            pedido("PED-0001"),
            pedido("PED-0002", cliente=""),
            pedido("PED-0003", data="2026-02-31"),
            pedido("PED-0004", valor="R$ abc"),
            pedido("PED-0001", valor="777,00"),  # chave duplicada no mesmo lote
        ]
        self.arq = escrever_csv(os.path.join(self.dir, "p.csv"), linhas)
        self.rel = carga.carregar_pedidos(self.con, self.arq, AGORA1)

    def test_linha_ruim_nao_derruba_a_carga(self) -> None:
        self.assertEqual(self.rel.inseridos, 1)
        self.assertEqual(self.rel.quarentena, 4)
        self.assertEqual(self.total(), 1)

    def test_cada_linha_quarentenada_tem_motivo_e_payload(self) -> None:
        linhas = self.con.execute("SELECT * FROM etl_quarentena").fetchall()
        self.assertEqual(len(linhas), 4)
        motivos = " | ".join(r["motivo"] for r in linhas)
        self.assertIn("cliente_id obrigatorio nulo", motivos)
        self.assertIn("data_pedido invalida", motivos)
        self.assertIn("valor nao numerico", motivos)
        self.assertIn("duplicada", motivos)
        for r in linhas:
            self.assertTrue(r["payload"].startswith("{"))
            self.assertGreater(r["execucao_id"], 0)

    def test_duplicada_nao_sobrescreve_a_primeira(self) -> None:
        linha = self.con.execute(
            "SELECT valor FROM fato_pedido WHERE pedido_id = 'PED-0001'"
        ).fetchone()
        self.assertAlmostEqual(linha["valor"], 100.0)

    def test_quarentena_aparece_no_relatorio(self) -> None:
        self.assertEqual(sum(self.rel.motivos.values()), 4)
        self.assertIn("quarentena", "\n".join(self.rel.como_linhas()))


class TestReplay(BaseETL):
    def setUp(self) -> None:
        super().setUp()
        self.linhas = [
            pedido("PED-0001", data="2026-09-02", ts="2026-09-02 10:00:00"),
            pedido("PED-0002", data="2026-09-05", ts="2026-09-05 10:00:00"),
            pedido("PED-0003", data="2026-09-20", ts="2026-09-20 10:00:00"),
        ]
        self.arq = escrever_csv(os.path.join(self.dir, "p.csv"), self.linhas)
        carga.carregar_pedidos(self.con, self.arq, AGORA1)

    def test_replay_nao_duplica(self) -> None:
        antes = self.total()
        rel = carga.carregar_pedidos(
            self.con, self.arq, AGORA2, de="2026-09-01", ate="2026-09-07"
        )
        self.assertEqual((rel.inseridos, rel.atualizados), (0, 0))
        self.assertEqual(rel.ignorados, 2)
        self.assertEqual(self.total(), antes)

    def test_replay_le_apenas_a_janela(self) -> None:
        rel = carga.carregar_pedidos(
            self.con, self.arq, AGORA2, de="2026-09-01", ate="2026-09-07"
        )
        self.assertEqual(rel.lidos, 2)
        self.assertEqual(rel.modo, "replay")
        self.assertEqual((rel.janela_de, rel.janela_ate), ("2026-09-01", "2026-09-07"))

    def test_replay_nao_mexe_no_watermark(self) -> None:
        antes = destino.ler_watermark(self.con, carga.FONTE_PEDIDOS)
        carga.carregar_pedidos(self.con, self.arq, AGORA2, de="2026-09-01", ate="2026-09-02")
        self.assertEqual(destino.ler_watermark(self.con, carga.FONTE_PEDIDOS), antes)

    def test_replay_corrige_linha_perdida_na_janela(self) -> None:
        self.con.execute("DELETE FROM fato_pedido WHERE pedido_id = 'PED-0002'")
        self.con.commit()
        rel = carga.carregar_pedidos(
            self.con, self.arq, AGORA2, de="2026-09-01", ate="2026-09-07"
        )
        self.assertEqual(rel.inseridos, 1)
        self.assertEqual(self.total(), 3)


class TestSCD2(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        self.origem = os.path.join(self.dir, "origem.db")
        fontes.gerar_origem_clientes(self.origem)
        self.con = destino.conectar(os.path.join(self.dir, "dw.db"))
        destino.criar_esquema(self.con)
        self.addCleanup(self.con.close)
        carga.carregar_clientes(self.con, self.origem, AGORA1)

    def test_carga_inicial_abre_vigencia_de_todos(self) -> None:
        linhas = self.con.execute("SELECT * FROM dim_cliente").fetchall()
        self.assertEqual(len(linhas), fontes.QTD_CLIENTES)
        for r in linhas:
            self.assertEqual(r["vigencia_fim"], VIGENCIA_ABERTA)
            self.assertEqual(r["corrente"], 1)

    def test_mudanca_de_cidade_cria_segunda_vigencia_sem_apagar_a_primeira(self) -> None:
        fontes.evoluir_origem_clientes(self.origem)
        carga.carregar_clientes(self.con, self.origem, AGORA2)
        hist = carga.historico_cliente(self.con, fontes.CLIENTE_MUDA_CIDADE)
        self.assertEqual(len(hist), 2)
        antiga, nova = hist
        self.assertEqual(antiga["cidade"], "Londrina")
        self.assertEqual(nova["cidade"], "Ribeirao Preto")
        self.assertNotEqual(antiga["sk"], nova["sk"])
        self.assertEqual(nova["vigencia_inicio"], "2026-09-09")
        self.assertEqual(antiga["vigencia_fim"], "2026-09-08")
        self.assertEqual(antiga["corrente"], 0)
        self.assertEqual(nova["corrente"], 1)
        self.assertEqual(nova["vigencia_fim"], VIGENCIA_ABERTA)

    def test_vigencias_nao_se_sobrepoem_e_sao_continuas(self) -> None:
        fontes.evoluir_origem_clientes(self.origem)
        carga.carregar_clientes(self.con, self.origem, AGORA2)
        hist = carga.historico_cliente(self.con, fontes.CLIENTE_MUDA_CIDADE)
        from etl.util import somar_dias

        for antes, depois in zip(hist, hist[1:]):
            self.assertLess(antes["vigencia_fim"], depois["vigencia_inicio"])
            self.assertEqual(somar_dias(antes["vigencia_fim"], 1), depois["vigencia_inicio"])

    def test_apenas_uma_versao_corrente_por_cliente(self) -> None:
        fontes.evoluir_origem_clientes(self.origem)
        carga.carregar_clientes(self.con, self.origem, AGORA2)
        dupes = self.con.execute(
            "SELECT cliente_id, COUNT(*) c FROM dim_cliente WHERE corrente = 1 "
            "GROUP BY cliente_id HAVING c > 1"
        ).fetchall()
        self.assertEqual(dupes, [])

    def test_cliente_mudo_tambem_versiona(self) -> None:
        """Mudou o nome sem tocar no timestamp: o hash pega e a vigencia usa hoje."""
        fontes.evoluir_origem_clientes(self.origem)
        rel = carga.carregar_clientes(self.con, self.origem, AGORA2)
        self.assertEqual(rel.por_hash, 1)
        hist = carga.historico_cliente(self.con, fontes.CLIENTE_MUDO)
        self.assertEqual(len(hist), 2)
        self.assertEqual(hist[1]["vigencia_inicio"], AGORA2[:10])

    def test_carga_repetida_nao_versiona_de_novo(self) -> None:
        rel = carga.carregar_clientes(self.con, self.origem, AGORA2)
        self.assertEqual((rel.inseridos, rel.atualizados), (0, 0))
        self.assertEqual(
            self.con.execute("SELECT COUNT(*) c FROM dim_cliente").fetchone()["c"],
            fontes.QTD_CLIENTES,
        )

    def test_origem_e_aberta_somente_para_leitura(self) -> None:
        con_ro = sqlite3.connect(f"file:{self.origem}?mode=ro", uri=True)
        with self.assertRaises(sqlite3.OperationalError):
            con_ro.execute("DELETE FROM clientes")
        con_ro.close()


class TestRelatorio(BaseETL):
    def test_execucao_fica_registrada_com_os_numeros(self) -> None:
        arq = escrever_csv(
            os.path.join(self.dir, "p.csv"), [pedido(f"PED-{i:04d}") for i in range(1, 6)]
        )
        carga.carregar_pedidos(self.con, arq, AGORA1)
        r = self.con.execute("SELECT * FROM etl_execucao").fetchone()
        self.assertEqual(r["fonte"], carga.FONTE_PEDIDOS)
        self.assertEqual((r["lidos"], r["inseridos"]), (5, 5))
        self.assertGreaterEqual(r["duracao_ms"], 0)

    def test_relatorio_formatado_tem_todos_os_rotulos(self) -> None:
        texto = "\n".join(carga.Relatorio(fonte="x").como_linhas())
        for rotulo in ("lidos", "inseridos", "atualizados", "ignorados", "quarentena", "duracao"):
            self.assertIn(rotulo, texto)
        for linha in texto.splitlines():
            self.assertLessEqual(len(linha), 105)


class TestFontesDeterministicas(unittest.TestCase):
    def test_mesma_seed_gera_o_mesmo_arquivo(self) -> None:
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            c1, _ = fontes.gerar_pedidos(a)
            c2, _ = fontes.gerar_pedidos(b)
            with open(c1, encoding="utf-8") as f1, open(c2, encoding="utf-8") as f2:
                self.assertEqual(f1.read(), f2.read())

    def test_defeitos_estao_plantados(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            caminho, _ = fontes.gerar_pedidos(d)
            with open(caminho, newline="", encoding="utf-8") as fp:
                linhas = list(csv.DictReader(fp, delimiter=";"))
            ids = [l["pedido_id"] for l in linhas]
            self.assertEqual(ids.count(fontes.PEDIDO_DUPLICADO), 2)
            por_id = {l["pedido_id"]: l for l in linhas}
            self.assertEqual(por_id[fontes.PEDIDO_CLIENTE_NULO]["cliente_id"], "")
            self.assertEqual(por_id[fontes.PEDIDO_DATA_INVALIDA]["data_pedido"], "2026-02-31")
            self.assertEqual(por_id[fontes.PEDIDO_VALOR_INVALIDO]["valor"], "R$ abc")


if __name__ == "__main__":
    unittest.main()
