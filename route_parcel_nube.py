# -*- coding: utf-8 -*-
"""Lee un Route Parcel de SpeedX y lo carga en Retorno v28 (mismo método que la pantalla Reportes).

Pasos: subir el Excel a Storage -> preparar filas por tandas -> confirmar.
La base de datos decide qué paquetes hay que retornar; este código solo entrega el archivo completo.
No usa service_role. La cuenta de Retorno debe ser ADMINISTRADOR (warehouse no puede confirmar cargas).
"""
import hashlib
import re
import uuid
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

from retorno_auto import Nube, texto

LOTE = 400          # la base acepta hasta 500 filas por tanda
VERSION = "rp-v28"

NOMBRES = {
    "tracking": ("trackingno", "trackingnumber", "tracking"),
    "driver": ("drivername", "driver"),
    "address": ("address", "fulladdress"),
    "unit": ("unit", "apt", "apartment", "suite", "ste", "apartamento"),
    "status": ("status", "deliverystatus"),
    "finalstatus": ("finalstatus",),
    "date": ("plandeliverydate", "deliverydate"),
    "complete": ("completetime", "lasteventtime"),
    "route": ("route", "routename"),
    "area": ("area", "station"),
    "event_desc": ("lasteventdescription",),
    "missort_route": ("missortroute",),
    "missort_driver": ("missortdriver",),
    "missort_time": ("missorttime",),
}


class SinRutas(ValueError):
    """SpeedX entregó el Excel sin ninguna hoja: ese día no tiene paquetes en ruta (p. ej. Navidad)."""


def norm(v):
    return re.sub(r"[^a-z0-9]", "", texto(v).lower())


def es_sort_center(s):
    t = re.sub(r"[_ -]+", " ", texto(s).lower()).strip()
    return t in ("returned to sort center", "returned sort center")


def area_de_ruta(ruta):
    v = texto(ruta).upper()
    m = re.search(r"([A-Z]{2,5}\d{3})", v)
    if m:
        return m[1]
    m = re.search(r"([A-Z]{2,5})-?MIX", v)
    if m:
        return m[1] + "-MIX"
    m = re.search(r"-([A-Z]{3,5})-", v)
    return m[1] + "-OTROS" if m else ""


def a_fecha(v):
    if v is None or v == "":
        return ""
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    s = texto(v)
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        s = "%s-%02d-%02d" % (m[1], int(m[2]), int(m[3]))
    else:
        m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})", s)
        if not m:
            return ""
        s = "%s-%02d-%02d" % (m[3], int(m[1]), int(m[2]))
    try:
        return date.fromisoformat(s).isoformat()
    except ValueError:
        return ""


def a_hora(v):
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    return texto(v)


def leer_route_parcel(datos):
    """Devuelve (filas, duplicadas). Falla si hay filas inválidas: no se omiten en silencio."""
    import io
    wb = load_workbook(io.BytesIO(datos), read_only=True, data_only=True)
    try:
        if not wb.worksheets:
            raise SinRutas("El archivo no tiene hojas.")
        rows = [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
    finally:
        wb.close()
    hi, cols = -1, {}
    for i, r in enumerate(rows[:15]):
        c = {}
        for k, v in enumerate(r):
            for clave, ns in NOMBRES.items():
                if norm(v) in ns and clave not in c:
                    c[clave] = k
        if {"tracking", "status", "driver"} <= set(c) and ("date" in c or "complete" in c):
            hi, cols = i, c
            break
    if hi < 0:
        raise ValueError("No es un Route Parcel reconocido (faltan TrackingNo, DriverName, Status o planDeliveryDate).")

    def val(r, k):
        # Igual que la app: solo se recortan los extremos (el driver sí colapsa espacios, abajo).
        v = r[cols[k]] if k in cols and cols[k] < len(r) else None
        return "" if v is None else str(v).strip()

    def crudo(r, k):
        return r[cols[k]] if k in cols and cols[k] < len(r) else None

    out, malas, indice, dup = [], [], {}, 0
    for n, r in enumerate(rows[hi + 1:], hi + 2):
        if not any(v not in (None, "") for v in r):
            continue
        tracking = re.sub(r"\s+", "", val(r, "tracking")).upper()
        driver = re.sub(r"\s+", " ", val(r, "driver")).strip()
        status0, fin = val(r, "status"), val(r, "finalstatus")
        status = fin if es_sort_center(fin) else status0
        address = val(r, "address")
        dt = a_fecha(crudo(r, "date")) or a_fecha(crudo(r, "complete"))
        if (len(tracking) < 8 or len(tracking) > 100 or not dt or not status or
                (status.upper() == "DELIVERED" and (not driver or not address))):
            malas.append(n)
            continue
        ruta = val(r, "route")
        area = val(r, "area") or area_de_ruta(ruta)
        fila = {
            "tracking": tracking, "driver": driver, "status": status, "address": address,
            "unit": val(r, "unit"), "date": dt, "route": ruta,
            "area": "" if area == "SIN AREA" else area,
            "event_time": a_hora(crudo(r, "complete")), "event_desc": val(r, "event_desc"),
            "rp_status": status0.upper(), "rp_final": fin.upper(),
            "missort_route": val(r, "missort_route"), "missort_driver": val(r, "missort_driver"),
            "missort_time": a_hora(crudo(r, "missort_time")),
        }
        clave = (tracking, driver, dt)
        if clave in indice:
            dup += 1
            if fila["event_time"] >= out[indice[clave]]["event_time"]:
                out[indice[clave]] = fila
        else:
            indice[clave] = len(out)
            out.append(fila)
    if malas:
        raise ValueError("%d filas inválidas en el Route Parcel (primeras: %s). No se omiten en silencio."
                         % (len(malas), ", ".join(map(str, malas[:10]))))
    if not out:
        raise ValueError("No hay filas válidas para importar.")
    return out, dup


def cargar_route_parcel(path, nube, solo_nomina=False, nombre=None):
    """Sube el archivo y lo confirma. Devuelve el resumen que entrega la base de datos."""
    datos = Path(path).read_bytes()
    filas, dup = leer_route_parcel(datos)
    nombre = re.sub(r"[^a-zA-Z0-9._-]", "_", nombre or Path(path).name)
    # ID estable por contenido: repetir la misma carga reutiliza la misma (y no duplica).
    huella = hashlib.sha256(datos).hexdigest()
    rid = str(uuid.uuid5(uuid.NAMESPACE_URL, nube.c["correo"].strip().lower() + ":" + VERSION + ":" + huella))
    ruta = "reports/%s/%s" % (rid, nombre)
    nube.subir(ruta, datos)
    for i in range(0, len(filas), LOTE):
        r = nube.rpc("return_pay_import_stage", {
            "p_id": rid, "p_name": nombre, "p_path": ruta,
            "p_rows": filas[i:i + LOTE], "p_expected": len(filas)})
        if r is None:
            raise RuntimeError("La base no confirmó la tanda; se reintentará.")
    res = nube.rpc("return_pay_import_commit", {"p_id": rid, "p_payroll_only": bool(solo_nomina)})
    res["filas"] = len(filas)
    res["duplicadas"] = dup
    return res
