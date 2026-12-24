# -*- coding: utf-8 -*-
"""Tickets PPC de SpeedX (Centro de Paquetes con Problemas > Caso de Paquete de Excepción) -> Claims de Retorno.

Sube los tickets «Esperando respuesta» (WAITING_FOR_FEEDBACK) y los CLOSED. CLOSED en SpeedX = claim VENCIDO:
la base (v32) lo deja vencido aunque no estuviera en la app, y nunca se muestra con tiempo para responder.
Un «Esperando respuesta» cuyo plazo ya pasó en SpeedX también entra como vencido.
Cada ticket lleva el plazo real de SpeedX (deadline, 48 h desde su creación), la dirección, las coordenadas de
entrega, el destinatario y el tipo: DNR/Fake POD o Suspect Stolen.
"""
import hashlib
import io
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import sync_archuvo_nube as base
import sync_speedx as sx
from retorno_auto import Nube
from sync_route_parcel import comprobar_admin, json_ok

TZ = ZoneInfo("America/Chicago")
RUTA = "/dms-api/ppc/ticket"
FACILIDAD = (os.environ.get("FACILIDAD") or "HSV").strip().upper()
FACILIDAD_LOGIN = (os.environ.get("FACILIDAD_LOGIN") or "LAX").strip().upper()
TIPOS = {"SPL": "Suspect Stolen", "DNR": "DNR/Fake POD"}


def offset_texto(ahora=None):
    d = (ahora or datetime.now(TZ)).astimezone(TZ).utcoffset()
    m = int(d.total_seconds() // 60)
    return "%s%02d:%02d" % ("-" if m < 0 else "+", abs(m) // 60, abs(m) % 60)


def listar_tickets(s, desde, hasta, tam=100, dormir=time.sleep):
    """Todas las páginas del listado en el rango de fechas de creación."""
    out, pagina = [], 1
    while True:
        r = s.get(sx.BASE + RUTA + "/list", params={
            "startTime": desde, "endTime": hasta, "sidx": "id", "order": "desc", "facilityCode": FACILIDAD,
            "sort": "handlingDeadline,desc", "offset": offset_texto(), "size": tam, "page": pagina}, timeout=60)
        j = json_ok(r, "lista de tickets")
        data = j.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("content"), list):
            raise RuntimeError("SpeedX lista de tickets: formato no reconocido (campos: %s)."
                               % (sorted(data.keys()) if isinstance(data, dict) else type(data).__name__))
        out += data["content"]
        paginas = int(data.get("totalPages") or 1)
        if pagina >= paginas:
            return out
        pagina += 1
        dormir(0.3)


def detalle(s, tid):
    r = s.get(sx.BASE + RUTA + "/%s" % tid, params={"offset": offset_texto()}, timeout=60)
    d = json_ok(r, "detalle del ticket %s" % tid).get("data")
    if not isinstance(d, dict):
        raise RuntimeError("Detalle del ticket %s sin datos." % tid)
    return d


def estado(v):
    return str(v or "").strip().upper().replace(" ", "_")


def esperando(st):
    return estado(st) in ("WAITING_FOR_FEEDBACK", "WAITING_FOR_RESPONSE", "WAITING_RESPONSE")


def cerrado(st):
    return estado(st) in ("CLOSED", "CLOSE")


def a_local(texto):
    """SpeedX entrega las horas en UTC sin zona; Retorno las guarda en hora de Alabama."""
    if not texto:
        return None
    t = datetime.fromisoformat(str(texto).replace("Z", "")).replace(tzinfo=timezone.utc)
    return t


def fila_claim(it, d, ahora):
    """Convierte un ticket (item del listado + detalle) en una fila para return_claims_import."""
    crea, limite = a_local(d.get("createdAt")), a_local(d.get("deadline"))
    horas = None
    if limite:
        horas = math.floor((limite - ahora).total_seconds() / 3600)
    codigo = str(d.get("problemType") or it.get("problemType") or "").strip().upper()
    return {
        "ticket_id": str(it.get("ticketId") or d.get("ticketId") or "").strip(),
        "tracking": str(d.get("trackingNo") or it.get("trackingNo") or "").strip(),
        "kind": TIPOS.get(codigo, d.get("problemType") or it.get("problemType") or ""),
        "status": "WAITING_FOR_FEEDBACK",
        "coords": str(d.get("latlng") or "").replace(" ", ""),
        "address": str(d.get("address") or "").strip(),
        "recipient": str(d.get("recipientName") or "").strip(),
        "driver": str(d.get("driverName") or "").strip(),
        "created": crea.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S") if crea else "",
        "deadline": limite.isoformat() if limite else "",
        "_horas": horas,
        "_pods": [u for u in (d.get("pods") or []) if isinstance(u, str) and u.startswith("http")],
    }


def preparar(s, items, ahora=None, dormir=time.sleep):
    """-> (abiertas, cerradas, avisos). Abiertas = esperando respuesta con plazo vigente."""
    ahora = ahora or datetime.now(timezone.utc)
    abiertas, cerradas, avisos = [], [], []
    for it in items:
        tid = str(it.get("ticketId") or "").strip()
        if not tid:
            continue
        st = it.get("status")
        if st is not None and not (esperando(st) or cerrado(st)):
            continue  # respondido / rechazado / enviado: ya no está pendiente de respuesta
        try:
            d = detalle(s, it.get("id") or tid)
        except Exception as e:  # un ticket con problema no detiene a los demás
            avisos.append("%s: %s" % (tid, e))
            continue
        dormir(0.15)
        st = d.get("status")
        if cerrado(st):
            # Se envía completo: si el ticket ya estaba en la app solo cambia su estado a CLOSED (no se borran datos);
            # si no estaba, la base de datos lo descarta.
            f = fila_claim(it, d, ahora)
            f["status"] = "CLOSED"
            f.pop("_horas", None)
            f.pop("_pods", None)
            cerradas.append(f)
            continue
        if not esperando(st):
            continue
        f = fila_claim(it, d, ahora)
        if f["_horas"] is None:
            f["_horas"] = 48
        if f["_horas"] < 1:
            avisos.append("%s: plazo vencido en SpeedX, entra como vencido." % tid)
            f["_horas"] = 1      # la base usa el deadline real (ya pasado): queda vencido
        abiertas.append(f)
    return abiertas, cerradas, avisos


def subir(nube, abiertas, cerradas):
    tot = {"inserted": 0, "updated": 0, "skipped": 0, "unlinked": []}

    def lote(filas, horas):
        for i in range(0, len(filas), 500):
            r = nube.rpc("return_claims_import", {"p_rows": filas[i:i + 500], "p_hours": max(1, min(int(horas), 720))})
            for k in ("inserted", "updated", "skipped"):
                tot[k] += int(r.get(k) or 0)
            tot["unlinked"] = r.get("unlinked") or tot["unlinked"]

    por_horas = {}
    for f in abiertas:
        h = f.pop("_horas")
        f.pop("_pods", None)
        por_horas.setdefault(h, []).append(f)
    for h, filas in sorted(por_horas.items()):
        lote(filas, h)
    if cerradas:
        lote(cerradas, 48)
    return tot


def cerrar_ausentes(nube, items, desde):
    """Claims abiertos en la app que YA NO aparecen en SpeedX dentro del mismo rango de fechas -> CLOSED.

    Se manda la lista COMPLETA de tickets que SpeedX devolvió (cualquier estado), así que solo se cierran los que
    desaparecieron del listado. Los creados antes de «desde» no se tocan. Necesita la SQL «claims cerrados y
    retornados» (42 en Huntsville, 41 en Tuscaloosa); si la base todavía no la tiene, solo avisa.
    -> (cerrados, aviso)
    """
    tickets = sorted({str(it.get("ticketId") or "").strip() for it in items} - {""})
    if not tickets:
        return 0, None  # SpeedX no devolvió nada: no se cierra nada por precaución
    try:
        r = nube.rpc("return_claims_close_missing", {"p_tickets": tickets, "p_since": "%s 00:00:00" % desde})
        return int(r or 0), None
    except Exception as e:
        return 0, "No se cerraron los claims que ya no vienen en SpeedX (¿falta ejecutar la SQL de claims cerrados?): %s" % e


def bajar_foto(url):
    """El enlace del POD ya trae su firma de Azure: se pide SIN cabeceras ni cookies de SpeedX."""
    import requests
    return requests.get(url, timeout=60)


def a_jpeg(datos):
    """Retorno solo acepta JPEG. Si SpeedX entrega otro formato se convierte; si no es imagen, devuelve None."""
    if datos[:3] == b"\xff\xd8\xff":
        return datos
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(datos)).convert("RGB")
        b = io.BytesIO()
        im.save(b, "JPEG", quality=90)
        return b.getvalue()
    except Exception:
        return None


def adjuntar_fotos(nube, pods, bajar=bajar_foto):
    """Sube a Retorno las fotos del POD de cada ticket (las que ya están no se repiten). -> (fotos_nuevas, avisos)."""
    avisos, nuevas = [], 0
    pods = {k: v for k, v in pods.items() if v}
    if not pods:
        return 0, avisos
    ids = {}
    claves = list(pods)
    for i in range(0, len(claves), 40):
        lote = claves[i:i + 40]
        r = nube.enviar("GET", "/rest/v1/return_claims", params={
            "select": "id,ticket_id", "ticket_id": "in.(%s)" % ",".join('"%s"' % c.replace('"', "") for c in lote)})
        if r.status_code != 200:
            raise RuntimeError("No se pudieron leer los claims para adjuntar fotos (HTTP %d)." % r.status_code)
        for x in r.json():
            ids[x["ticket_id"]] = x["id"]
    ya = {}
    idl = list(ids.values())
    for i in range(0, len(idl), 40):
        r = nube.enviar("GET", "/rest/v1/return_claim_source_files", params={
            "select": "claim_id,digest", "claim_id": "in.(%s)" % ",".join(idl[i:i + 40])})
        if r.status_code == 200:
            for x in r.json():
                ya.setdefault(x["claim_id"], set()).add(x["digest"])
    for tid, urls in pods.items():
        cid = ids.get(tid)
        if not cid:
            avisos.append("%s: no está en la app, sin fotos." % tid)
            continue
        archivos = []
        for n, url in enumerate(urls, 1):
            try:
                r = bajar(url)
                datos = a_jpeg(r.content) if r.status_code == 200 else None
                if not datos:
                    avisos.append("%s: la foto %d no se pudo bajar (HTTP %s)." % (tid, n, r.status_code))
                    continue
                dg = hashlib.sha256(datos).hexdigest()
                if dg in ya.get(cid, set()):
                    continue
                ruta = "claim-source/%s/%s.jpg" % (cid, dg)
                u = nube.enviar("POST", "/storage/v1/object/return-files/" + ruta, data=datos,
                                headers={"Content-Type": "image/jpeg", "x-upsert": "false"})
                if u.status_code not in (200, 201, 409) and not (u.status_code == 400 and "409" in u.text):
                    avisos.append("%s: la foto %d no se subió (HTTP %d)." % (tid, n, u.status_code))
                    continue
                archivos.append({"path": ruta, "digest": dg, "name": "POD %d" % n})
            except Exception as e:
                avisos.append("%s: foto %d: %s" % (tid, n, e))
        if archivos:
            try:
                r = nube.rpc("return_claim_attach_source", {"p_id": cid, "p_files": archivos})
                nuevas += int(r.get("added") or 0)
            except Exception as e:
                avisos.append("%s: %s" % (tid, e))
    return nuevas, avisos


def main():
    nube = Nube(base.cuenta_retornos())
    nube.login()
    comprobar_admin(nube)
    s = base.sesion_speedx()
    sx.iniciar_sesion(s, {"usuario": base.requerido("SPEEDX_USUARIO").strip(),
                          "clave": base.requerido("SPEEDX_CLAVE"), "facilidad_login": FACILIDAD_LOGIN})
    hoy = datetime.now(TZ).date()
    desde, hasta = (hoy - timedelta(days=4)).isoformat(), hoy.isoformat()
    items = listar_tickets(s, desde, hasta)
    print("Tickets en SpeedX del %s al %s: %d." % (desde, hasta, len(items)))
    abiertas, cerradas, avisos = preparar(s, items)
    for a in avisos:
        print("AVISO:", a)
    pods = {f["ticket_id"]: list(f.get("_pods") or []) for f in abiertas}
    res = subir(nube, abiertas, cerradas) if (abiertas or cerradas) else {"inserted": 0, "updated": 0, "skipped": 0, "unlinked": []}
    cerrados_app, aviso_c = cerrar_ausentes(nube, items, desde)
    if aviso_c:
        print("AVISO:", aviso_c)
    print("Claims abiertos en la app que ya no vienen en SpeedX (se marcan cerrados): %d." % cerrados_app)
    fotos, avisos_f = adjuntar_fotos(nube, pods)
    for a in avisos_f:
        print("AVISO:", a)
    print("Fotos del POD nuevas: %d." % fotos)
    sin = res["unlinked"]
    print("Esperando respuesta: %d (nuevos %d, actualizados %d). Cerrados en SpeedX (vencidos): %d. Drivers sin cuenta enlazada: %d (repo público: los nombres no se muestran)."
          % (len(abiertas), res["inserted"], res["updated"], len(cerradas), len(sin)))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## Tickets PPC → Claims\n\n- Esperando respuesta: %d\n- Nuevos: %d · actualizados: %d\n"
                    "- Fotos del POD nuevas: %d\n- Cerrados en SpeedX (entran como vencidos): %d\n"
                    "- Abiertos en la app que ya no vienen en SpeedX (se cierran): %d\n- Drivers sin cuenta enlazada: %d\n"
                    % (len(abiertas), res["inserted"], res["updated"], fotos, len(cerradas), cerrados_app,
                       len(sin)))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("[ERROR] %s" % e)
        sys.exit(1)
