# -*- coding: utf-8 -*-
"""Pruebas del robot de verificación sin llamadas a SpeedX ni a Retorno."""
import unittest

import verificar_responsables as vr
from test_responsables import CINCO, SIETE


class Ordenar(unittest.TestCase):
    def test_primero_las_nunca_verificadas_y_las_mas_recientes(self):
        pend = [{"tracking": "A", "route_date": "2026-10-15", "verified_verdict": "confirmed"},
                {"tracking": "B", "route_date": "2026-10-15", "verified_verdict": None},
                {"tracking": "C", "route_date": "2026-10-20"},
                {"tracking": "D", "route_date": "2026-10-18", "verified_verdict": "no_data"}]
        orden = [p["tracking"] for p in vr.ordenar(pend, azar=lambda x: x.reverse())]
        self.assertEqual(orden, ["C", "B", "D", "A"])

    def test_con_el_tope_se_terminan_revisando_todas(self):
        pend = [{"tracking": "T%03d" % i, "route_date": "2026-10-20", "driver": "X", "verified_verdict": "confirmed"} for i in range(30)]
        vistos = set()
        for _ in range(40):
            filas, _info = vr.revisar(None, vr.ordenar(list(pend)), consultar=lambda s, t: [], dormir=lambda x: None, maximo=10)
            vistos |= {f["tracking"] for f in filas}
        self.assertEqual(len(vistos), 30)


class Revisar(unittest.TestCase):
    def test_una_consulta_por_tracking_y_filas_para_la_base(self):
        llamadas = []

        def consultar(s, t):
            llamadas.append(t)
            if t == "ERR":
                raise RuntimeError("HTTP 500")
            return {"SPXHSV050803138652": SIETE, "SPXG": CINCO}.get(t, [])

        pend = [{"tracking": "SPXHSV050803138652", "route_date": "2026-10-21", "driver": "DRIVER SIETE"},
                {"tracking": "SPXHSV050803138652", "route_date": "2026-10-20", "driver": "DRIVER SIETE"},
                {"tracking": "SPXG", "route_date": "2026-10-21", "driver": "Driver Cinco"},
                {"tracking": "ERR", "route_date": "2026-10-21", "driver": "X"},
                {"tracking": "VACIO", "route_date": "2026-10-21", "driver": "Y"}]
        filas, info = vr.revisar(None, pend, consultar=consultar, dormir=lambda s: None, almacen={"dominguez"})
        self.assertEqual(llamadas, ["SPXHSV050803138652", "SPXG", "ERR", "VACIO"])
        self.assertEqual(len(filas), 4)
        self.assertEqual(filas[0]["responsable"], "Driver Cuatro prueba")
        self.assertEqual(filas[0]["tipo"], "persona")
        self.assertEqual(filas[1]["route_date"], "2026-10-20")
        self.assertEqual(filas[2]["responsable"], "Driver Seis")
        self.assertEqual(filas[3]["tipo"], "sin_datos")
        self.assertTrue(filas[0]["hora_ms"].isdigit())
        self.assertEqual(len(info["errores"]), 1)
        self.assertEqual(info["consultados"], 4)
        self.assertEqual(info["detenido"], "")

    def test_se_detiene_si_speedx_pide_parar(self):
        llamadas = []

        def consultar(s, t):
            llamadas.append(t)
            if t == "B":
                raise vr.Freno("SpeedX respondió HTTP 429")
            return []

        pend = [{"tracking": t, "route_date": "2026-10-21", "driver": "X"} for t in "ABCD"]
        filas, info = vr.revisar(None, pend, consultar=consultar, dormir=lambda s: None)
        self.assertEqual(llamadas, ["A", "B"])          # no insiste con C ni D
        self.assertEqual(len(filas), 1)                 # lo de A sí se guarda
        self.assertIn("429", info["detenido"])

    def test_se_detiene_tras_errores_seguidos_y_respeta_el_tope(self):
        llamadas = []

        def falla(s, t):
            llamadas.append(t)
            raise RuntimeError("HTTP 500")

        pend = [{"tracking": "T%d" % i, "route_date": "2026-10-21", "driver": "X"} for i in range(20)]
        _, info = vr.revisar(None, pend, consultar=falla, dormir=lambda s: None)
        self.assertEqual(len(llamadas), vr.MAX_ERRORES_SEGUIDOS)
        self.assertIn("errores seguidos", info["detenido"])
        llamadas.clear()
        _, info = vr.revisar(None, pend, consultar=lambda s, t: llamadas.append(t) or [], dormir=lambda s: None, maximo=7)
        self.assertEqual(len(llamadas), 7)
        self.assertIn("tope", info["detenido"])

    def test_pausa_entre_consultas(self):
        pausas = []
        pend = [{"tracking": t, "route_date": "2026-10-21", "driver": "X"} for t in "ABC"]
        vr.revisar(None, pend, consultar=lambda s, t: [], dormir=pausas.append)
        self.assertEqual(len(pausas), 3)
        self.assertTrue(all(vr.PAUSA <= p <= vr.PAUSA + 0.5 for p in pausas))


if __name__ == "__main__":
    unittest.main()


class AplicarPorPartes(unittest.TestCase):
    """v76: si la base se tarda (HTTP 500) la tanda se parte en dos; una fila mala no tumba la corrida."""

    def test_parte_en_dos_y_salta_la_mala(self):
        import verificar_responsables as vr

        class NubeLenta:
            def __init__(self):
                self.llamadas = []

            def rpc(self, nombre, payload):
                filas = payload["p_rows"]
                self.llamadas.append(len(filas))
                if len(filas) > 2 or any(f["tracking"] == "MALO" for f in filas):
                    raise RuntimeError("return_verify_apply: HTTP 500. Verifica permisos")
                return {"confirmed": len(filas)}

        filas = [{"tracking": "T%d" % i} for i in range(7)] + [{"tracking": "MALO"}]
        fallidas = []
        res = vr.aplicar(NubeLenta(), filas, fallidas)
        self.assertEqual(res["confirmed"], 7)
        self.assertEqual(fallidas, ["MALO"])

    def test_otros_errores_no_se_esconden(self):
        import verificar_responsables as vr

        class NubeSinPermiso:
            def rpc(self, nombre, payload):
                raise RuntimeError("return_verify_apply: HTTP 403. Verifica permisos")

        with self.assertRaises(RuntimeError):
            vr.aplicar(NubeSinPermiso(), [{"tracking": "A"}], [])
