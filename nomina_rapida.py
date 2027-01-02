"""Nómina al día sin esperar a la madrugada, y auditoría de días anteriores.

MODO=intradia (cada 2 horas): baja el Route Parcel de HOY y lo carga en «solo nómina» (no crea ni cierra
retornos). Así Pagos muestra lo entregado del día casi en vivo.

MODO=auditar: para cada día de los últimos DIAS días (sin hoy) compara los paquetes entregados (DELIVERED) que
dice SpeedX con lo que tiene la nómina de la app, driver por driver. Si CORREGIR=true, vuelve a cargar en
«solo nómina» los días que no cuadran. Las facturas ya pagadas conservan sus importes.
Corre sola cada madrugada (10 días, corrigiendo): así entran los paquetes de una ruta que se entregaron días después.
Si el reporte de SpeedX trae mucho menos que la app (llegó incompleto), ese día no se toca y la corrida queda en rojo.

En ambos modos el Excel que se sube a la nube se borra después de cargarlo, para no llenar el almacenamiento
(los datos ya quedaron en la base). Repo público: nunca se imprimen nombres ni trackings, solo cantidades.
"""
import os
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import sync_archuvo_nube as base
import sync_speedx as sx
from retorno_auto import Nube
from route_parcel_nube import SinRutas, cargar_route_parcel, leer_route_parcel
from sync_route_parcel import FACILIDAD_LOGIN, comprobar_admin, confirmar_sin_rutas, descargar_route_parcel


MINIMO_REPORTE = 0.9  # con menos que esto de lo que ya tiene la app, el reporte se toma por incompleto


def hoy_local():
    return datetime.now(ZoneInfo(base.ZONA)).date()


def norm(d):
    return re.sub(r"\s+", " ", str(d or "")).strip().lower()


def entregados_por_driver(path, fecha):
    filas, _ = leer_route_parcel(Path(path).read_bytes())
    vistos, c = set(), Counter()
    for f in filas:
        if str(f["status"]).upper() != "DELIVERED" or f["date"] != fecha:
            continue
        k = (f["tracking"], norm(f["driver"]))
        if k in vistos:
            continue
        vistos.add(k)
        c[norm(f["driver"])] += 1
    return c


def nomina_app(nube, desde):
    """Paquetes entregados que ya tiene la app, por FECHA DE RUTA y driver.

    Desde la v83 las facturas cuentan por Complete Time, así que return_pay_state ya no sirve para comparar con el
    Route Parcel (que viene por fecha de ruta). Esta función de la base sí agrupa por fecha de ruta.
    """
    filas = nube.rpc("return_pay_entregados_ruta", {"p_from": desde})
    if not isinstance(filas, list):
        raise RuntimeError("return_pay_entregados_ruta no devolvió filas.")
    por = {}
    for r in filas:
        d = str(r.get("route_date") or "")[:10]
        por.setdefault(d, Counter())[norm(r.get("driver"))] += int(r.get("packages") or 0)
    return por


def borrar_archivo(nube, ruta):
    """Borra el Excel ya cargado (los datos quedan en la base). Si no se puede, solo avisa."""
    r = nube.enviar("DELETE", "/storage/v1/object/return-files", json={"prefixes": [ruta]})
    if r.status_code not in (200, 204):
        print("AVISO: no se pudo borrar el archivo de la carga (HTTP %d)." % r.status_code)


def ruta_subida(nube, path):
    # Misma regla que cargar_route_parcel para saber dónde quedó el archivo
    import hashlib
    import uuid
    from route_parcel_nube import VERSION
    datos = Path(path).read_bytes()
    rid = str(uuid.uuid5(uuid.NAMESPACE_URL, nube.c["correo"].strip().lower() + ":" + VERSION + ":"
                         + hashlib.sha256(datos).hexdigest()))
    return "reports/%s/%s" % (rid, re.sub(r"[^a-zA-Z0-9._-]", "_", Path(path).name))


def cargar_y_limpiar(nube, path):
    res = cargar_route_parcel(path, nube, solo_nomina=True)
    borrar_archivo(nube, ruta_subida(nube, path))
    return res


def resumen(lineas):
    out = os.environ.get("GITHUB_STEP_SUMMARY")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write("\n".join(lineas) + "\n")


def main():
    modo = (os.environ.get("MODO") or "intradia").strip().lower()
    nube = Nube(base.cuenta_retornos())
    nube.login()
    comprobar_admin(nube)
    s = base.sesion_speedx()
    sx.iniciar_sesion(s, {"usuario": base.requerido("SPEEDX_USUARIO").strip(),
                          "clave": base.requerido("SPEEDX_CLAVE"), "facilidad_login": FACILIDAD_LOGIN})
    carpeta = Path(__file__).resolve().parent / "salida"
    carpeta.mkdir(exist_ok=True)

    if modo == "intradia":
        fecha = hoy_local().isoformat()
        path = descargar_route_parcel(s, fecha, carpeta)
        try:
            res = cargar_y_limpiar(nube, path)
        except SinRutas:
            confirmar_sin_rutas(s, fecha)
            return 0
        print("Nómina de hoy (%s) actualizada: %d filas." % (fecha, res["filas"]))
        resumen(["## Nómina de hoy %s" % fecha, "- Filas cargadas (solo nómina): %d" % res["filas"]])
        return 0

    dias = int(os.environ.get("DIAS") or 35)
    corregir = (os.environ.get("CORREGIR") or "false").strip().lower() == "true"
    hoy = hoy_local()
    desde = (hoy - timedelta(days=dias)).isoformat()
    app = nomina_app(nube, desde)
    tabla = ["## Auditoría de nómina (%d días)%s" % (dias, " · corrigiendo" if corregir else " · solo revisar"), "",
             "| Día | SpeedX entregados | App antes | Drivers con diferencia | Estado |", "|---|---:|---:|---:|---|"]
    malos = fallos = 0
    for n in range(dias, 0, -1):
        d = (hoy - timedelta(days=n)).isoformat()
        try:
            path = descargar_route_parcel(s, d, carpeta)
            sxc = entregados_por_driver(path, d)
        except SinRutas:
            try:  # feriado: solo es normal si SpeedX tampoco tiene entregas ni la app tiene paquetes ese día
                confirmar_sin_rutas(s, d)
                if app.get(d):
                    raise RuntimeError("la app sí tiene paquetes ese día")
                tabla.append("| %s | 0 | 0 | 0 | sin rutas |" % d)
            except Exception as e:
                fallos += 1
                print("%s: Route Parcel vacío (%s)." % (d, str(e)[:120]))
                tabla.append("| %s | — | — | — | reporte vacío, revisar |" % d)
            continue
        except Exception as e:  # un día que no baja no detiene la auditoría
            fallos += 1
            print("%s: no se pudo bajar el Route Parcel (%s)." % (d, str(e)[:120]))
            tabla.append("| %s | — | — | — | no se pudo bajar |" % d)
            continue
        ap = app.get(d, Counter())
        difs = sum(1 for k in set(sxc) | set(ap) if sxc.get(k, 0) != ap.get(k, 0))
        estado = "OK"
        if difs:
            malos += 1
            estado = "no cuadra"
            if corregir and sum(sxc.values()) < sum(ap.values()) * MINIMO_REPORTE:
                fallos += 1
                estado = "reporte incompleto, no se tocó"
            elif corregir:
                try:
                    cargar_y_limpiar(nube, path)
                    estado = "corregido"
                except Exception as e:
                    fallos += 1
                    estado = "no se pudo corregir"
                    print("%s: no se pudo recargar (%s)." % (d, str(e)[:120]))
        print("%s · SpeedX %d · app %d · drivers con diferencia %d · %s"
              % (d, sum(sxc.values()), sum(ap.values()), difs, estado))
        tabla.append("| %s | %d | %d | %d | %s |" % (d, sum(sxc.values()), sum(ap.values()), difs, estado))
        try:
            os.remove(path)
        except OSError:
            pass
    if corregir and malos:
        despues = nomina_app(nube, desde)
        tabla += ["", "Después de corregir (app): " + ", ".join(
            "%s=%d" % (d, sum(despues.get(d, Counter()).values()))
            for d in [(hoy - timedelta(days=n)).isoformat() for n in range(dias, 0, -1)])]
    resumen(tabla)
    print("Días que no cuadraban: %d. Fallos: %d." % (malos, fallos))
    return 1 if fallos else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print("[ERROR] %s" % e)
        sys.exit(1)
