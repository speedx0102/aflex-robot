# -*- coding: utf-8 -*-
import tempfile
import unittest

import sync_route_parcel as sr


class R:
    def __init__(self, j=None, content=b"", code=200):
        self._j, self.content, self.status_code = j, content, code

    def json(self):
        return self._j


class Sesion:
    def __init__(self, estados):
        self.estados, self.posts, self.n = estados, [], 0

    def get(self, url, params=None, timeout=0):
        if url.endswith("/dms-api/report-task"):
            self.n += 1
            items = [{"createdAt": 5, "type": "REPORT_FLEET_STATISTICS", "status": "SUCCESS"}]
            if self.posts:
                est = self.estados[min(self.n - 2, len(self.estados) - 1)]
                items.insert(0, {"createdAt": 9, "type": "REPORT_ROUTE_PARCELS", "status": est, "fileUrl": "https://spxblob.example/prod/route_parcel_info_1.xlsx?sig=abc"})
            return R({"code": 200, "data": {"content": items}})
        return R(content=b"PK" + b"0" * 2000)

    def post(self, url, params=None, json=None, timeout=0):
        self.posts.append((url, params, json))
        return R({"code": 200, "data": 0})


class Descarga(unittest.TestCase):
    def test_flujo_pendiente_y_luego_exito(self):
        s = Sesion(["PENDING", "PENDING", "SUCCESS"])
        with tempfile.TemporaryDirectory() as d:
            ruta = sr.descargar_route_parcel(s, "2026-10-20", d, espera=0, intentos=5, dormir=lambda x: None, bajar=lambda u: R(content=b"PK" + b"0" * 2000))
            self.assertTrue(ruta.endswith("route_parcel_2026-10-20.xlsx"))
        self.assertEqual(s.posts[0][1], {"type": "REPORT_ROUTE_PARCELS"})
        self.assertEqual(s.posts[0][2], {"condition": {"startTime": "2026-10-20", "endTime": "2026-10-20", "facilityCode": "HSV"}})

    def test_error_de_speedx(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError):
                sr.descargar_route_parcel(Sesion(["FAILED"]), "2026-10-20", d, espera=0, intentos=3, dormir=lambda x: None)

    def test_no_termina(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError):
                sr.descargar_route_parcel(Sesion(["PENDING"]), "2026-10-20", d, espera=0, intentos=3, dormir=lambda x: None)



class UrlTest(unittest.TestCase):
    def test_url_anidada_y_prioriza_xlsx(self):
        t = {"a": {"b": ["https://x.example/logo.png", "https://spxblob.example/dms/tmp/route_parcel_info_1.xlsx?sig=z"]}}
        self.assertTrue(sr.url_de(t).startswith("https://spxblob.example/dms/tmp/route_parcel_info_1.xlsx"))


if __name__ == "__main__":
    unittest.main()
