# -*- coding: utf-8 -*-
import io
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

import route_parcel_nube as rp

CAB = ["POE", "Route", "Sequence", "Address", "Unit", "TrackingNo", "Status", "FinalStatus",
       "CompleteTime", "DriverName", "planDeliveryDate"]


def excel(filas, cab=CAB):
    wb = Workbook()
    ws = wb.active
    ws.append(cab)
    for f in filas:
        ws.append(f)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def fila(trk, st, fin, drv="CLIENTE PRUEBA ", dt="2026-10-19", addr="1 Main St", ruta="1019-HSV001-batch1:F 1 1"):
    return ["ATL", ruta, "1", addr, None, trk, st, fin, "2026-10-19 11:45:02", drv, dt]


class Leer(unittest.TestCase):
    def test_estados_y_campos(self):
        f, dup = rp.leer_route_parcel(excel([
            fila("SPXHSV00000001", "DELIVERED", "DELIVERED"),
            fila("SPXHSV00000002", "FAILED_ATTEMPT", "FAILED_ATTEMPT"),
            fila("SPXHSV00000003", "OUT_FOR_DELIVERY", "RETURNED_SORT_CENTER")]))
        self.assertEqual(len(f), 3)
        self.assertEqual(f[0]["driver"], "CLIENTE PRUEBA")
        self.assertEqual(f[0]["area"], "HSV001")
        self.assertEqual(f[2]["status"], "RETURNED_SORT_CENTER")  # el final gana si es sort center
        self.assertEqual(f[2]["rp_status"], "OUT_FOR_DELIVERY")
        self.assertEqual(f[0]["date"], "2026-10-19")

    def test_duplicados_se_unen(self):
        f, dup = rp.leer_route_parcel(excel([fila("SPXHSV00000001", "FAILED_ATTEMPT", "FAILED_ATTEMPT"),
                                             fila("SPXHSV00000001", "FAILED_ATTEMPT", "FAILED_ATTEMPT")]))
        self.assertEqual((len(f), dup), (1, 1))

    def test_fila_invalida_falla(self):
        with self.assertRaises(ValueError):
            rp.leer_route_parcel(excel([fila("SPXHSV00000001", "DELIVERED", "DELIVERED", addr="")]))
        with self.assertRaises(ValueError):
            rp.leer_route_parcel(excel([fila("X1", "FAILED_ATTEMPT", "FAILED_ATTEMPT")]))

    def test_no_es_route_parcel(self):
        with self.assertRaises(ValueError):
            rp.leer_route_parcel(excel([["a", "b"]], cab=["Tracking", "Estado"]))


class Falsa:
    """Nube falsa: registra las llamadas sin tocar producción."""
    c = {"correo": "sync@test"}

    def __init__(self):
        self.llamadas, self.subidos = [], []

    def subir(self, ruta, datos):
        self.subidos.append(ruta)

    def rpc(self, nombre, payload):
        self.llamadas.append((nombre, payload))
        return {"open_debts": 1} if nombre == "return_pay_import_commit" else 1


class Cargar(unittest.TestCase):
    def test_flujo_subir_preparar_confirmar(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "route.xlsx"
            p.write_bytes(excel([fila("SPXHSV%08d" % i, "FAILED_ATTEMPT", "FAILED_ATTEMPT") for i in range(1, 951)]))
            n = Falsa()
            res = rp.cargar_route_parcel(p, n, solo_nomina=True)
            nombres = [c[0] for c in n.llamadas]
            self.assertEqual(nombres, ["return_pay_import_stage"] * 3 + ["return_pay_import_commit"])
            self.assertEqual([len(c[1]["p_rows"]) for c in n.llamadas[:3]], [400, 400, 150])
            self.assertTrue(all(c[1]["p_expected"] == 950 for c in n.llamadas[:3]))
            self.assertTrue(n.llamadas[-1][1]["p_payroll_only"])
            self.assertTrue(n.subidos[0].startswith("reports/" + n.llamadas[0][1]["p_id"] + "/"))
            self.assertEqual(res["filas"], 950)
            # mismo contenido = mismo id
            n2 = Falsa()
            rp.cargar_route_parcel(p, n2)
            self.assertEqual(n2.llamadas[0][1]["p_id"], n.llamadas[0][1]["p_id"])


if __name__ == "__main__":
    unittest.main()
