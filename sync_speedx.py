# -*- coding: utf-8 -*-
"""
sync_speedx.py  -  Prueba 1
Entra a pos.speedx.io, baja los paquetes FALLIDOS y los que siguen
OUT FOR DELIVERY del Tablero de la Ruta y los guarda en un Excel.

Usuario y contraseña van en config.ini (no los escribas aqui).
"""
import configparser
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone

import requests
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

BASE = "https://pos.speedx.io"
AQUI = os.path.dirname(os.path.abspath(__file__))

# (campo en SpeedX, titulo en el Excel)
COLUMNAS = [
    ("trackingNo", "Tracking"),
    ("status", "Estado"),
    ("finalStatus", "Estado final"),
    ("deliverTime", "Hora de entrega"),
    ("failReasonDetail", "Motivo del fallo"),
    ("driverName", "Conductor"),
    ("routeName", "Ruta"),
    ("sequence", "Secuencia"),
    ("fleetName", "Flota"),
    ("dspName", "DSP"),
    ("deviation", "Desviacion (m)"),
    ("lastEventTime", "Ultimo evento (hora local)"),
    ("lat", "Latitud"),
    ("lng", "Longitud"),
    ("itemType", "Tipo de item"),
]


def salir(mensaje):
    print("\n[ERROR] " + mensaje)
    sys.exit(1)


def leer_config():
    ruta = os.path.join(AQUI, "config.ini")
    if not os.path.exists(ruta):
        salir("No encuentro config.ini junto a este programa.")
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(ruta, encoding="utf-8-sig")
    if "speedx" not in cfg:
        salir("config.ini debe empezar con la linea [speedx].")
    c = cfg["speedx"]
    if not c.get("usuario", "").strip() or c.get("clave", "").strip() in ("", "PON_AQUI_TU_CLAVE"):
        salir("Falta tu usuario o tu clave en config.ini.")
    return c


def zona_horaria(nombre):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(nombre)
    except Exception:
        # No inventar un desplazamiento fijo: cambia con el horario de verano.
        raise RuntimeError("Zona horaria no disponible. Instala tzdata y revisa zona_horaria.") from None


def iniciar_sesion(s, c):
    cuerpo = {
        "loginName": c["usuario"].strip(),
        "passwd": c["clave"],
        "autoLogin": False,
        "facilityCode": c.get("facilidad_login", "LAX").strip(),
        "verifyCode": "8888",
    }
    r = s.post(BASE + "/pos-exchange-api/login/login", json=cuerpo, timeout=30)
    r.raise_for_status()
    j = r.json()
    if not j.get("success") or j.get("code") != 200:
        salir("SpeedX no acepto el inicio de sesion. Respuesta: code=%s mensaje=%s"
              % (j.get("code"), j.get("message") or j.get("msg")))
    token = (j.get("payload") or {}).get("authToken")
    if not token:
        salir("El inicio de sesion funciono pero no vino authToken.")
    # La sesion viaja en 'authorization' y en la cookie JSESSIONID.
    s.headers["authorization"] = token
    s.cookies.set("JSESSIONID", token, domain="pos.speedx.io")
    return token


def extraer_lista(j):
    """Busca la lista de paquetes sin importar donde la ponga SpeedX."""
    if isinstance(j, list):
        return j
    for clave in ("data", "payload", "result", "rows", "list", "records"):
        v = j.get(clave)
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            for sub in ("list", "records", "rows", "parcels", "data", "items"):
                if isinstance(v.get(sub), list):
                    return v[sub]
    return []


def pedir_paquetes(s, tipo, fecha, facilidad):
    params = {
        "activeTaskType": tipo,
        "deliverDate": fecha,
        "facilityCodes": facilidad,
        "plaintext": "false",
    }
    r = s.get(BASE + "/dms-api/mgmt/dashboard/parcels", params=params, timeout=60)
    print("    HTTP %s" % r.status_code)

    # Guarda la respuesta cruda para poder revisarla
    carpeta = os.path.join(AQUI, "salida")
    os.makedirs(carpeta, exist_ok=True)
    with open(os.path.join(carpeta, "debug_%s.json" % tipo), "w", encoding="utf-8") as f:
        f.write(r.text)

    r.raise_for_status()
    j = r.json()
    if isinstance(j, dict):
        print("    Campos de la respuesta: %s" % list(j.keys()))
        if str(j.get("code")) != "200":
            salir("Error pidiendo '%s': code=%s mensaje=%s"
                  % (tipo, j.get("code"), j.get("msg") or j.get("message")))
    lista = extraer_lista(j)
    if not lista:
        print("    AVISO: 0 paquetes. Revisa salida\\debug_%s.json" % tipo)
    return lista


def hora_local(ms, tz):
    if not ms:
        return ""
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def escribir_hoja(wb, nombre, filas, tz, primera=False):
    ws = wb.active if primera else wb.create_sheet()
    ws.title = nombre
    ws.append([titulo for _, titulo in COLUMNAS])
    for celda in ws[1]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="1F4E78")
    for p in filas:
        fila = []
        for campo, _ in COLUMNAS:
            valor = p.get(campo)
            if campo == "lastEventTime":
                valor = hora_local(valor, tz)
            fila.append(valor)
        ws.append(fila)
    for i, (_, titulo) in enumerate(COLUMNAS, start=1):
        ancho = max([len(str(titulo))] + [len(str(ws.cell(row=r, column=i).value or ""))
                                          for r in range(2, ws.max_row + 1)])
        ws.column_dimensions[get_column_letter(i)].width = min(ancho + 2, 45)
    ws.freeze_panes = "A2"


def construir_excel(fallidos, en_ruta, fecha, tz, carpeta):
    wb = Workbook()
    escribir_hoja(wb, "Fallidos", fallidos, tz, primera=True)
    escribir_hoja(wb, "Out for delivery", en_ruta, tz)
    ws = wb.create_sheet("Resumen")
    ws.append(["Fecha de entrega", fecha])
    ws.append(["Fallidos", len(fallidos)])
    ws.append(["Out for delivery sin entregar", len(en_ruta)])
    ws.append(["Generado", datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")])
    ws.column_dimensions["A"].width = 32
    ws.column_dimensions["B"].width = 22
    os.makedirs(carpeta, exist_ok=True)
    nombre = "speedx_%s_%s.xlsx" % (fecha, datetime.now(tz).strftime("%H%M"))
    ruta = os.path.join(carpeta, nombre)
    wb.save(ruta)
    return ruta


def bajar_dia(s, c, fecha, facilidad):
    print("2/4 Bajando paquetes fallidos de %s (%s)..." % (fecha, facilidad))
    fallidos = pedir_paquetes(s, c.get("tipo_fallidos", "UNDELIVERABLE").strip(), fecha, facilidad)
    print("    %d fallidos." % len(fallidos))
    print("3/4 Bajando paquetes Out for delivery...")
    en_ruta = pedir_paquetes(s, c.get("tipo_en_ruta", "IN_PROGRESS").strip(), fecha, facilidad)
    print("    %d en ruta sin entregar." % len(en_ruta))
    return fallidos, en_ruta


def main():
    c = leer_config()
    tz = zona_horaria(c.get("zona_horaria", "America/Chicago").strip())
    fecha_cfg = c.get("fecha", "").strip()
    hoy = datetime.now(tz)
    fecha = fecha_cfg or hoy.strftime("%Y-%m-%d")
    facilidad = c.get("facilidad", "HSV").strip()

    s = requests.Session()
    s.headers.update({
        "Accept": "application/json",
        "Content-Type": "application/json",
        "x-client-type": "WEB",
        "Origin": BASE,
        "Referer": BASE + "/bi/dashboard",
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36"),
    })

    print("1/4 Iniciando sesion en SpeedX...")
    iniciar_sesion(s, c)
    print("    Sesion iniciada.")

    fallidos, en_ruta = bajar_dia(s, c, fecha, facilidad)

    # Si no pusiste fecha y hoy aun no hay nada (ej. de madrugada), prueba con ayer.
    if not fecha_cfg and not fallidos and not en_ruta:
        ayer = (hoy - timedelta(days=1)).strftime("%Y-%m-%d")
        print("\n    Hoy no hay datos todavia. Probando con ayer (%s)..." % ayer)
        fallidos, en_ruta = bajar_dia(s, c, ayer, facilidad)
        if fallidos or en_ruta:
            fecha = ayer

    print("4/4 Guardando Excel...")
    ruta = construir_excel(fallidos, en_ruta, fecha, tz, os.path.join(AQUI, "salida"))
    print("\nListo. Archivo: " + ruta)
    print("5/5 Cargando automáticamente los Excel pendientes en Retorno...")
    from retorno_auto import sincronizar_pendientes
    sincronizar_pendientes(AQUI)
    print("[RETORNO] Carga finalizada. La app recibe los datos desde su nube.")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except requests.RequestException as e:
        print("\n[ERROR de conexion] " + str(e))
        sys.exit(1)
    except Exception:
        print("\n[ERROR inesperado]")
        traceback.print_exc()
        sys.exit(1)
