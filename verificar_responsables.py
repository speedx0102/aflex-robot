# -*- coding: utf-8 -*-
"""Revisa en SpeedX POS quién tiene de verdad cada paquete pendiente de retorno.

Corre después de cargar el Route Parcel (1 am y 9 am Alabama):
  1. Pide a Retorno las deudas abiertas de los últimos días (return_verify_pending).
  2. Abre el Operation Log de cada tracking en SpeedX POS (misma consulta que «Package Details»).
  3. Aplica la regla de responsables.py: manda la última actualización real.
  4. Devuelve el resultado a Retorno (return_verify_apply), que confirma, pasa la deuda a otra persona
     o la cierra si el paquete está en el almacén.
Requiere 31_responsable_operation_log.sql en la base y la cuenta Sync como ADMINISTRADOR.
"""
import os
import random
import sys
import time

import responsables as rs
import sync_archuvo_nube as base
import sync_speedx as sx
from retorno_auto import Nube
from sync_route_parcel import FACILIDAD_LOGIN, comprobar_admin, json_ok

LOTE = 40   # v76: tandas chicas; con 200 filas la base pasaba de 30 s y respondía HTTP 500
PAUSA = float(os.environ.get("PAUSA_SPEEDX") or 1.0)   # segundos entre consultas (más hasta 0.5 s al azar), para no cargar a SpeedX
MAX_CONSULTAS = int(os.environ.get("MAX_CONSULTAS") or 400)   # tope de trackings por corrida; el resto queda para la próxima
MAX_ERRORES_SEGUIDOS = 5   # si SpeedX falla 5 veces seguidas, se para la corrida


class Freno(RuntimeError):
    """SpeedX pidió parar (sesión vencida, acceso negado, demasiadas solicitudes o captcha). No se insiste."""


class HistorialCerrado(Freno):
    """Desde el 24 dic 2026 SpeedX no deja leer el Operation Log fuera de su página. No se insiste ni se intenta pasar:
    las deudas las revisa AFLEX Managers Portal con la Lista de parcelas."""


DIAS = int(os.environ.get("DIAS_VERIFICAR") or 10)


CERRADO = "SpeedX no deja consultar el Operation Log"


def operation_log(s, tracking):
    r = s.get(sx.BASE + "/pos-exchange-api/web/dms/getLabelInfo/" + tracking, timeout=60,
              headers={"Referer": sx.BASE + "/dms/track/list"})
    if r.status_code == 403:   # la sesión es buena (acaba de entrar): SpeedX niega esta consulta
        raise HistorialCerrado("SpeedX no deja consultar el Operation Log (HTTP 403)")
    if r.status_code in (401, 429):
        raise Freno("SpeedX respondió HTTP %d (sesión vencida, acceso negado o demasiadas solicitudes)." % r.status_code)
    if r.status_code != 200:
        raise RuntimeError("SpeedX Operation Log: HTTP %d." % r.status_code)
    try:
        j = r.json()
    except ValueError:
        raise Freno("SpeedX respondió una página en vez de datos (¿sesión vencida o captcha?).") from None
    if isinstance(j, dict) and "request signature" in str(j.get("msg") or j.get("message") or "").lower():
        raise HistorialCerrado("SpeedX no deja consultar el Operation Log")
    if not isinstance(j, dict) or str(j.get("code")) != "200":
        raise RuntimeError("SpeedX Operation Log: respuesta no reconocida (code=%s)." % (j or {}).get("code"))
    logs = (j.get("payload") or {}).get("operationLogsDto")
    if not isinstance(logs, list):
        raise RuntimeError("SpeedX ya no trae operationLogsDto en Package Details.")
    return logs


def ordenar(pendientes, azar=random.shuffle):
    """Si hay más deudas abiertas que el tope por corrida, primero van las que NUNCA se han verificado
    (las más recientes antes) y después las ya verificadas en orden al azar. Así, corrida tras corrida,
    se terminan revisando todas y no siempre las mismas 400."""
    nuevas = sorted((p for p in pendientes if not p.get("verified_verdict")),
                    key=lambda p: (p.get("route_date") or "", p.get("tracking") or ""), reverse=True)
    vistas = [p for p in pendientes if p.get("verified_verdict")]
    azar(vistas)
    return nuevas + vistas


def revisar(s, pendientes, consultar=operation_log, dormir=time.sleep, almacen=None, maximo=None):
    """Devuelve (filas para return_verify_apply, resumen). Una consulta por tracking.
    Se detiene sin insistir si SpeedX pide parar (Freno), tras varios errores seguidos o al llegar al tope."""
    maximo = MAX_CONSULTAS if maximo is None else maximo
    cache, filas, nuevos, errores, seguidos, detenido = {}, [], set(), [], 0, ""
    for p in pendientes:
        t = p["tracking"]
        if t not in cache:
            if detenido:
                continue
            if len(cache) >= maximo:
                detenido = "tope de %d consultas por corrida; el resto se revisa en la próxima" % maximo
                continue
            try:
                cache[t] = rs.decidir(consultar(s, t), almacen)
                nuevos.update(cache[t]["tipos_nuevos"])
                seguidos = 0
            except HistorialCerrado as e:
                detenido = CERRADO
                continue
            except Freno as e:
                cache[t] = None
                errores.append("%s: %s" % (t, e))
                detenido = str(e)
                continue
            except Exception as e:  # un tracking con error no detiene a los demás
                cache[t] = None
                errores.append("%s: %s" % (t, e))
                seguidos += 1
                if seguidos >= MAX_ERRORES_SEGUIDOS:
                    detenido = "%d errores seguidos de SpeedX" % seguidos
                    continue
            dormir(PAUSA + random.uniform(0, 0.5))
        d = cache[t]
        if d is None:
            continue
        filas.append({"tracking": t, "route_date": p["route_date"], "driver": p["driver"], "tipo": d["tipo"],
                      "responsable": d["responsable"], "evento": d["evento"], "operador": d["operador"],
                      "hora_ms": str(d["hora_ms"] or ""), "nota": d["nota"]})
    return filas, {"tipos_nuevos": sorted(nuevos), "errores": errores, "consultados": len(cache), "detenido": detenido}


def aplicar(nube, filas, fallidas):
    """Manda una tanda a return_verify_apply. Si la base no responde (tiempo agotado), la parte en dos y
    vuelve a intentar; una fila que sigue fallando sola se deja para la próxima corrida sin perder las demás."""
    try:
        return nube.rpc("return_verify_apply", {"p_rows": filas}) or {}
    except RuntimeError as e:
        if "HTTP 5" not in str(e):
            raise
        if len(filas) == 1:
            fallidas.append(filas[0]["tracking"])
            return {}
        mitad = len(filas) // 2
        a = aplicar(nube, filas[:mitad], fallidas)
        b = aplicar(nube, filas[mitad:], fallidas)
        return {k: int(a.get(k) or 0) + int(b.get(k) or 0) for k in set(a) | set(b)
                if isinstance(a.get(k, 0), (int, float)) and isinstance(b.get(k, 0), (int, float))}


def main():
    nube = Nube(base.cuenta_retornos())
    nube.login()
    comprobar_admin(nube)
    try:
        pendientes = nube.rpc("return_verify_pending", {"p_days": DIAS}) or []
    except RuntimeError as e:
        if "HTTP 404" in str(e):
            raise RuntimeError("Falta ejecutar 31_responsable_operation_log.sql en Supabase.") from None
        raise
    print("Deudas abiertas a verificar: %d (tope por corrida: %d)." % (len(pendientes), MAX_CONSULTAS))
    pendientes = ordenar(pendientes)
    if not pendientes:
        return
    s = base.sesion_speedx()
    sx.iniciar_sesion(s, {"usuario": base.requerido("SPEEDX_USUARIO").strip(),
                          "clave": base.requerido("SPEEDX_CLAVE"), "facilidad_login": FACILIDAD_LOGIN})
    filas, info = revisar(s, pendientes)
    total = {"confirmed": 0, "moved": 0, "warehouse": 0, "no_data": 0, "skipped": 0}
    fallidas = []
    for i in range(0, len(filas), LOTE):
        res = aplicar(nube, filas[i:i + LOTE], fallidas)
        for k in total:
            total[k] += int(res.get(k) or 0)
    print("Confirmados: %(confirmed)d · Pasan a otra persona: %(moved)d · En almacén: %(warehouse)d · "
          "Sin escaneos: %(no_data)d · Ya cerrados: %(skipped)d" % total)
    if fallidas:
        print("AVISO: %d trackings no se pudieron guardar en la base (se reintentan en la próxima corrida): %s"
              % (len(fallidas), ", ".join(fallidas[:20])))
    if info["tipos_nuevos"]:
        print("AVISO: eventos de SpeedX que la regla aún no conoce: %s" % ", ".join(info["tipos_nuevos"]))
    if info["errores"]:
        print("AVISO: %d trackings no se pudieron consultar (se reintentan en la próxima corrida):" % len(info["errores"]))
        for e in info["errores"][:20]:
            print("  - " + e)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## Responsables verificados (Operation Log)\n\n- Revisados: %d\n- Confirmados: %d\n"
                    "- Pasan a otra persona: %d\n- En almacén (cerrados): %d\n- Sin escaneos: %d\n- Errores: %d\n"
                    % (len(filas), total["confirmed"], total["moved"], total["warehouse"], total["no_data"],
                       len(info["errores"])))
            faltan = len({p["tracking"] for p in pendientes}) - info["consultados"]
            if faltan > 0:
                f.write("- Quedan para la próxima corrida: %d\n" % faltan)
    if info["detenido"]:
        print("AVISO: la consulta a SpeedX se detuvo antes de terminar: %s. Lo revisado ya quedó guardado." % info["detenido"])
        if summary:
            with open(summary, "a", encoding="utf-8") as f:
                f.write("\n**Se detuvo antes de terminar:** %s\n" % info["detenido"])
    if info["detenido"] == CERRADO:
        print("AVISO: las deudas las sigue revisando AFLEX Managers Portal con la Lista de parcelas.")
        return
    # Si SpeedX pidió parar o falló para todos, que la corrida quede en rojo para enterarse.
    if info["detenido"] and not info["detenido"].startswith("tope"):
        raise RuntimeError("SpeedX pidió parar: %s" % info["detenido"])
    if info["errores"] and not filas:
        raise RuntimeError("No se pudo leer ningún Operation Log.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("[ERROR] %s" % e)
        sys.exit(1)
