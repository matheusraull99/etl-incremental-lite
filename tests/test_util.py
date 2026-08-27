"""Testes das utilidades de normalizacao, hash e datas."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from etl.util import (  # noqa: E402
    data_valida, decimal_valido, hash_linha, normalizar_chave, somar_dias,
)


class TestHash(unittest.TestCase):
    def test_mesmo_conteudo_mesmo_hash(self) -> None:
        self.assertEqual(hash_linha("a", 1, None), hash_linha("a", 1, None))

    def test_conteudo_diferente_hash_diferente(self) -> None:
        self.assertNotEqual(hash_linha("a", "novo"), hash_linha("a", "cancelado"))

    def test_espaco_em_volta_nao_conta(self) -> None:
        self.assertEqual(hash_linha(" a ", "b"), hash_linha("a", "b"))

    def test_campos_nao_se_misturam(self) -> None:
        self.assertNotEqual(hash_linha("ab", "c"), hash_linha("a", "bc"))


class TestConversoes(unittest.TestCase):
    def test_data_valida(self) -> None:
        self.assertEqual(data_valida("2026-09-07"), "2026-09-07")

    def test_data_inexistente_no_calendario(self) -> None:
        self.assertIsNone(data_valida("2026-02-31"))

    def test_data_em_formato_errado(self) -> None:
        self.assertIsNone(data_valida("07/09/2026"))
        self.assertIsNone(data_valida(None))

    def test_valor_com_virgula_decimal(self) -> None:
        self.assertAlmostEqual(decimal_valido("1.234,50"), 1234.50)
        self.assertAlmostEqual(decimal_valido("99,90"), 99.90)

    def test_valor_invalido(self) -> None:
        self.assertIsNone(decimal_valido("R$ abc"))
        self.assertIsNone(decimal_valido(""))

    def test_normalizar_chave(self) -> None:
        self.assertEqual(normalizar_chave(" ped-1 "), "PED-1")
        self.assertEqual(normalizar_chave(None), "")

    def test_somar_dias(self) -> None:
        self.assertEqual(somar_dias("2026-09-01", -1), "2026-08-31")
        self.assertEqual(somar_dias("2026-02-28", 1), "2026-03-01")


if __name__ == "__main__":
    unittest.main()
