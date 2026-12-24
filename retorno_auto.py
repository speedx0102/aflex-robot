# -*- coding: utf-8 -*-
"""Puente local Archuvo -> Retorno. No usa service_role ni cambia el esquema."""
import argparse
import configparser
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime
from urllib.parse import urlparse

import requests
from openpyxl import load_workbook

BASE = Path(__file__).resolve().parent
VERSION = "archuvo-v1"
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def texto(value):
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()


def area(ruta):
    value = texto(ruta).upper()
    match = re.search(r"([A-Z]{2,5}\d{3})", value)
    if match:
        return match[1]
    match = re.search(r"([A-Z]{2,5})-?MIX", value)
    if match:
        return match[1] + "-MIX"
    match = re.search(r"-([A-Z]{3,5})-", value)
    return match[1] + "-OTROS" if match else "SIN AREA"


def leer_excel(datos, nombre):
    """Lee las DOS hojas; Resumen fija la fecha de ruta, no la hora de descarga."""
    wb = load_workbook(io.BytesIO(datos), read_only=True, data_only=True)
    try:
        if not {"Fallidos", "Out for delivery", "Resumen"} <= set(wb.sheetnames):
            raise ValueError("No es un Excel de Archuvo: faltan Fallidos, Out for delivery o Resumen.")
        resumen = dict((texto(r[0]), r[1]) for r in wb["Resumen"].values if len(r) >= 2)
        fecha = resumen.get("Fecha de entrega")
        if isinstance(fecha, (datetime, date)):
            fecha = fecha.strftime("%Y-%m-%d")
        fecha = texto(fecha)
        date.fromisoformat(fecha)
        if len(fecha) != 10:
            raise ValueError("Fecha de entrega inválida en Resumen.")
        unicos, cantidad = {}, 0
        for hoja in ("Fallidos", "Out for delivery"):
            rows = iter(wb[hoja].values)
            headers = [texto(v) for v in next(rows, ())]
            required = {"Tracking", "Estado", "Conductor", "Ruta", "Ultimo evento (hora local)"}
            if not required <= set(headers):
                raise ValueError("Columnas incompletas en " + hoja)
            for numero, values in enumerate(rows, 2):
                if not any(v is not None and v != "" for v in values):
                    continue
                r = dict(zip(headers, values))
                tracking = texto(r.get("Tracking")).upper()
                if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{7,99}", tracking):
                    raise ValueError("Tracking inválido en %s, fila %d. No se omitió." % (hoja, numero))
                status = texto(r.get("Estado"))
                if not status:
                    raise ValueError("Estado vacío en %s, fila %d." % (hoja, numero))
                event = r.get("Ultimo evento (hora local)")
                if isinstance(event, datetime):
                    event = event.strftime("%Y-%m-%d %H:%M:%S")
                event = texto(event)
                if event:
                    datetime.strptime(event, "%Y-%m-%d %H:%M:%S")
                ruta = texto(r.get("Ruta"))
                rec = {
                    "tracking": tracking, "status": status,
                    "driver": texto(r.get("Conductor")) or "SIN DRIVER",
                    "area": area(ruta), "route_name": ruta,
                    "delivery_date": fecha, "first_date": fecha, "event_time": event,
                    "event_desc": texto(r.get("Motivo del fallo")),
                    "report": nombre, "source": "archuvo",
                }
                cantidad += 1
                old = unicos.get(tracking)
                if old is None or rec["event_time"] >= old["event_time"]:
                    unicos[tracking] = rec
        recs = list(unicos.values())
        meta = {
            "name": nombre, "path": nombre, "rows": len(recs),
            "source_rows": cantidad, "duplicates": cantidad - len(recs),
            "pending": sum(r["status"].lower() not in ("delivered", "vacant") for r in recs),
            "vacant": sum(r["status"].lower() == "vacant" for r in recs),
            "date_min": fecha, "date_max": fecha, "source": "archuvo",
            "source_kind": "partial_exception_snapshot",
            "sheets": ["Fallidos", "Out for delivery"],
            "loaded": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        return recs, meta
    finally:
        wb.close()


def configuracion(base=BASE):
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(Path(base) / "retorno.ini", encoding="utf-8-sig")
    if "retorno" not in cfg:
        raise ValueError("Primero ejecuta 1_CONFIGURAR_RETORNO.bat.")
    c = dict(cfg["retorno"])
    for k in ("url", "clave_publica", "correo", "clave"):
        if not c.get(k, "").strip():
            raise ValueError("Falta %s en retorno.ini. Ejecuta 1_CONFIGURAR_RETORNO.bat." % k)
    u = urlparse(c["url"])
    if u.scheme != "https" or not u.hostname or u.username or u.password or u.query or u.fragment:
        raise ValueError("La URL de Supabase debe ser HTTPS, sin credenciales ni parámetros.")
    return c


class Nube:
    def __init__(self, config):
        self.c = config
        self.url = config["url"].rstrip("/")
        self.s = requests.Session()
        self.token = None

    def login(self):
        r = self.s.post(
            self.url + "/auth/v1/token", params={"grant_type": "password"},
            headers={"apikey": self.c["clave_publica"]},
            json={"email": self.c["correo"], "password": self.c["clave"]}, timeout=30,
        )
        if r.status_code != 200:
            raise RuntimeError("Inicio de sesión rechazado (HTTP %d). Revisa la cuenta de Retorno." % r.status_code)
        self.token = r.json()["access_token"]

    def enviar(self, metodo, ruta, **kwargs):
        if not self.token:
            self.login()
        extra = kwargs.pop("headers", {})
        for intento in range(3):
            try:
                r = self.s.request(
                    metodo, self.url + ruta,
                    headers={"apikey": self.c["clave_publica"],
                             "Authorization": "Bearer " + self.token, **extra},
                    timeout=120, **kwargs,
                )
            except requests.RequestException:
                if intento == 2:
                    raise RuntimeError("Sin conexión con Retorno. El archivo queda pendiente.") from None
                time.sleep(2 ** intento)
                continue
            if r.status_code == 401 and intento < 2:
                self.login()
                continue
            if (r.status_code == 429 or r.status_code >= 500) and intento < 2:
                time.sleep(2 ** intento)
                continue
            return r
        raise RuntimeError("No se pudo completar la petición.")

    def rpc(self, nombre, payload):
        r = self.enviar("POST", "/rest/v1/rpc/" + nombre, json=payload)
        if r.status_code not in (200, 201):
            # No imprimir respuestas crudas: pueden contener datos privados.
            raise RuntimeError("%s: HTTP %d. Verifica permisos de administrador/warehouse y la base v24."
                               % (nombre, r.status_code))
        return r.json()

    def subir(self, ruta, datos):
        r = self.enviar("POST", "/storage/v1/object/return-files/" + ruta, data=datos,
                        headers={"Content-Type": MIME, "x-upsert": "false"})
        if r.status_code in (200, 201):
            return
        try:
            error = r.json()
        except ValueError:
            error = {}
        if (r.status_code == 409 or
                (r.status_code == 400 and str(error.get("statusCode")) == "409")):
            # El ID es estable por contenido: reanudar usa el mismo archivo.
            return
        raise RuntimeError("No se pudo subir el Excel (HTTP %d)." % r.status_code)


@contextmanager
def bloqueo(base):
    """Bloqueo del SO: se libera incluso si Windows cierra el proceso."""
    path = Path(base) / ".retorno.lock"
    with path.open("a+b") as f:
        f.seek(0, 2)
        if f.tell() == 0:
            f.write(b"0")
            f.flush()
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise RuntimeError("Ya hay otra sincronización en curso.") from None
        else:
            import fcntl
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise RuntimeError("Ya hay otra sincronización en curso.") from None
        try:
            yield
        finally:
            f.seek(0)
            if os.name == "nt":
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def sincronizar_archivo(path, nube, huella_contenido=False):
    datos = Path(path).read_bytes()
    digest = hashlib.sha256(datos).hexdigest()
    recs, meta = leer_excel(datos, Path(path).name)
    if not recs:
        return digest, 0
    # Mismo archivo + mismo usuario = mismo reporte incluso tras una caída.
    huella = digest
    if huella_contenido:
        # XLSX incluye horas de generación y metadatos ZIP variables.
        # En runners nuevos, los mismos paquetes deben reusar el mismo reporte.
        canonical = {"fecha": meta["date_min"],
                     "rows": sorted(recs, key=lambda r: r["tracking"])}
        canonical["rows"] = [{k: v for k, v in r.items() if k != "report"}
                             for r in canonical["rows"]]
        huella = hashlib.sha256(json.dumps(canonical, sort_keys=True, ensure_ascii=False,
                                          separators=(",", ":")).encode("utf-8")).hexdigest()
    identidad = nube.c["correo"].strip().lower() + ":" + VERSION + ":" + huella
    report_id = str(uuid.uuid5(uuid.NAMESPACE_URL, identidad))
    ruta = "reports/%s/archuvo.xlsx" % report_id
    nube.subir(ruta, datos)
    for start in range(0, len(recs), 300):
        lote = recs[start:start + 300]
        result = nube.rpc("return_import_chunk", {
            "p_id": report_id, "p_name": Path(path).name, "p_path": ruta,
            "p_meta": meta, "p_rows": lote,
        })
        if result != len(lote):
            raise RuntimeError("Importación incompleta; se reintentará el archivo.")
    nube.rpc("return_reconcile_scans", {})
    return digest, len(recs)


def sincronizar_pendientes(base=BASE, nube=None):
    base = Path(base)
    config = nube.c if nube else configuracion(base)
    destino = config["url"].rstrip("/") + "|" + config["correo"].strip().lower()
    with bloqueo(base):
        estado_path = base / ".retorno_estado.json"
        estado = json.loads(estado_path.read_text("utf-8")) if estado_path.exists() else {}
        completados = estado.setdefault(VERSION + "|" + destino, {})
        nube = nube or Nube(config)
        errores, total = 0, 0
        for path in sorted((base / "salida").glob("speedx_*.xlsx")):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest in completados:
                continue
            try:
                digest, n = sincronizar_archivo(path, nube)
                completados[digest] = {"archivo": path.name, "paquetes": n,
                                       "fecha": datetime.now().isoformat(timespec="seconds")}
                temporal = estado_path.with_suffix(".tmp")
                temporal.write_text(json.dumps(estado, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(temporal, estado_path)
                total += n
                print("[RETORNO] %s: %d paquetes cargados%s." %
                      (path.name, n, " (Excel vacío, sin reporte nuevo)" if not n else ""))
            except Exception as e:
                errores += 1
                print("[RETORNO] %s pendiente: %s" % (path.name, e))
        if errores:
            raise RuntimeError("%d archivo(s) pendientes. Ejecuta 3_VIGILAR_SALIDA.bat para reintentar." % errores)
        return total


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--vigilar", action="store_true", help="Revisar salida cada 30 segundos.")
    p.add_argument("--comprobar", type=Path, help="Leer Excel sin enviar datos ni usar credenciales.")
    args = p.parse_args()
    if args.comprobar:
        recs, meta = leer_excel(args.comprobar.read_bytes(), args.comprobar.name)
        print("Fecha: %s; %d filas; %d paquetes únicos; %d duplicadas." %
              (meta["date_min"], meta["source_rows"], len(recs), meta["duplicates"]))
        return
    while True:
        try:
            sincronizar_pendientes()
        except Exception as e:
            print("[ERROR] " + str(e))
            if not args.vigilar:
                sys.exit(1)
        if not args.vigilar:
            return
        time.sleep(30)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nVigilancia detenida.")
