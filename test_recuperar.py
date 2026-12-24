# -*- coding: utf-8 -*-
import unittest
from unittest.mock import patch

import sync_route_parcel as sr


class R:
    status_code = 200

    def __init__(self, j):
        self.j = j

    def json(self):
        return self.j


class Sesion:
    """SpeedX falso: entregados por día."""
    def __init__(self, dias):
        self.dias = dias

    def get(self, url, params=None, timeout=0):
        n = self.dias.get(params["startTime"], 0)
        return R({"code": 200, "data": {"content": [
            {"driver": "Ana", "progress": {"success": n}},
            {"driver": " ", "progress": {"success": 9999}},  # sin driver: no cuenta
            {"driver": "Eva", "deliverDate": "2099-01-01", "progress": {"success": 9999}},  # otro día: no cuenta
            {"driver": "Luis", "progress": None}]}})


class Nube:
    def __init__(self, dias):
        self.dias = dias

    def rpc(self, nombre, payload):
        assert nombre == "return_portal_drivers"
        v = self.dias.get(payload["p_dia"], 0)
        if v is None:
            raise RuntimeError("HTTP 500")
        return {"drivers": [{"driver": "Ana", "asignados": v}]}


class Recuperar(unittest.TestCase):
    # Números reales de Huntsville, diciembre 2026: el 13 nunca se cargó (solo los 404 que mandó el portal).
    SX = {"2026-12-10": 3975, "2026-12-11": 7399, "2026-12-12": 5444, "2026-12-13": 3127}
    APP = {"2026-12-10": 4516, "2026-12-11": 9519, "2026-12-12": 9238, "2026-12-13": 404}

    def test_detecta_solo_el_dia_que_falta(self):
        self.assertEqual(sr.dias_incompletos(Sesion(self.SX), Nube(self.APP), "2026-12-14", 4), ["2026-12-13"])

    def test_ruta_sin_aceptar_no_cuenta(self):  # Tuscaloosa 12 dic: 80 entregados, 84 en la app
        self.assertEqual(sr.dias_incompletos(Sesion({"2026-12-12": 80}), Nube({"2026-12-12": 84}), "2026-12-14", 4), [])

    def test_dia_sin_rutas_no_se_pide(self):
        self.assertEqual(sr.dias_incompletos(Sesion({}), Nube({}), "2026-12-14", 4), [])

    def test_si_no_se_puede_comprobar_no_carga(self):
        self.assertEqual(sr.dias_incompletos(Sesion(self.SX), Nube({**self.APP, "2026-12-13": None}), "2026-12-14", 4), [])

    def test_carga_solo_nomina_y_avisa_los_fallidos(self):
        with patch.object(sr, "dias_incompletos", return_value=["2026-12-12", "2026-12-13"]), \
             patch.object(sr, "descargar_route_parcel", side_effect=["a.xlsx", RuntimeError("tarde")]), \
             patch.object(sr, "cargar_route_parcel", return_value={"filas": 5}) as cargar:
            self.assertEqual(sr.recuperar(None, None, "2026-12-14", "x"), ["2026-12-13"])
        self.assertTrue(cargar.call_args.kwargs["solo_nomina"])
        self.assertEqual(cargar.call_count, 1)


if __name__ == "__main__":
    unittest.main()
