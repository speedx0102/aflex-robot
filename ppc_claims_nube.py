# -*- coding: utf-8 -*-
"""Lee el reporte PPC (ppc_ticket) de SpeedX y lo importa como claims en Retorno (return_claims_import).

Es el mismo formato y la misma función de base de datos que usa la pestaña Claims de la app, así que
los drivers ven sus tickets y los responden igual que siempre. La cuenta Sync debe ser administrador.
"""
import io
import re
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

COLS = {
    "ticket_id": ("ticketid",), "tracking": ("tracking", "trackingno", "trackingnumber"),
    "kind": ("problemtype",), "status": ("status",), "coords": ("geolocation",),
    "address": ("recipientaddress",), "recipient": ("recipientname",),
    "driver": ("drivername",), "created": ("createdat",),
}
LOTE = 500


def _clave(v):
    return re.sub(r"[^a-z0-9]", "", str(v if v is not None else "").lower())


def _texto(v):
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    return re.sub(r"\s+", " ", str(v if v is not None else "")).strip()


def leer_ppc(datos):
    wb = load_workbook(io.BytesIO(datos), read_only=True, data_only=True)
    try:
        filas = [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
    finally:
        wb.close()
    hi, mapa = -1, {}
    for i, r in enumerate(filas[:15]):
        m = {}
        for k, v in enumerate(r):
            for clave, nombres in COLS.items():
                if _clave(v) in nombres and clave not in m:
                    m[clave] = k
        if {"ticket_id", "driver", "status"} <= set(m):
            hi, mapa = i, m
            break
    if hi < 0:
        raise ValueError("No parece un reporte PPC: faltan las columnas TicketID, DriverName y Status.")
    out = []
    for r in filas[hi + 1:]:
        o = {k: (_texto(r[mapa[k]]) if k in mapa and mapa[k] < len(r) else "") for k in COLS}
        if o["ticket_id"]:
            out.append(o)
    if not out:
        raise ValueError("El reporte no tiene filas.")
    return out


def importar_ppc(path, nube, horas=48):
    filas = leer_ppc(Path(path).read_bytes())
    total = {"inserted": 0, "updated": 0, "skipped": 0, "unlinked": 0, "filas": len(filas)}
    for i in range(0, len(filas), LOTE):
        r = nube.rpc("return_claims_import", {"p_rows": filas[i:i + LOTE], "p_hours": horas})
        for k in ("inserted", "updated", "skipped"):
            total[k] += int(r.get(k) or 0)
        total["unlinked"] = int(r.get("unlinked") or 0)
    return total
