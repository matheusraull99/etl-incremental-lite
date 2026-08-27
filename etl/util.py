"""Utilidades pequenas e sem dependencia externa."""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime

VIGENCIA_ABERTA = "9999-12-31"

_RE_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def hash_linha(*campos: object) -> str:
    """Digest curto e estavel de uma linha logica.

    Usado para detectar mudanca em fonte que nao mantem coluna de atualizacao
    (e para pegar a fonte que altera a linha e "esquece" de mexer no
    ``atualizado_em`` -- o caso classico).
    """
    bruto = "\x1f".join("" if c is None else str(c).strip() for c in campos)
    return hashlib.sha256(bruto.encode("utf-8")).hexdigest()[:16]


def normalizar_chave(valor: object) -> str:
    """Normaliza a chave de negocio (aparo + caixa alta)."""
    return "" if valor is None else str(valor).strip().upper()


def data_valida(texto: object) -> str | None:
    """Devolve ``YYYY-MM-DD`` se o texto for uma data ISO real, senao ``None``."""
    if texto is None:
        return None
    t = str(texto).strip()
    if not _RE_DATA.match(t):
        return None
    try:
        datetime.strptime(t, "%Y-%m-%d")
    except ValueError:
        return None
    return t


def decimal_valido(texto: object) -> float | None:
    """Converte valor monetario textual em float, aceitando virgula decimal."""
    if texto is None:
        return None
    t = str(texto).strip().replace(" ", "")
    if not t:
        return None
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".")
    else:
        t = t.replace(",", ".")
    try:
        return round(float(t), 2)
    except ValueError:
        return None


def somar_dias(data_iso: str, dias: int) -> str:
    """Soma (ou subtrai) dias de uma data ISO, devolvendo ISO."""
    d = date.fromisoformat(data_iso)
    return date.fromordinal(d.toordinal() + dias).isoformat()
