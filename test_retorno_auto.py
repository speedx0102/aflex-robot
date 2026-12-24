import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import Workbook

from retorno_auto import Nube, area, leer_excel, sincronizar_archivo, sincronizar_pendientes


def excel(fallidos=None, ruta=None, fecha="2026-10-18"):
    wb = Workbook()
    wb.active.title = "Fallidos"
    wb.create_sheet("Out for delivery")
    wb.create_sheet("Resumen").append(["Fecha de entrega", fecha])
    hdr = ["Tracking", "Estado", "Conductor", "Ruta", "Ultimo evento (hora local)", "Motivo del fallo"]
    for hoja, rows in zip(wb.worksheets[:2], (fallidos or [], ruta or [])):
        hoja.append(hdr)
        for row in rows:
            hoja.append(row)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def fila(tracking="SPX000000001", status="FAILED_ATTEMPT", hora="2026-10-19 00:15:00"):
    return [tracking, status, "  Driver   Prueba ", "US-HSV101-AM", hora, "Ausente"]


class FalsaNube:
    c = {"url": "https://example.test", "correo": "sync@example.test"}

    def __init__(self, fallar=False):
        self.subidos = []
        self.calls = []
        self.fallar = fallar

    def subir(self, ruta, datos):
        self.subidos.append((ruta, datos))

    def rpc(self, nombre, payload):
        self.calls.append((nombre, payload))
        if self.fallar and nombre == "return_import_chunk":
            self.fallar = False
            raise RuntimeError("Red simulada")
        return len(payload["p_rows"]) if nombre == "return_import_chunk" else 0


class Pruebas(unittest.TestCase):
    def test_ambas_hojas_fecha_y_campos(self):
        recs, meta = leer_excel(excel([fila()], [fila("SPX000000002", "OUT_FOR_DELIVERY")]), "a.xlsx")
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[1]["status"], "OUT_FOR_DELIVERY")
        self.assertEqual(recs[0]["delivery_date"], "2026-10-18")
        self.assertEqual(recs[0]["event_time"], "2026-10-19 00:15:00")
        self.assertEqual(recs[0]["driver"], "Driver Prueba")
        self.assertEqual(recs[0]["area"], "HSV101")
        self.assertEqual(meta["pending"], 2)

    def test_deduplicado_evento_y_empate(self):
        rows = [fila(status="FAILED_ATTEMPT", hora="2026-10-18 19:00:00"),
                fila(status="OLD", hora="2026-10-18 18:00:00")]
        recs, meta = leer_excel(excel(rows, [fila(status="OUT_FOR_DELIVERY", hora="2026-10-18 19:00:00")]), "a.xlsx")
        self.assertEqual(meta["duplicates"], 2)
        self.assertEqual(recs[0]["status"], "OUT_FOR_DELIVERY")

    def test_solo_en_ruta(self):
        self.assertEqual(len(leer_excel(excel([], [fila()]), "a.xlsx")[0]), 1)

    def test_vacio_no_crea_reporte(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.xlsx"
            p.write_bytes(excel())
            n = FalsaNube()
            self.assertEqual(sincronizar_archivo(p, n)[1], 0)
            self.assertEqual(n.calls, [])
            self.assertEqual(n.subidos, [])

    def test_invalido_rechazado_sin_omitir(self):
        for row in [fila("BAD"), fila(status=""), fila(hora="fecha inválida")]:
            with self.assertRaises(ValueError):
                leer_excel(excel([row]), "a.xlsx")
        with self.assertRaises(ValueError):
            leer_excel(excel([fila()], fecha="2026-02-30"), "a.xlsx")

    def test_area_igual_que_app(self):
        for ruta, esperado in [("US-HSV101-AM", "HSV101"), ("HSV-MIX", "HSV-MIX"),
                               ("US-MEM-AM", "MEM-OTROS"), ("", "SIN AREA")]:
            self.assertEqual(area(ruta), esperado)

    def test_lotes_y_conciliacion(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.xlsx"
            p.write_bytes(excel([fila("SPX%09d" % i) for i in range(601)]))
            n = FalsaNube()
            self.assertEqual(sincronizar_archivo(p, n)[1], 601)
            self.assertEqual([len(c[1]["p_rows"]) for c in n.calls[:-1]], [300, 300, 1])
            self.assertEqual(n.calls[-1][0], "return_reconcile_scans")

    def test_reintento_id_estable_y_checkpoint(self):
        with tempfile.TemporaryDirectory() as d:
            salida = Path(d) / "salida"
            salida.mkdir()
            (salida / "speedx_2026-10-18_0000.xlsx").write_bytes(excel([fila()]))
            n = FalsaNube(fallar=True)
            with self.assertRaises(RuntimeError):
                sincronizar_pendientes(d, n)
            self.assertFalse((Path(d) / ".retorno_estado.json").exists())
            primero = n.calls[0][1]["p_id"]
            self.assertEqual(sincronizar_pendientes(d, n), 1)
            self.assertEqual(n.calls[1][1]["p_id"], primero)
            cantidad = len(n.calls)
            self.assertEqual(sincronizar_pendientes(d, n), 0)
            self.assertEqual(len(n.calls), cantidad)
            self.assertTrue(json.loads((Path(d) / ".retorno_estado.json").read_text()))

    def test_conciliacion_fallida_no_completa(self):
        with tempfile.TemporaryDirectory() as d:
            salida = Path(d) / "salida"
            salida.mkdir()
            (salida / "speedx_2026-10-18.xlsx").write_bytes(excel([fila()]))
            n = FalsaNube()
            original = n.rpc
            def rpc(nombre, datos):
                if nombre == "return_reconcile_scans":
                    raise RuntimeError("Conciliación fallida")
                return original(nombre, datos)
            n.rpc = rpc
            with self.assertRaises(RuntimeError):
                sincronizar_pendientes(d, n)
            self.assertFalse((Path(d) / ".retorno_estado.json").exists())

    def test_cliente_401_renueva_y_503_reintenta(self):
        n = Nube({"url": "https://example.test", "clave_publica": "publica",
                  "correo": "test@example.test", "clave": "solo-prueba"})
        n.token = "token-prueba"
        class Respuesta:
            def __init__(self, status):
                self.status_code = status
        with patch.object(n, "login") as login, patch.object(
            n.s, "request", side_effect=[Respuesta(401), Respuesta(503), Respuesta(200)]
        ) as req, patch("retorno_auto.time.sleep"):
            self.assertEqual(n.enviar("GET", "/test").status_code, 200)
            self.assertEqual(req.call_count, 3)
            login.assert_called_once()

    def test_exportador_dispara_puente_despues_de_guardar(self):
        import sync_speedx as sx
        from datetime import timezone
        with patch.object(sx, "leer_config", return_value={"fecha": "2026-10-18"}), \
             patch.object(sx, "zona_horaria", return_value=timezone.utc), \
             patch.object(sx, "iniciar_sesion"), \
             patch.object(sx, "bajar_dia", return_value=([], [])), \
             patch.object(sx, "construir_excel", return_value="salida/test.xlsx") as guardar, \
             patch("retorno_auto.sincronizar_pendientes") as sync:
            sx.main()
            guardar.assert_called_once()
            sync.assert_called_once_with(sx.AQUI)


if __name__ == "__main__":
    unittest.main()
