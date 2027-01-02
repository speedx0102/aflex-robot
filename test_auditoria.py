# -*- coding: utf-8 -*-
import unittest
from collections import Counter
from datetime import date
from unittest.mock import patch

import nomina_rapida as nr
import route_parcel_nube as rp
import sync_route_parcel as sr


class Auditoria(unittest.TestCase):
    def correr(self, speedx, app, corregir="true", hechos=0):
        """Audita un solo día (2026-12-22). Devuelve (código de salida, veces que recargó)."""
        env = {"SPEEDX_USUARIO": "u", "SPEEDX_CLAVE": "c", "MODO": "auditar", "DIAS": "1", "CORREGIR": corregir,
               "GITHUB_STEP_SUMMARY": ""}
        lee = {"side_effect": speedx} if isinstance(speedx, Exception) else {"return_value": Counter(speedx)}
        with patch.dict("os.environ", env), \
             patch.object(nr, "Nube"), patch.object(nr.base, "cuenta_retornos"), patch.object(nr, "comprobar_admin"), \
             patch.object(nr.base, "sesion_speedx"), patch.object(nr.sx, "iniciar_sesion"), \
             patch.object(nr, "hoy_local", return_value=date(2026, 12, 23)), \
             patch.object(nr, "descargar_route_parcel", return_value="no-existe.xlsx"), \
             patch.object(nr, "entregados_por_driver", **lee), \
             patch.object(nr, "nomina_app", return_value={"2026-12-22": Counter(app)} if app else {}), \
             patch.object(sr, "entregados_speedx", return_value=hechos), \
             patch.object(nr, "cargar_y_limpiar") as carga:
            return nr.main(), carga.call_count

    def test_ruta_entregada_tarde(self):  # falta menos del 10 %: antes no se recuperaba
        self.assertEqual(self.correr({"a": 3315, "b": 147}, {"a": 3315}), (0, 1))

    def test_falta_un_paquete(self):
        self.assertEqual(self.correr({"a": 100}, {"a": 99}), (0, 1))

    def test_cuadra(self):
        self.assertEqual(self.correr({"a": 100}, {"a": 100}), (0, 0))

    def test_solo_revisar(self):
        self.assertEqual(self.correr({"a": 100}, {"a": 50}, corregir="false"), (0, 0))

    def test_reporte_incompleto_no_borra_nomina(self):
        self.assertEqual(self.correr({"a": 10}, {"a": 100}), (1, 0))

    def test_feriado(self):
        self.assertEqual(self.correr(rp.SinRutas("vacío"), {}), (0, 0))

    def test_vacio_con_entregas(self):
        self.assertEqual(self.correr(rp.SinRutas("vacío"), {}, hechos=500), (1, 0))

    def test_vacio_pero_app_tiene(self):
        self.assertEqual(self.correr(rp.SinRutas("vacío"), {"a": 5}), (1, 0))

    def test_cuenta_por_fecha_de_ruta(self):  # v83: las facturas van por Complete Time; la auditoría no
        nube = unittest.mock.Mock()
        nube.rpc.return_value = [{"route_date": "2026-12-22", "driver": "Ana  P", "packages": 3}]
        self.assertEqual(nr.nomina_app(nube, "2026-12-13"), {"2026-12-22": Counter({"ana p": 3})})
        nube.rpc.assert_called_once_with("return_pay_entregados_ruta", {"p_from": "2026-12-13"})


if __name__ == "__main__":
    unittest.main()
