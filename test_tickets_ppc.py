# -*- coding: utf-8 -*-
import unittest
from datetime import datetime, timezone

import sync_tickets_ppc as t


class Resp:
    def __init__(self, data):
        self.status_code, self._d = 200, data

    def json(self):
        return {"code": 200, "data": self._d}


class Sesion:
    def __init__(self, paginas, detalles):
        self.paginas, self.detalles, self.pedidos = paginas, detalles, []

    def get(self, url, params=None, timeout=0):
        self.pedidos.append((url, dict(params or {})))
        if url.endswith("/list"):
            p = params["page"]
            return Resp({"content": self.paginas[p - 1], "totalPages": len(self.paginas)})
        return Resp(self.detalles[url.rsplit("/", 1)[1]])


def det(**k):
    base = {"trackingNo": "SPXHSV1", "recipientName": "Ana", "driverName": "raul medina", "address": "1 A St, Madison, AL",
            "latlng": "34.7147504,-86.7409262", "problemType": "DNR", "status": "WAITING_FOR_FEEDBACK",
            "createdAt": "2026-10-20T10:29:44", "deadline": "2026-10-22T10:29:42"}
    base.update(k)
    return base


AHORA = datetime(2026, 10, 21, 7, 0, tzinfo=timezone.utc)


class Tickets(unittest.TestCase):
    def test_paginas(self):
        s = Sesion([[{"id": 1, "ticketId": "A"}], [{"id": 2, "ticketId": "B"}]], {})
        self.assertEqual([x["ticketId"] for x in t.listar_tickets(s, "2026-10-17", "2026-10-21", dormir=lambda x: None)], ["A", "B"])
        self.assertEqual(s.pedidos[0][1]["facilityCode"], "HSV")

    def test_solo_esperando_y_datos(self):
        items = [{"id": 1, "ticketId": "A_OTHERS", "status": "WAITING_FOR_FEEDBACK"},
                 {"id": 2, "ticketId": "B", "status": "CLOSED"},
                 {"id": 3, "ticketId": "C", "status": "RESPONDED"}]
        s = Sesion([], {"1": det(), "2": det(status="CLOSED")})
        ab, ce, av = t.preparar(s, items, AHORA, dormir=lambda x: None)
        self.assertEqual(len(ab), 1)
        f = ab[0]
        self.assertEqual((f["kind"], f["coords"], f["address"], f["driver"]), ("DNR/Fake POD", "34.7147504,-86.7409262", "1 A St, Madison, AL", "raul medina"))
        self.assertEqual(f["_horas"], 27)  # 2026-10-22 10:29 UTC menos 2026-10-21 07:00 UTC
        self.assertEqual(f["created"], "2026-10-20 05:29:44")  # hora de Alabama (CDT)
        self.assertEqual([(c["ticket_id"], c["status"], c["driver"]) for c in ce], [("B", "CLOSED", "raul medina")])  # cerrado: conserva los datos
        self.assertEqual(av, [])

    def test_sin_status_en_lista_usa_detalle(self):
        items = [{"id": 1, "ticketId": "A"}, {"id": 2, "ticketId": "B"}]
        s = Sesion([], {"1": det(problemType="SPL", latlng=None), "2": det(status="CLOSED")})
        ab, ce, av = t.preparar(s, items, AHORA, dormir=lambda x: None)
        self.assertEqual((len(ab), len(ce)), (1, 1))
        self.assertEqual((ab[0]["kind"], ab[0]["coords"]), ("Suspect Stolen", ""))

    def test_vencido_en_speedx_entra_vencido(self):
        s = Sesion([], {"1": det(deadline="2026-10-21T06:00:00")})
        ab, ce, av = t.preparar(s, [{"id": 1, "ticketId": "A"}], AHORA, dormir=lambda x: None)
        self.assertEqual(len(ab), 1)
        self.assertEqual(ab[0]["deadline"], "2026-10-21T06:00:00+00:00")  # plazo real ya pasado: la base lo deja vencido
        self.assertIn("entra como vencido", av[0])

    def test_cerrado_lleva_su_plazo(self):
        s = Sesion([], {"2": det(status="CLOSED")})
        ab, ce, av = t.preparar(s, [{"id": 2, "ticketId": "B", "status": "CLOSED"}], AHORA, dormir=lambda x: None)
        self.assertEqual((ab, ce[0]["status"], ce[0]["deadline"]), ([], "CLOSED", "2026-10-22T10:29:42+00:00"))

    def test_subir_agrupa_por_plazo(self):
        class N:
            def __init__(self):
                self.l = []

            def rpc(self, n, p):
                self.l.append(p)
                return {"inserted": len(p["p_rows"]), "updated": 0, "skipped": 0, "unlinked": ["X"]}
        n = N()
        r = t.subir(n, [{"ticket_id": "A", "_horas": 27}, {"ticket_id": "B", "_horas": 27}, {"ticket_id": "C", "_horas": 40}],
                    [{"ticket_id": "D", "status": "CLOSED"}])
        self.assertEqual([(len(x["p_rows"]), x["p_hours"]) for x in n.l], [(2, 27), (1, 40), (1, 48)])
        self.assertEqual((r["inserted"], r["unlinked"]), (4, ["X"]))

    def test_offset(self):
        self.assertEqual(t.offset_texto(datetime(2026, 10, 21, 7, 0, tzinfo=timezone.utc)), "-05:00")


class RespF:
    def __init__(self, code=200, content=b"", data=None, text=""):
        self.status_code, self.content, self._d, self.text = code, content, data, text

    def json(self):
        return self._d


class NubeFotos:
    def __init__(self, ya=None):
        self.ya, self.subidas, self.rpcs = ya or [], [], []

    def enviar(self, m, ruta, **k):
        if m == "GET" and ruta.endswith("return_claims"):
            return RespF(data=[{"id": "11111111-1111-4111-8111-111111111111", "ticket_id": "A_OTHERS"}])
        if m == "GET":
            return RespF(data=self.ya)
        self.subidas.append((ruta, k["headers"]["Content-Type"], len(k["data"])))
        return RespF(200)

    def rpc(self, n, p):
        self.rpcs.append((n, p))
        return {"added": len(p["p_files"])}


JPG = b"\xff\xd8\xff\xe0" + b"x" * 50


class Fotos(unittest.TestCase):
    def test_sube_y_adjunta(self):
        import io as _io
        from PIL import Image
        b = _io.BytesIO()
        Image.new("RGB", (4, 4), "red").save(b, "PNG")
        fotos = {"http://a/1.jpg": JPG, "http://a/2.png": b.getvalue()}
        n = NubeFotos()
        nuevas, av = t.adjuntar_fotos(n, {"A_OTHERS": list(fotos)}, bajar=lambda u: RespF(200, fotos[u]))
        self.assertEqual((nuevas, av), (2, []))
        self.assertTrue(all("/claim-source/11111111-1111-4111-8111-111111111111/" in r and r.endswith(".jpg") and c == "image/jpeg" for r, c, _ in n.subidas))
        self.assertEqual(n.rpcs[0][0], "return_claim_attach_source")
        self.assertEqual(len(n.rpcs[0][1]["p_files"]), 2)

    def test_no_repite_ni_rompe(self):
        import hashlib
        dg = hashlib.sha256(JPG).hexdigest()
        n = NubeFotos(ya=[{"claim_id": "11111111-1111-4111-8111-111111111111", "digest": dg}])
        nuevas, av = t.adjuntar_fotos(n, {"A_OTHERS": ["u1", "u2"]}, bajar=lambda u: RespF(200, JPG) if u == "u1" else RespF(403))
        self.assertEqual((nuevas, n.subidas, n.rpcs), (0, [], []))
        self.assertEqual(len(av), 1)  # la foto que no se pudo bajar queda avisada


class CerrarAusentes(unittest.TestCase):
    class N:
        def __init__(self, falla=False):
            self.llamadas, self.falla = [], falla

        def rpc(self, n, payload):
            if self.falla:
                raise RuntimeError("return_claims_close_missing: HTTP 404")
            self.llamadas.append((n, payload))
            return 3

    def test_manda_todos_los_tickets_y_la_fecha(self):
        n = self.N()
        items = [{"ticketId": "A", "status": "CLOSED"}, {"ticketId": "B", "status": "RESPONDED"},
                 {"ticketId": " A "}, {"ticketId": ""}]
        self.assertEqual(t.cerrar_ausentes(n, items, "2026-10-26"), (3, None))
        nombre, p = n.llamadas[0]
        self.assertEqual(nombre, "return_claims_close_missing")
        self.assertEqual(p["p_tickets"], ["A", "B"])
        self.assertEqual(p["p_since"], "2026-10-26 00:00:00")

    def test_lista_vacia_no_cierra_nada(self):
        n = self.N()
        self.assertEqual(t.cerrar_ausentes(n, [], "2026-10-26"), (0, None))
        self.assertEqual(n.llamadas, [])

    def test_base_sin_la_sql_solo_avisa(self):
        cerrados, aviso = t.cerrar_ausentes(self.N(falla=True), [{"ticketId": "A"}], "2026-10-26")
        self.assertEqual(cerrados, 0)
        self.assertIn("SQL", aviso)


if __name__ == "__main__":
    unittest.main()
