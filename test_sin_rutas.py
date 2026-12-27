# -*- coding: utf-8 -*-
import io
import unittest
import zipfile
from unittest.mock import patch

import nomina_rapida as nr
import route_parcel_nube as rp
import sync_route_parcel as sr
import verificar_responsables as vr


def excel_vacio():
    """Libro sin hojas, como el que manda SpeedX un día sin rutas."""
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/></Types>')
        z.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>')
        z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets/></workbook>')
    return b.getvalue()


class SinRutas(unittest.TestCase):
    def test_excel_sin_hojas(self):
        with self.assertRaises(rp.SinRutas):
            rp.leer_route_parcel(excel_vacio())

    def correr(self, hechos, faltan=()):
        with patch.dict("os.environ", {"SPEEDX_USUARIO": "u", "SPEEDX_CLAVE": "c", "FECHA_MANUAL": "", "SOLO_NOMINA": ""}), \
             patch.object(sr, "Nube"), patch.object(sr.base, "cuenta_retornos"), patch.object(sr, "comprobar_admin"), \
             patch.object(sr.base, "sesion_speedx"), patch.object(sr.sx, "iniciar_sesion"), \
             patch.object(sr, "descargar_route_parcel", return_value="x"), \
             patch.object(sr, "cargar_route_parcel", side_effect=rp.SinRutas("vacío")), \
             patch.object(sr, "entregados_speedx", return_value=hechos), \
             patch.object(sr, "recuperar", return_value=list(faltan)) as rec:
            sr.main()
        self.assertEqual(rec.call_count, 1)  # un feriado no impide recuperar los días anteriores

    def test_feriado_termina_bien(self):
        self.correr(0)

    def test_vacio_con_entregas_es_error(self):
        with self.assertRaises(RuntimeError):
            self.correr(500)

    def test_feriado_pero_falta_otro_dia(self):
        with self.assertRaises(RuntimeError):
            self.correr(0, ["2026-12-24"])

    def test_nomina_de_hoy_sin_rutas(self):
        with patch.dict("os.environ", {"SPEEDX_USUARIO": "u", "SPEEDX_CLAVE": "c", "MODO": "intradia"}), \
             patch.object(nr, "Nube"), patch.object(nr.base, "cuenta_retornos"), patch.object(nr, "comprobar_admin"), \
             patch.object(nr.base, "sesion_speedx"), patch.object(nr.sx, "iniciar_sesion"), \
             patch.object(nr, "descargar_route_parcel", return_value="x"), \
             patch.object(nr, "cargar_y_limpiar", side_effect=rp.SinRutas("vacío")), \
             patch.object(sr, "entregados_speedx", return_value=0):
            self.assertEqual(nr.main(), 0)


class Cerrado(unittest.TestCase):
    def test_no_insiste(self):
        class R:
            status_code = 200

            def json(self):
                return {"code": 620, "msg": "Invalid request signature"}

        class S:
            n = 0

            def get(self, *a, **k):
                S.n += 1
                return R()
        filas, info = vr.revisar(S(), [{"tracking": "T%d" % i, "route_date": "2026-12-24", "driver": "A"} for i in range(9)],
                                 dormir=lambda x: None)
        self.assertEqual((S.n, filas, info["detenido"]), (1, [], vr.CERRADO))


if __name__ == "__main__":
    unittest.main()
