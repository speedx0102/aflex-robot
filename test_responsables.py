# -*- coding: utf-8 -*-
"""Pruebas de la regla de responsables con casos reales de HSV (octubre 2026)."""
import json
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import responsables as rs

ET = ZoneInfo("America/New_York")  # el POS muestra las horas en hora del este


def ms(texto):
    return int(datetime.strptime(texto, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET).timestamp() * 1000)


def ev(hora, tipo, op, remark="", i=0):
    return {"id": i, "operationType": tipo, "operator": op, "remarks": remark, "operationDate": ms(hora)}


INICIO = "Route:[ 1021-HSV001-batch8296:C 13, 71 y 611 SIETE ], pre-loaded by team, OFD event sent at start-route"

# SPXHSV050803138652: Cuatro lo pre-cargó, Siete inició ruta y nunca se lo llevó.
SIETE = [
    ev("2026-10-21 10:08:07", "LOADING_GROUP_SORT_SUCCESS", "DRIVER SIETE", INICIO, 6),
    ev("2026-10-21 07:59:44", "LOADING_GROUP_SORT_SUCCESS", "Driver Cuatro prueba",
       "originalRoute:[ 1021-HSV001-batch8296:C 13, 71 y 611 SIETE ], originalDriver:[ DRIVER SIETE ], "
       "The 57014 tracking event will be delayed and triggered only after the driver starts the route.", 5),
    ev("2026-10-21 07:42:33", "DELIVER_DISPATCH", "dominguez",
       "1021-HSV001-batch8296:C 13, 71 y 611 SIETE has been dispatched to HSV ONTIMEY INC / DRIVER SIETE", 4),
    ev("2026-10-21 05:56:24", "TMS_UNLOAD_SCAN", "dominguez", "[HSV]: TMS unload scan", 3),
    ev("2026-10-21 05:55:24", "CREATE_RECEIVING_V2", "dominguez", "[HSV]: Conducted Receiving 2.0", 2),
]

# Cinco inició ruta; Seis lo había pre-cargado.
CINCO = [
    ev("2026-10-21 08:42:04", "LOADING_GROUP_SORT_SUCCESS", "Driver Cinco",
       "Route:[ 1021-HSV003-batch8296:C 05 CINCO ], pre-loaded by team, OFD event sent at start-route", 9),
    ev("2026-10-21 08:12:21", "LOADING_GROUP_SORT_SUCCESS", "Driver Seis",
       "originalRoute:[ 1021-HSV003-batch8296:C 05 CINCO ], originalDriver:[ Driver Cinco ]", 8),
    ev("2026-10-21 07:40:00", "DELIVER_DISPATCH", "dominguez", "1021-HSV003-batch8296:C 05 CINCO dispatched", 7),
]


class Regla(unittest.TestCase):
    def setUp(self):
        self.alm = {"dominguez"}

    def test_precarga_por_equipo_responsable_quien_precargo(self):
        r = rs.decidir(SIETE, self.alm)
        self.assertEqual((r["tipo"], r["responsable"]), ("persona", "Driver Cuatro prueba"))
        self.assertEqual(r["evento"], "LOADING_GROUP_SORT_SUCCESS")
        r = rs.decidir(CINCO, self.alm)
        self.assertEqual(r["responsable"], "Driver Seis")

    def test_actualizacion_despues_del_inicio_de_ruta_manda(self):
        logs = SIETE + [ev("2026-10-21 12:30:00", "UNDELIVERABLE", "DRIVER SIETE",
                             "Route:[ ... ], event: 57607 Business Closed", 7)]
        self.assertEqual(rs.decidir(logs, self.alm)["responsable"], "DRIVER SIETE")

    def test_mal_sorteo_loading_scan_fail(self):
        logs = SIETE[2:] + [ev("2026-10-21 08:31:55", "LOADING_SCAN_FAIL", "Driver Uno Prueba",
                                 "originalRoute:[ ... SIETE ], originalDriver:[ DRIVER SIETE ]", 7),
                              ev("2026-10-21 10:08:07", "LOADING_GROUP_SORT_SUCCESS", "DRIVER SIETE", INICIO, 8)]
        self.assertEqual(rs.decidir(logs, self.alm)["responsable"], "Driver Uno Prueba")
        # ...pero si luego otro lo escanea, manda el último
        logs.append(ev("2026-10-22 08:00:00", "LOADING_SCAN_SUCCESS", "Driver Ocho", "Route:[ ... DIEGO ]", 9))
        self.assertEqual(rs.decidir(logs, self.alm)["responsable"], "Driver Ocho")

    def test_ultima_actualizacion_del_almacen(self):
        logs = SIETE + [
            ev("2026-10-21 20:52:28", "PARCEL_TO_CONTAINER_DO_A_SCAN", "SYSTEM", "Auto a scan", 10),
            ev("2026-10-21 20:52:28", "SCAN_PARCEL_TO_CONTAINER", "dominguez", "result success", 11),
            ev("2026-10-21 20:52:28", "POS_PUSH_CONTAINER_TO_BATCH", "_POS_SYS", "pushed by POS", 12),
            ev("2026-10-21 20:55:27", "CLOSE_CONTAINER", "dominguez", "[HSV]: Closed the container", 13)]
        r = rs.decidir(logs, self.alm)
        self.assertEqual((r["tipo"], r["responsable"], r["evento"]), ("almacen", "", "CLOSE_CONTAINER"))

    def test_retorno_procesado_y_luego_refrescado(self):
        # RETURN_SORTING_CENTER y después solo eventos administrativos -> sigue en almacén
        logs = [ev("2026-10-20 07:00:00", "UNDELIVERABLE", "Driver Dos  Prueba Ejemplo", "", 1),
                ev("2026-10-20 11:50:37", "RETURN_SORTING_CENTER", "_POS_SYS", "", 2),
                ev("2026-10-20 19:07:19", "SCAN_INBOUND_PARCEL", "dominguez", "batch mode [FIX_ROUTE]", 3),
                ev("2026-10-20 19:14:30", "FORCE_REFRESH_STATUS", "dominguez", "Force Reset", 4),
                ev("2026-10-20 19:15:01", "FIX_ROUTE", "refreshRoute", "GEOCODED", 5)]
        r = rs.decidir(logs, self.alm)
        self.assertEqual((r["tipo"], r["evento"]), ("almacen", "SCAN_INBOUND_PARCEL"))

    def test_log_real_de_speedx(self):
        logs = json.loads(Path(__file__).with_name("fixtures").joinpath(
            "oplog_SPXHSV015302654752021314.json").read_text(encoding="utf-8"))
        r = rs.decidir(logs, self.alm)
        self.assertEqual((r["tipo"], r["responsable"], r["evento"]),
                         ("persona", "Driver Uno Prueba", "SCAN_TO_ROUTE"))
        self.assertEqual(r["tipos_nuevos"], [])

    def test_operador_de_almacen_configurable(self):
        logs = SIETE + [ev("2026-10-21 21:00:00", "ALGO_NUEVO", "Mario Warehouse", "", 20)]
        self.assertEqual(rs.decidir(logs, {"dominguez", "mario warehouse"})["tipo"], "almacen")
        r = rs.decidir(logs, self.alm)
        self.assertEqual((r["tipo"], r["responsable"]), ("persona", "Mario Warehouse"))
        self.assertEqual(r["tipos_nuevos"], ["ALGO_NUEVO"])

    def test_sin_datos(self):
        self.assertEqual(rs.decidir([], self.alm)["tipo"], "sin_datos")
        self.assertEqual(rs.decidir(SIETE[2:3], self.alm)["tipo"], "sin_datos")  # solo despacho


if __name__ == "__main__":
    unittest.main()
