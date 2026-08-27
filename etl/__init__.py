"""ETL incremental honesto em biblioteca padrao + SQLite.

Watermark por fonte, captura de mudanca por timestamp e por hash de linha,
upsert idempotente, dimensao SCD tipo 2, quarentena de linha invalida e
replay de janela sem duplicar.
"""

__version__ = "1.0.0"
