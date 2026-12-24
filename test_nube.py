from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from retorno_auto import sincronizar_archivo
from sync_archuvo_nube import fecha_objetivo, main, pedir_paquetes
from test_retorno_auto import excel, fila, FalsaNube


class PruebasNube(unittest.TestCase):
    def test_dia_anterior_verano(self):
        self.assertEqual(fecha_objetivo(datetime(2026, 10, 20, 6, tzinfo=timezone.utc)), "2026-10-19")

    def test_dia_anterior_invierno(self):
        self.assertEqual(fecha_objetivo(datetime(2026, 12, 2, 7, tzinfo=timezone.utc)), "2026-12-01")

    def test_cambio_mes_y_ano(self):
        self.assertEqual(fecha_objetivo(datetime(2027, 1, 1, 7, tzinfo=timezone.utc)), "2026-12-31")

    def test_cambio_horario_no_cambia_fecha_objetivo(self):
        # El día del cambio de otoño hay dos 1am, ambas corresponden al mismo ayer.
        for hora in [6, 7]:
            self.assertEqual(fecha_objetivo(datetime(2026, 11, 1, hora, tzinfo=timezone.utc)), "2026-10-31")
        self.assertEqual(fecha_objetivo(datetime(2027, 3, 14, 7, tzinfo=timezone.utc)), "2027-03-13")

    def test_no_usa_fecha_utc(self):
        self.assertEqual(fecha_objetivo(datetime(2026, 10, 20, 2, tzinfo=timezone.utc)), "2026-10-18")

    def test_reporte_estable_entre_runners_y_nombres(self):
        with tempfile.TemporaryDirectory() as d:
            p, q = Path(d) / "a.xlsx", Path(d) / "b.xlsx"
            p.write_bytes(excel([fila()]))
            q.write_bytes(excel([fila()]))
            n = FalsaNube()
            sincronizar_archivo(p, n, huella_contenido=True)
            primero = n.calls[0][1]["p_id"]
            sincronizar_archivo(q, n, huella_contenido=True)
            self.assertEqual(primero, n.calls[2][1]["p_id"])
            q.write_bytes(excel([fila(status="OUT_FOR_DELIVERY")]))
            sincronizar_archivo(q, n, huella_contenido=True)
            self.assertNotEqual(primero, n.calls[4][1]["p_id"])

    def test_fecha_manual_ignorada_en_schedule_y_no_fallback(self):
        with patch.dict("os.environ", {"GITHUB_EVENT_NAME": "schedule", "FECHA_MANUAL": "2020-01-01"}), \
             patch("sync_archuvo_nube.requerido", return_value="solo-prueba"), \
             patch("sync_archuvo_nube.fecha_objetivo", return_value="2026-10-18"), \
             patch("sync_archuvo_nube.Nube") as nube, \
             patch("sync_archuvo_nube.comprobar_perfil"), \
             patch("sync_archuvo_nube.sesion_speedx"), \
             patch("sync_archuvo_nube.sx.iniciar_sesion"), \
             patch("sync_archuvo_nube.bajar_dia", return_value=([], [])) as bajar, \
             patch("sync_archuvo_nube.sx.construir_excel", return_value="a.xlsx"), \
             patch("sync_archuvo_nube.sincronizar_archivo", return_value=("hash", 0)) as importar:
            main()
            self.assertEqual(bajar.call_count, 1)
            self.assertEqual(bajar.call_args.args[2], "2026-10-18")
            self.assertTrue(importar.call_args.kwargs["huella_contenido"])

    def test_api_no_confunde_error_con_resultado_vacio(self):
        from unittest.mock import Mock
        s = Mock()
        s.get.return_value.status_code = 200
        for j in [{"code": 200}, {"code": 500, "data": []},
                  {"code": 200, "data": {}}, {"code": 200, "data": ["inválido"]}]:
            s.get.return_value.json.return_value = j
            with self.assertRaises(RuntimeError):
                pedir_paquetes(s, "UNDELIVERABLE", "2026-10-18")
        s.get.return_value.json.return_value = {"code": 200, "data": []}
        self.assertEqual(pedir_paquetes(s, "UNDELIVERABLE", "2026-10-18"), [])


if __name__ == "__main__":
    unittest.main()
