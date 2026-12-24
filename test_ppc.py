# -*- coding: utf-8 -*-
import io
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

import ppc_claims_nube as p


def excel():
    wb = Workbook()
    ws = wb.active
    ws.append(["TicketID", "Tracking", "ProblemType", "Status", "Geolocation", "RecipientAddress", "RecipientName", "DriverName", "CreatedAt"])
    ws.append(["T1", "SPXHSV001", "Fake POD", "OPEN", "34.7,-86.8", "1 A St", "A B", "Driver  Nueve ", "2026-10-20 10:00:00"])
    ws.append([None] * 9)
    ws.append(["T2", "SPXHSV002", "Suspect Stolen", "CLOSED", "", "2 A St", "C D", "Cliente Prueba", "2026-10-19 09:00:00"])
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


class Falsa:
    def __init__(self):
        self.llamadas = []

    def rpc(self, n, payload):
        self.llamadas.append((n, payload))
        return {"inserted": 2, "updated": 0, "skipped": 0, "unlinked": 1}


class Ppc(unittest.TestCase):
    def test_leer(self):
        f = p.leer_ppc(excel())
        self.assertEqual([x["ticket_id"] for x in f], ["T1", "T2"])
        self.assertEqual(f[0]["driver"], "Driver Nueve")

    def test_importar(self):
        with tempfile.TemporaryDirectory() as d:
            ruta = Path(d) / "ppc.xlsx"
            ruta.write_bytes(excel())
            n = Falsa()
            r = p.importar_ppc(ruta, n, 48)
            self.assertEqual(n.llamadas[0][0], "return_claims_import")
            self.assertEqual(n.llamadas[0][1]["p_hours"], 48)
            self.assertEqual((r["inserted"], r["filas"]), (2, 2))

    def test_no_es_ppc(self):
        wb = Workbook()
        wb.active.append(["a", "b"])
        b = io.BytesIO()
        wb.save(b)
        with self.assertRaises(ValueError):
            p.leer_ppc(b.getvalue())


if __name__ == "__main__":
    unittest.main()
