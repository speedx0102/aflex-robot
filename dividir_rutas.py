# -*- coding: utf-8 -*-
"""Divide las rutas del día por código postal en SpeedX POS y les pone nombre con los últimos dígitos del ZIP.

Hace lo mismo que la pantalla «Delivery Route → Split» de SpeedX POS:
  1. Lista las rutas de la fecha (Driver Route Management → Delivery Route).
  2. Para cada ruta sin dividir, agrupa sus paquetes por código postal (un grupo por ZIP, de menor a mayor).
  3. La divide (POST /dms-api/route/<id>/split?autoOptimize=true): SpeedX crea las sub-rutas :A, :B, :C…
  4. Renombra cada sub-ruta con los últimos dígitos de sus ZIP: «1022-HSV002-batch8427:A 756».

MODO=vista_previa (por defecto) no cambia nada en SpeedX: solo muestra el plan.
MODO=dividir hace la división y los nombres.

Variables:
  FACILIDAD     estación de SpeedX (HSV, BHM, MEM, TCL)
  FECHA_RUTAS   YYYY-MM-DD (vacío = hoy en Alabama)
  DIGITOS       cuántos dígitos finales del ZIP van en el nombre (por defecto 3)
  MIN_PAQUETES  un ZIP con menos paquetes que esto se une al ZIP más cercano (0 = nunca se une)
"""
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ZONA = "America/Chicago"
REFERER = "/dms/route/delivery"


# ------------------------------------------------------------------ plan (sin red)
def zip5(v):
    m = re.search(r"\d{5}", str(v or ""))
    return m.group(0) if m else ""


def etiqueta(zips, digitos=3):
    """['35756'] -> '756' · ['35611','35613'] -> '611 y 613' · ['35611','35613','35671'] -> '611, 613 y 671'."""
    partes = [z[-digitos:] for z in sorted(zips)]
    if len(partes) <= 1:
        return "".join(partes)
    return ", ".join(partes[:-1]) + " y " + partes[-1]


def _centro(items):
    pts = [(i["lat"], i["lng"]) for i in items if i.get("lat") and i.get("lng")]
    if not pts:
        return None
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def _dist(a, b):
    if not a or not b:
        return float("inf")
    return math.hypot(a[0] - b[0], (a[1] - b[1]) * math.cos(math.radians(a[0])))


def planear(items, digitos=3, min_paquetes=0):
    """Agrupa los paquetes de una ruta por ZIP.

    Devuelve una lista de grupos ordenada por ZIP: [{'zips': [...], 'trackings': [...], 'etiqueta': '756'}].
    Paquetes sin ZIP se suman al grupo más grande (SpeedX no permite dejarlos fuera).
    Con min_paquetes > 0, un ZIP pequeño se une al grupo con el centro geográfico más cercano.
    """
    por_zip, sin_zip = {}, []
    for it in items:
        t = it.get("trackingNo")
        if not t:
            continue
        z = zip5(it.get("zipCode")) or zip5(it.get("address"))
        (por_zip.setdefault(z, []) if z else sin_zip).append(it)
    grupos = [{"zips": [z], "items": its} for z, its in sorted(por_zip.items())]
    if min_paquetes and len(grupos) > 1:
        while True:
            chicos = [g for g in grupos if len(g["items"]) < min_paquetes]
            if not chicos or len(grupos) == 1:
                break
            g = min(chicos, key=lambda x: len(x["items"]))
            otros = [o for o in grupos if o is not g]
            c = _centro(g["items"])
            destino = min(otros, key=lambda o: (_dist(c, _centro(o["items"])), -len(o["items"])))
            destino["zips"] = sorted(destino["zips"] + g["zips"])
            destino["items"] += g["items"]
            grupos.remove(g)
        grupos.sort(key=lambda g: g["zips"][0])
    if sin_zip and grupos:
        max(grupos, key=lambda g: len(g["items"]))["items"] += sin_zip
    elif sin_zip:
        grupos = [{"zips": [], "items": sin_zip}]
    return [{"zips": g["zips"], "trackings": [i["trackingNo"] for i in g["items"]],
             "etiqueta": etiqueta(g["zips"], digitos)} for g in grupos]


def ya_tiene_etiqueta(nombre):
    """'1022-HSV002-batch8427:A 756' -> True · '1022-HSV002-batch8427:A' -> False."""
    return bool(re.search(r"(:[A-Z]{1,2}|batch\d+)\s+\S", nombre or ""))


def nombre_nuevo(nombre, etq):
    return "%s %s" % (nombre.strip(), etq) if etq else nombre.strip()


# ------------------------------------------------------------------ SpeedX
def _ok(r, que):
    if r.status_code != 200:
        raise RuntimeError("SpeedX %s: HTTP %d." % (que, r.status_code))
    j = r.json()
    if not isinstance(j, dict) or str(j.get("code")) != "200":
        raise RuntimeError("SpeedX %s: %s" % (que, (j or {}).get("msg") or (j or {}).get("message") or "respuesta no reconocida"))
    return j.get("data")


class SpeedX:
    def __init__(self, s, base, facilidad):
        self.s, self.base, self.fac = s, base, facilidad
        self.s.headers["Referer"] = base + REFERER

    def rutas(self, fecha):
        fin = (datetime.strptime(fecha, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()
        out, page = [], 1
        while True:
            d = _ok(self.s.get(self.base + "/dms-api/route/list", timeout=60, params={
                "startTime": fecha, "endTime": fin, "sidx": "id", "order": "desc",
                "facilityCode": self.fac, "size": 100, "page": page}), "lista de rutas")
            cont = (d or {}).get("content") or []
            out += cont
            if len(cont) < 100 or page >= 20:
                return out
            page += 1

    def detalle(self, rid):
        return _ok(self.s.get(self.base + "/dms-api/route/detail", timeout=120,
                              params={"routeId": rid, "plaintext": "false"}), "detalle de ruta")

    def dividir(self, rid, grupos):
        return _ok(self.s.post(self.base + "/dms-api/route/%s/split" % rid, params={"autoOptimize": "true"},
                               json=[g["trackings"] for g in grupos], timeout=180), "dividir ruta")

    def renombrar(self, rid, nombre):
        _ok(self.s.put(self.base + "/dms-api/route/%s/name" % rid, json={"name": nombre}, timeout=60), "renombrar ruta")


# ------------------------------------------------------------------ proceso
def es_candidata(r):
    """Ruta madre del día que aún no se dividió ni salió."""
    return (not r.get("alias") and ":" not in (r.get("name") or "") and not r.get("driverId")
            and (r.get("statStatus") in (None, "", "NO_START")) and (r.get("total") or r.get("parcelCount") or 0) > 0)


def procesar(sx, fecha, modo="vista_previa", digitos=3, min_paquetes=0, dormir=time.sleep, log=print):
    rutas = sx.rutas(fecha)
    filas = []
    for r in rutas:
        nombre, rid = r.get("name") or "", r.get("id")
        if r.get("alias") and ":" in nombre and not ya_tiene_etiqueta(nombre):
            # Sub-ruta creada a mano (o en una corrida anterior) que todavía no tiene nombre de ZIP.
            d = sx.detalle(rid)
            g = planear(d.get("items") or [], digitos)
            etq = etiqueta(sorted({z for x in g for z in x["zips"]}), digitos)
            filas.append({"ruta": nombre, "accion": "renombrar", "nuevo": nombre_nuevo(nombre, etq),
                          "paquetes": len(d.get("items") or [])})
            if modo == "dividir" and etq:
                sx.renombrar(rid, nombre_nuevo(nombre, etq)); dormir(0.5)
            continue
        if not es_candidata(r):
            continue
        d = sx.detalle(rid)
        if d.get("splittable") is False or (d.get("routeStatus") not in (None, "", "NEW")):
            filas.append({"ruta": nombre, "accion": "omitida (SpeedX no permite dividirla)", "nuevo": "", "paquetes": r.get("total")})
            continue
        grupos = planear(d.get("items") or [], digitos, min_paquetes)
        if len(grupos) <= 1:
            nuevo = nombre_nuevo(nombre, grupos[0]["etiqueta"] if grupos else "")
            filas.append({"ruta": nombre, "accion": "un solo ZIP: solo nombre", "nuevo": nuevo,
                          "paquetes": len(d.get("items") or [])})
            if modo == "dividir" and nuevo != nombre:
                sx.renombrar(rid, nuevo); dormir(0.5)
            continue
        letras = [chr(ord("A") + i) for i in range(len(grupos))]
        for letra, g in zip(letras, grupos):
            filas.append({"ruta": nombre, "accion": "dividir", "nuevo": "%s:%s %s" % (nombre, letra, g["etiqueta"]),
                          "paquetes": len(g["trackings"]), "zips": g["zips"]})
        if modo != "dividir":
            continue
        subs = sx.dividir(rid, grupos) or []
        dormir(1.0)
        # Nombre según los ZIP que de verdad quedaron en cada sub-ruta (no según el orden de la respuesta).
        for sub in subs:
            dd = sx.detalle(sub["id"])
            zs = sorted({zip5(i.get("zipCode")) for i in dd.get("items") or [] if zip5(i.get("zipCode"))})
            etq = etiqueta(zs, digitos)
            base = sub.get("name") or "%s:%s" % (nombre, sub.get("alias") or "")
            sx.renombrar(sub["id"], nombre_nuevo(base, etq))
            log("  %s → %s (%d paquetes)" % (base, nombre_nuevo(base, etq), len(dd.get("items") or [])))
            dormir(0.5)
    return filas


def fecha_hoy():
    return datetime.now(ZoneInfo(ZONA)).date().isoformat()


def main():
    import sync_archuvo_nube as base
    import sync_speedx as sxm
    fac = (os.environ.get("FACILIDAD") or "HSV").strip().upper()
    fecha = (os.environ.get("FECHA_RUTAS") or "").strip() or fecha_hoy()
    datetime.strptime(fecha, "%Y-%m-%d")
    modo = (os.environ.get("MODO") or "vista_previa").strip()
    digitos = int(os.environ.get("DIGITOS") or 3)
    minimo = int(os.environ.get("MIN_PAQUETES") or 0)
    if not 2 <= digitos <= 5:
        raise ValueError("DIGITOS debe ser entre 2 y 5.")
    s = base.sesion_speedx()
    sxm.iniciar_sesion(s, {"usuario": base.requerido("SPEEDX_USUARIO").strip(), "clave": base.requerido("SPEEDX_CLAVE"),
                           "facilidad_login": (os.environ.get("FACILIDAD_LOGIN") or "LAX").strip().upper()})
    print("%s · rutas del %s · modo %s · %d dígitos%s" % (fac, fecha, modo, digitos,
          " · ZIP con menos de %d paquetes se une al más cercano" % minimo if minimo else ""))
    filas = procesar(SpeedX(s, sxm.BASE, fac), fecha, modo, digitos, minimo)
    if not filas:
        print("No hay rutas por dividir ni por nombrar en esa fecha.")
    for f in filas:
        print("%-38s %-36s %5s  %s" % (f["ruta"], f["accion"], f["paquetes"], f["nuevo"]))
    out = os.environ.get("GITHUB_STEP_SUMMARY")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write("## Dividir rutas por código postal · %s · %s · %s\n\n" % (fac, fecha,
                     "**HECHO en SpeedX**" if modo == "dividir" else "vista previa (no se cambió nada)"))
            fh.write("| Ruta | Acción | Paquetes | Nombre nuevo |\n|---|---|---:|---|\n")
            for f in filas:
                fh.write("| %s | %s | %s | %s |\n" % (f["ruta"], f["accion"], f["paquetes"], f["nuevo"]))
            if not filas:
                fh.write("| — | No hay rutas por dividir | | |\n")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("[ERROR] %s" % e)
        sys.exit(1)
