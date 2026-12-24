# -*- coding: utf-8 -*-
"""Pruebas de la división por código postal con las rutas reales de HSV del 22-oct-2026 (sin llamar a SpeedX)."""
import copy
import json
import unittest
from pathlib import Path

import dividir_rutas as dr

FIX = json.loads(Path(__file__).with_name("fixtures").joinpath("rutas_hsv_20261022.json").read_text(encoding="utf-8"))
R2, R1 = FIX["4016195"], FIX["4016194"]


class Plan(unittest.TestCase):
    def test_igual_a_la_division_hecha_a_mano(self):
        g = dr.planear(R2["items"], 3)
        # Mismos 4 grupos, mismo orden y mismos trackings que la división real del video.
        self.assertEqual([sorted(x["trackings"]) for x in g], [sorted(x) for x in FIX["split_body_real"]])
        self.assertEqual([x["etiqueta"] for x in g], ["756", "757", "758", "824"])
        self.assertEqual([len(x["trackings"]) for x in g], [255, 244, 412, 73])

    def test_dos_digitos_como_en_el_video(self):
        self.assertEqual([x["etiqueta"] for x in dr.planear(R2["items"], 2)], ["56", "57", "58", "24"])

    def test_otra_ruta(self):
        g = dr.planear(R1["items"], 3)
        self.assertEqual([(x["etiqueta"], len(x["trackings"])) for x in g],
                         [("611", 55), ("613", 294), ("671", 27), ("749", 236)])
        self.assertEqual(sum(len(x["trackings"]) for x in g), len(R1["items"]))

    def test_unir_zip_pequenos_al_mas_cercano(self):
        g = dr.planear(R1["items"], 3, min_paquetes=60)
        self.assertEqual(sum(len(x["trackings"]) for x in g), 612)
        self.assertTrue(all(len(x["trackings"]) >= 60 for x in g), [(x["etiqueta"], len(x["trackings"])) for x in g])
        self.assertLess(len(g), 4)
        self.assertTrue(any(" y " in x["etiqueta"] for x in g))  # nombre combinado, ej. «611 y 671»
        for x in g:
            self.assertEqual(x["etiqueta"], dr.etiqueta(x["zips"], 3))

    def test_sin_zip_va_al_grupo_mas_grande(self):
        items = copy.deepcopy(R2["items"][:5]) + [{"trackingNo": "SPXSINZIP00001", "zipCode": None, "address": "", "lat": None, "lng": None}]
        g = dr.planear(items, 3)
        self.assertIn("SPXSINZIP00001", max(g, key=lambda x: len(x["trackings"]))["trackings"])

    def test_etiquetas_y_nombres(self):
        self.assertEqual(dr.etiqueta(["35671", "35611", "35613"], 3), "611, 613 y 671")
        self.assertEqual(dr.etiqueta(["35611", "35613"], 2), "11 y 13")
        self.assertTrue(dr.ya_tiene_etiqueta("1022-HSV002-batch8427:A 56"))
        self.assertFalse(dr.ya_tiene_etiqueta("1022-HSV002-batch8427:A"))
        self.assertFalse(dr.ya_tiene_etiqueta("1022-HSV002-batch8427"))


class FalsoSpeedX:
    """Imita las respuestas reales del HAR."""
    def __init__(self):
        self.rutas_ = [
            {"id": 4016195, "name": R2["routeName"], "alias": None, "driverId": None, "statStatus": "NO_START", "total": 984},
            {"id": 4016194, "name": R1["routeName"], "alias": None, "driverId": None, "statStatus": "NO_START", "total": 612},
            {"id": 1, "name": "1022-HSV009-batch8427:A 101", "alias": "A", "driverId": None, "statStatus": "NO_START", "total": 5},
            {"id": 2, "name": "1022-HSV005-batch8427", "alias": None, "driverId": 77, "statStatus": "ON_TRACK", "total": 9},
        ]
        self.detalles = {4016195: R2, 4016194: R1}
        self.splits, self.nombres = [], []

    def rutas(self, fecha):
        return self.rutas_

    def detalle(self, rid):
        return self.detalles[rid]

    def dividir(self, rid, grupos):
        self.splits.append((rid, grupos))
        base = self.detalles[rid]["routeName"]
        subs, todos = [], list(self.detalles[rid]["items"])
        for i, g in enumerate(grupos):
            sid = rid if i == 0 else rid * 10 + i
            ids = set(g["trackings"])
            self.detalles[sid] = {"items": [x for x in todos if x["trackingNo"] in ids]}
            subs.append({"name": "%s:%s" % (base, chr(65 + i)), "alias": chr(65 + i), "total": len(ids), "id": sid})
        return subs

    def renombrar(self, rid, nombre):
        self.nombres.append((rid, nombre))


class Proceso(unittest.TestCase):
    def test_vista_previa_no_cambia_nada(self):
        sx = FalsoSpeedX()
        filas = dr.procesar(sx, "2026-10-22", "vista_previa", 3, dormir=lambda s: None, log=lambda *a: None)
        self.assertEqual(sx.splits, [])
        self.assertEqual(sx.nombres, [])
        nuevos = [f["nuevo"] for f in filas if f["accion"] == "dividir"]
        self.assertIn("1022-HSV002-batch8427:A 756", nuevos)
        self.assertIn("1022-HSV002-batch8427:D 824", nuevos)
        self.assertNotIn("1022-HSV005-batch8427", [f["ruta"] for f in filas])  # ya salió: no se toca
        self.assertNotIn("1022-HSV009-batch8427:A 101", [f["ruta"] for f in filas])  # ya tiene nombre

    def test_dividir_y_nombrar(self):
        sx = FalsoSpeedX()
        dr.procesar(sx, "2026-10-22", "dividir", 3, dormir=lambda s: None, log=lambda *a: None)
        self.assertEqual([r for r, _ in sx.splits], [4016195, 4016194])
        self.assertEqual([[len(t) for t in [g["trackings"] for g in gs]] for _, gs in sx.splits][0], [255, 244, 412, 73])
        self.assertEqual(sx.nombres[:4], [(4016195, "1022-HSV002-batch8427:A 756"), (40161951, "1022-HSV002-batch8427:B 757"),
                                          (40161952, "1022-HSV002-batch8427:C 758"), (40161953, "1022-HSV002-batch8427:D 824")])
        self.assertEqual(len(sx.nombres), 8)


if __name__ == "__main__":
    unittest.main()
