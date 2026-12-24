# -*- coding: utf-8 -*-
"""Exportar el día anterior en Alabama y cargarlo en Files 4 desde GitHub."""
import os
from pathlib import Path
import sys
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo

import sync_speedx as sx
from retorno_auto import Nube, sincronizar_archivo

ZONA = "America/Chicago"


def fecha_objetivo(ahora=None):
    ahora = ahora or datetime.now(ZoneInfo(ZONA))
    if ahora.tzinfo is None:
        raise ValueError("La hora debe incluir zona horaria.")
    return (ahora.astimezone(ZoneInfo(ZONA)).date() - timedelta(days=1)).isoformat()


def requerido(nombre):
    v = os.environ.get(nombre, "")
    if not v.strip():
        raise ValueError("Falta el secreto " + nombre)
    return v


def cuenta_retornos():
    return {
        "url": os.environ.get("SUPABASE_URL", "https://pdamimmugidhdobqjpig.supabase.co"),
        "clave_publica": os.environ.get("SUPABASE_PUBLISHABLE_KEY",
                                        "sb_publishable_diOJXQbQKCC5XrM32YaGjw_SSLyMBNS"),
        "correo": requerido("SYNC_EMAIL").strip(),
        "clave": requerido("SYNC_PASSWORD"),
    }


def sesion_speedx():
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
    s = requests.Session()
    s.headers.update({
        "Accept": "application/json", "Content-Type": "application/json",
        "x-client-type": "WEB", "Origin": sx.BASE,
        "Referer": sx.BASE + "/bi/dashboard",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/155.0.0.0 Safari/537.36",
    })
    s.mount("https://", HTTPAdapter(max_retries=Retry(
        total=3, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )))
    return s


def comprobar_perfil(nube):
    r = nube.enviar("GET", "/auth/v1/user")
    if r.status_code != 200:
        raise RuntimeError("No se pudo validar la cuenta de Retorno.")
    uid = r.json()["id"]
    r = nube.enviar("GET", "/rest/v1/return_profiles",
                   params={"select": "role,access", "id": "eq." + uid})
    if r.status_code != 200:
        raise RuntimeError("No se pudo consultar el perfil de Retorno.")
    perfiles = r.json()
    if not perfiles or perfiles[0].get("access") != "active" or perfiles[0].get("role") not in ("admin", "warehouse"):
        raise RuntimeError("La cuenta Sync debe estar activa y ser administrador o warehouse.")


def pedir_paquetes(s, tipo, fecha):
    r = s.get(sx.BASE + "/dms-api/mgmt/dashboard/parcels", params={
        "activeTaskType": tipo, "deliverDate": fecha,
        "facilityCodes": "HSV", "plaintext": "false",
    }, timeout=60)
    if r.status_code != 200:
        raise RuntimeError("SpeedX %s: HTTP %d." % (tipo, r.status_code))
    try:
        j = r.json()
    except ValueError:
        raise RuntimeError("SpeedX no devolvió JSON válido.") from None
    # Contrato observado en los dos JSON adjuntos de Archuvo.
    # Una estructura desconocida NO debe confundirse con cero paquetes.
    if (not isinstance(j, dict) or str(j.get("code")) != "200" or
            not isinstance(j.get("data"), list) or
            not all(isinstance(row, dict) for row in j["data"])):
        raise RuntimeError("Respuesta SpeedX no reconocida para " + tipo)
    print("%s: %d paquetes." % (tipo, len(j["data"])))
    return j["data"]


def bajar_dia(s, c, fecha, facilidad):
    if facilidad != "HSV":
        raise ValueError("Esta instalación está configurada para HSV.")
    return (pedir_paquetes(s, c["tipo_fallidos"], fecha),
            pedir_paquetes(s, c["tipo_en_ruta"], fecha))


def main():
    fecha = fecha_objetivo()
    # Solo el botón manual permite reprocesar una fecha explícita.
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and os.environ.get("FECHA_MANUAL"):
        fecha = os.environ["FECHA_MANUAL"].strip()
        if len(fecha) != 10:
            raise ValueError("Usa fecha YYYY-MM-DD.")
        date.fromisoformat(fecha)
    c = {"usuario": requerido("SPEEDX_USUARIO").strip(), "clave": requerido("SPEEDX_CLAVE"),
         "facilidad_login": "LAX", "tipo_fallidos": "UNDELIVERABLE",
         "tipo_en_ruta": "IN_PROGRESS"}
    nube = Nube(cuenta_retornos())
    nube.login()
    comprobar_perfil(nube)
    print("Fecha de entrega a descargar: %s. Zona: %s." % (fecha, ZONA))
    s = sesion_speedx()
    sx.iniciar_sesion(s, c)
    # NO probar hoy ni otro día: a la 1am se descarga exactamente ayer en Alabama.
    fallidos, en_ruta = bajar_dia(s, c, fecha, "HSV")
    out = Path(__file__).resolve().parent / "salida"
    ruta = sx.construir_excel(fallidos, en_ruta, fecha, ZoneInfo(ZONA), str(out))
    _, cantidad = sincronizar_archivo(ruta, nube, huella_contenido=True)
    print("Finalizado: %d paquetes únicos cargados para %s." % (cantidad, fecha))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## Archuvo → Files 4\n\n")
            f.write("- Fecha de entrega: `%s`.\n" % fecha)
            f.write("- Zona de operación: `%s`.\n" % ZONA)
            f.write("- Fallidos: %d. En ruta: %d. Paquetes únicos importados: %d.\n"
                    % (len(fallidos), len(en_ruta), cantidad))
            if not cantidad:
                f.write("- SpeedX devolvió cero paquetes; no se creó un reporte vacío.\n")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        # No imprimir cuerpos HTTP ni credenciales.
        print("[ERROR] %s" % e)
        sys.exit(1)
