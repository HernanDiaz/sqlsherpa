"""Compara el resultado de la consulta del agente con el de referencia.

`strict` reproduce la precisión de ejecución de BIRD: igualdad de conjuntos de
filas. `relaxed` además redondea los números, para no penalizar diferencias
de tipo (numeric frente a float) que no cambian la respuesta.
"""
from decimal import Decimal


def _hashable(value):
    return value if isinstance(value, (str, int, float, bool, Decimal, type(None))) else str(value)


def _relaxed(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        return round(float(value), 4)
    return _hashable(value)


def compare(pred_rows: list[tuple], gold_rows: list[tuple]) -> dict:
    strict = {tuple(map(_hashable, r)) for r in pred_rows} == {tuple(map(_hashable, r)) for r in gold_rows}
    relaxed = {tuple(map(_relaxed, r)) for r in pred_rows} == {tuple(map(_relaxed, r)) for r in gold_rows}
    return {"strict": strict, "relaxed": relaxed}
