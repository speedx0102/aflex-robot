# -*- coding: utf-8 -*-
"""Descarga el Route Parcel de ayer en Alabama desde SpeedX POS y lo carga en Retorno v28."""
import json
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import sync_archuvo_nube as base
import sync_speedx as sx
from retorno_auto import Nube
from route_parcel_nube import SinRutas, cargar_route_parcel, leer_route_parcel


REPORTE_TIPO = "REPORT_ROUTE_PARCELS"
# Estación de SpeedX de esta operación (HSV, MEM, TCL, BHM...). Se cambia con la variable de entorno FACILIDAD.
FACILIDAD = (os.environ.get("FACILIDAD") or "HSV").strip().upper()
FACILIDAD_LOGIN = (os.environ.get("FACILIDAD_LOGIN") or "LAX").strip().upper()
CLAVES_URL = ("url", "fileUrl", "file_url", "downloadUrl", "download_url", "filePath", "ossUrl", "link", "path")
ESTADOS_OK = {"SUCCESS", "SUCCEEDED", "COMPLETED", "COMPLETE", "FINISHED", "DONE"}
# Días hacia atrás que se revisan en cada corrida, además de ayer (0 = no revisar)
DIAS_RECUPERAR = int(os.environ.get("DIAS_RECUPERAR") or 4)
ESTADOS_ERROR = {"FAIL", "FAILED", "ERROR"}


def _motivo(r):
    """Mensaje que manda SpeedX con el error (sin datos de la cuenta), para saber por qué falló."""
    try:
        j = r.json()
        m = j.get("msg") or j.get("message") or j.get("error") if isinstance(j, dict) else None
        if m:
            return " " + str(m)[:200]
    except ValueError:
        pass
    t = (r.text or "").strip().replace("\n", " ")
    return (" " + t[:200]) if t else ""


def json_ok(r, que):
    if r.status_code != 200:
        raise RuntimeError("SpeedX %s: HTTP %d.%s" % (que, r.status_code, _motivo(r)))
    try:
        j = r.json()
    except ValueError:
        raise RuntimeError("SpeedX %s: respuesta no es JSON." % que) from None
    if not isinstance(j, dict) or str(j.get("code")) != "200":
        raise RuntimeError("SpeedX %s: respuesta no reconocida." % que)
    return j


def listar_tareas(s):
    """Últimas 20 tareas de Centro de Descarga > Reporte DMS (más recientes primero)."""
    r = s.get(sx.BASE + "/dms-api/report-task", params={"sidx": "id", "order": "desc", "size": 20, "page": 1}, timeout=60)
    j = json_ok(r, "lista de reportes")
    data = j.get("data")
    content = data.get("content") if isinstance(data, dict) else None
    if not isinstance(content, list):
        raise RuntimeError("SpeedX lista de reportes: estructura desconocida.")
    return [x for x in content if isinstance(x, dict)]


def es_route_parcel(t):
    return "ROUTE_PARCEL" in json.dumps(t, ensure_ascii=False).upper().replace(" ", "_")


def estado_de(t):
    for k in ("status", "state", "taskStatus"):
        v = t.get(k)
        if isinstance(v, str):
            return v.strip().upper()
    return ""


def crear_tarea(s, fecha):
    """Equivale a Ruta de Entrega > Descarga de Lote > Descargar Todo, con ese día."""
    cuerpo = {"condition": {"startTime": fecha, "endTime": fecha, "facilityCode": FACILIDAD}}
    # SpeedX a veces rechaza la tarea un momento (HTTP 400/5xx, p. ej. si hay otro reporte generándose): se reintenta.
    for intento in range(4):
        r = s.post(sx.BASE + "/dms-api/report-task", params={"type": REPORTE_TIPO}, json=cuerpo, timeout=60)
        if r.status_code == 200 or intento == 3 or (r.status_code < 500 and r.status_code != 400):
            break
        print("AVISO: SpeedX no aceptó el reporte (HTTP %d).%s Reintento en %d s." % (r.status_code, _motivo(r), 45 * (intento + 1)))
        dormir_reintento(45 * (intento + 1))
    json_ok(r, "crear reporte")


def dormir_reintento(seg):
    time.sleep(seg)


def _textos(x):
    """Todos los textos de la tarea, también los anidados."""
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from _textos(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from _textos(v)


def url_de(t):
    """En el video, el ícono de descarga apunta a un enlace temporal de Azure Blob (.xlsx con firma)."""
    urls = [v for v in _textos(t) if v.startswith("http")]
    for u in urls:
        if ".xlsx" in u.split("?")[0].lower():
            return u
    return urls[0] if urls else None


def clave_tarea(t):
    return t.get("id", t.get("createdAt"))


def bajar_url(url):
    """El enlace ya trae su firma: se pide SIN las cabeceras ni cookies de SpeedX (Azure las rechaza)."""
    import requests
    return requests.get(url, timeout=300)


def descargar_route_parcel(s, fecha, carpeta, espera=10, intentos=90, dormir=time.sleep, bajar=None):
    """Crea el reporte del día en SpeedX, espera a que termine y baja el Excel.

    Pasos confirmados en el video de SpeedX POS: POST report-task?type=REPORT_ROUTE_PARCELS y
    consulta de report-task hasta que la tarea termina. El enlace de descarga se busca en la propia tarea;
    si SpeedX lo entrega de otra forma, el error muestra los NOMBRES de campos (no valores) para ajustarlo.
    """
    antes = {clave_tarea(t) for t in listar_tareas(s)}
    crear_tarea(s, fecha)
    nueva = None
    for _ in range(intentos):
        dormir(espera)
        for t in listar_tareas(s):
            if clave_tarea(t) not in antes and es_route_parcel(t):
                nueva = t
                break
        if nueva:
            est = estado_de(nueva)
            if est in ESTADOS_ERROR:
                raise RuntimeError("SpeedX no pudo generar el Route Parcel (estado %s)." % est)
            if est in ESTADOS_OK:
                break
            nueva = None  # sigue pendiente
    if not nueva:
        raise RuntimeError("El Route Parcel no terminó a tiempo (%d s)." % (espera * intentos))
    url = url_de(nueva)
    if not url:
        raise RuntimeError("Reporte listo pero sin enlace reconocible. Campos de la tarea: %s" % sorted(nueva.keys()))
    r = (bajar or bajar_url)(url)
    if r.status_code != 200 or len(r.content) < 1000 or r.content[:2] != b"PK":
        raise RuntimeError("La descarga del Excel falló (HTTP %d)." % r.status_code)
    ruta = Path(carpeta) / ("route_parcel_%s.xlsx" % fecha)
    ruta.write_bytes(r.content)
    return str(ruta)


def comprobar_admin(nube):
    r = nube.enviar("GET", "/auth/v1/user")
    uid = r.json()["id"] if r.status_code == 200 else None
    if not uid:
        raise RuntimeError("No se pudo validar la cuenta de Retorno.")
    r = nube.enviar("GET", "/rest/v1/return_profiles", params={"select": "role,access", "id": "eq." + uid})
    p = r.json() if r.status_code == 200 else []
    if not p or p[0].get("access") != "active" or p[0].get("role") != "admin":
        raise RuntimeError("La cuenta Sync debe estar activa y ser ADMINISTRADOR (warehouse no puede confirmar cargas).")


def entregados_speedx(s, fecha):
    """Paquetes entregados ese día en las rutas con driver, según SpeedX POS (Ruta de Entrega)."""
    fin = (date.fromisoformat(fecha) + timedelta(days=1)).isoformat()
    total = 0
    for page in range(1, 21):
        r = s.get(sx.BASE + "/dms-api/route/list", timeout=60, params={
            "startTime": fecha, "endTime": fin, "sidx": "id", "order": "desc",
            "facilityCode": FACILIDAD, "size": 100, "page": page})
        data = json_ok(r, "lista de rutas").get("data")
        content = data.get("content") if isinstance(data, dict) else None
        if not isinstance(content, list):
            raise RuntimeError("SpeedX lista de rutas: estructura desconocida.")
        for x in content:
            # El rango llega hasta el día siguiente: solo cuentan las rutas de este día (igual que el portal)
            if str(x.get("deliverDate") or fecha) == fecha and str(x.get("driver") or "").strip():
                total += int((x.get("progress") or {}).get("success") or 0)
        if len(content) < 100:
            break
    return total


def asignados_retorno(nube, fecha):
    """Paquetes de rutas de ese día que ya tiene la app (misma consulta que usa AFLEX Managers Portal)."""
    j = nube.rpc("return_portal_drivers", {"p_dia": fecha})
    if not isinstance(j, dict) or not isinstance(j.get("drivers"), list):
        raise RuntimeError("Retorno no devolvió la lista de drivers del %s." % fecha)
    return sum(int(d.get("asignados") or 0) for d in j["drivers"])


def dias_incompletos(s, nube, fecha, dias=DIAS_RECUPERAR):
    """Días anteriores a `fecha` cuyas rutas no llegaron a la app (la carga de ese día falló o nunca corrió).

    Un día está incompleto si la app tiene menos del 90 % de lo que SpeedX dice que se entregó.
    """
    faltan = []
    for n in range(dias, 0, -1):
        d = (date.fromisoformat(fecha) - timedelta(days=n)).isoformat()
        try:
            hechos, hay = entregados_speedx(s, d), asignados_retorno(nube, d)
        except RuntimeError as e:
            print("AVISO: no se pudo comprobar el %s: %s" % (d, e))
            continue
        if hechos and hay < hechos * 0.9:
            print("Día incompleto: %s (SpeedX entregó %d, la app tiene %d)." % (d, hechos, hay))
            faltan.append(d)
    return faltan


def recuperar(s, nube, fecha, carpeta):
    """Carga los días incompletos en modo «solo nómina»: ponen las rutas de los drivers sin tocar retornos.

    (Cargar un día viejo después de uno nuevo en modo normal podría reabrir retornos ya cerrados.)
    Devuelve las fechas que no se pudieron recuperar.
    """
    fallaron = []
    for d in dias_incompletos(s, nube, fecha):
        try:
            res = cargar_route_parcel(descargar_route_parcel(s, d, carpeta), nube, solo_nomina=True)
            print("Recuperado %s: %d filas (solo nómina)." % (d, res["filas"]))
        except Exception as e:
            print("[ERROR] No se pudo recuperar el %s: %s" % (d, e))
            fallaron.append(d)
    return fallaron


def confirmar_sin_rutas(s, fecha):
    """El Excel llegó vacío. Solo se acepta si la lista de rutas de SpeedX tampoco tiene entregas de ese día."""
    hechos = entregados_speedx(s, fecha)
    if hechos:
        raise RuntimeError("SpeedX mandó el Route Parcel vacío, pero el %s tiene %d entregas. Se reintenta en la próxima corrida."
                           % (fecha, hechos))
    print("AVISO: el %s no tuvo entregas en SpeedX; no hay nada que cargar." % fecha)


def main():
    fecha = base.fecha_objetivo()
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and os.environ.get("FECHA_MANUAL"):
        fecha = os.environ["FECHA_MANUAL"].strip()
        date.fromisoformat(fecha)
    solo_nomina = os.environ.get("SOLO_NOMINA", "").strip().lower() == "true"
    nube = Nube(base.cuenta_retornos())
    nube.login()
    comprobar_admin(nube)
    print("Fecha de ruta: %s." % fecha)
    s = base.sesion_speedx()
    sx.iniciar_sesion(s, {"usuario": base.requerido("SPEEDX_USUARIO").strip(),
                          "clave": base.requerido("SPEEDX_CLAVE"), "facilidad_login": FACILIDAD_LOGIN})
    carpeta = Path(__file__).resolve().parent / "salida"
    carpeta.mkdir(exist_ok=True)
    manual = bool(os.environ.get("FECHA_MANUAL", "").strip())
    try:
        ruta = descargar_route_parcel(s, fecha, carpeta)
    except RuntimeError as e:
        # Que falle ayer no impide recuperar los días anteriores; la próxima corrida recupera este.
        if not manual:
            recuperar(s, nube, fecha, carpeta)
        raise e
    try:
        res = cargar_route_parcel(ruta, nube, solo_nomina=solo_nomina)
    except SinRutas:
        fallaron = [] if manual else recuperar(s, nube, fecha, carpeta)
        confirmar_sin_rutas(s, fecha)
        if fallaron:
            raise RuntimeError("Quedaron días sin recuperar: " + ", ".join(fallaron))
        return
    print("Finalizado: %d filas. Por retornar ahora: %s. Cerradas por SpeedX: %s. Cerradas por recepción: %s."
          % (res["filas"], res.get("open_debts"), res.get("closed_sort_center"), res.get("closed_warehouse")))
    if res.get("unknown_rows"):
        print("AVISO: %s filas con estado desconocido: %s" % (res["unknown_rows"], res.get("unknown_status")))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## Route Parcel → Retorno v28\n\n- Fecha de ruta: `%s`\n- Filas: %d\n- Por retornar ahora: %s\n"
                    % (fecha, res["filas"], res.get("open_debts")))
    fallaron = [] if manual else recuperar(s, nube, fecha, carpeta)
    if fallaron:
        raise RuntimeError("Quedaron días sin recuperar: " + ", ".join(fallaron))


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--comprobar":
            f, d = leer_route_parcel(Path(sys.argv[2]).read_bytes())
            print("%d filas válidas, %d duplicadas." % (len(f), d))
        else:
            main()
    except Exception as e:
        print("[ERROR] %s" % e)
        sys.exit(1)
