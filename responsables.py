# -*- coding: utf-8 -*-
"""Decide quién tiene un paquete leyendo el Operation Log de SpeedX POS.

REGLA (definida por la operación):
  Manda la ÚLTIMA actualización real del paquete.
  - El evento automático del inicio de ruta («pre-loaded by team, OFD event sent at start-route») NO cuenta:
    si después de él no pasó nada más, el responsable es quien escaneó antes (quien lo pre-cargó, o el driver que
    le dio LOADING_SCAN_FAIL por mal sorteo).
  - Si la última actualización real es del almacén (escaneos de warehouse o la cuenta del warehouse, p. ej.
    «dominguez»), el paquete está en el almacén y no lo debe ningún driver.
  - Eventos administrativos o del sistema (despacho de ruta, refrescar estado, geocodificar, TMS, etiquetas)
    no son contacto físico con el paquete y no cuentan.

Este módulo no hace llamadas de red: recibe la lista `operationLogsDto` tal como la entrega SpeedX.
"""
import os
import re

# Eventos que NO son contacto físico con el paquete: no cambian quién lo tiene.
TIPOS_IGNORADOS = {
    "DELIVER_DISPATCH", "FORCE_REFRESH_STATUS", "FIX_ROUTE", "FIX_ROUTE_EXPIRE", "FINALIZE_BATCH",
    "POS_PUSH_CONTAINER_TO_BATCH", "DISPATCH_TMS_SUBMIT", "CREATE_LABEL", "PARCEL_TO_CONTAINER_DO_A_SCAN",
}
# Escaneos que solo se hacen en el almacén (o en el hub): el paquete está físicamente ahí.
TIPOS_ALMACEN = {
    "SCAN_INBOUND_PARCEL", "SCAN_PARCEL_TO_CONTAINER", "CLOSE_CONTAINER", "EXCEPTION_RETURN_PARCEL",
    "RETURN_SORTING_CENTER", "CREATE_RECEIVING_V2", "TMS_UNLOAD_SCAN", "TMS_LOAD_SCAN",
    "SCAN_REMOVE_PARCEL_FROM_CONTAINER", "REOPEN_CONTAINER", "RE_OPEN_CONTAINER",
}
# Operadores que son el sistema, no una persona.
OPERADORES_SISTEMA = {"_pos_sys", "system", "refreshroute", "tms", "rps api"}
# Remark del OFD automático que SpeedX manda al iniciar la ruta (no es un escaneo del driver).
INICIO_RUTA = re.compile(r"ofd\s+event\s+sent\s+at\s+start-?route", re.I)


def nombre(s):
    """Normaliza espacios: 'DRIVER  SIETE ' -> 'DRIVER SIETE'."""
    return re.sub(r"\s+", " ", str(s or "")).strip()


def clave(s):
    return nombre(s).lower()


def operadores_almacen():
    """Cuentas del warehouse. Variable OPERADORES_ALMACEN separada por comas (por defecto: dominguez)."""
    v = os.environ.get("OPERADORES_ALMACEN") or "dominguez"
    return {clave(x) for x in v.split(",") if clave(x)}


def tipo_de(ev):
    return nombre(ev.get("operationType")).upper().replace(" ", "_")


def ordenar(logs):
    """Más antiguo primero (SpeedX los entrega del más reciente al más antiguo)."""
    return sorted((x for x in logs or [] if isinstance(x, dict) and not x.get("deleted")),
                  key=lambda x: (x.get("operationDate") or x.get("createdAt") or 0, x.get("id") or 0))


def categoria(ev, almacen=None):
    """'ignorar' | 'almacen' | 'persona'."""
    almacen = operadores_almacen() if almacen is None else almacen
    t = tipo_de(ev)
    op = clave(ev.get("operator"))
    if t in TIPOS_ALMACEN:
        return "almacen"
    if t in TIPOS_IGNORADOS:
        return "ignorar"
    if t == "LOADING_GROUP_SORT_SUCCESS" and INICIO_RUTA.search(str(ev.get("remarks") or "")):
        return "ignorar"
    if not op or op in OPERADORES_SISTEMA:
        return "ignorar"
    if op in almacen:
        return "almacen"
    return "persona"


def decidir(logs, almacen=None):
    """Devuelve quién tiene el paquete según la última actualización real.

    {'tipo': 'almacen'|'persona'|'sin_datos', 'responsable': str, 'evento': str, 'operador': str,
     'hora_ms': int|None, 'nota': str, 'tipos_nuevos': [..]}
    """
    almacen = operadores_almacen() if almacen is None else almacen
    evs = ordenar(logs)
    conocidos = TIPOS_IGNORADOS | TIPOS_ALMACEN | {
        "LOADING_GROUP_SORT_SUCCESS", "LOADING_SCAN_SUCCESS", "LOADING_SCAN_FAIL", "SCAN_TO_ROUTE",
        "SCAN_ADD_PARCEL_TO_ROUTE", "ADD_ADDITIONAL_PARCEL", "UNDELIVERABLE", "DELIVERED"}
    nuevos = sorted({tipo_de(e) for e in evs} - conocidos)
    ultimo = None
    for e in evs:
        if categoria(e, almacen) != "ignorar":
            ultimo = e
    if ultimo is None:
        return {"tipo": "sin_datos", "responsable": "", "evento": "", "operador": "", "hora_ms": None,
                "nota": "El Operation Log no tiene escaneos de personas.", "tipos_nuevos": nuevos}
    cat = categoria(ultimo, almacen)
    r = {"tipo": cat, "responsable": "" if cat == "almacen" else nombre(ultimo.get("operator")),
         "evento": tipo_de(ultimo), "operador": nombre(ultimo.get("operator")),
         "hora_ms": ultimo.get("operationDate") or ultimo.get("createdAt"),
         "nota": nombre(ultimo.get("remarks"))[:300], "tipos_nuevos": nuevos}
    return r
