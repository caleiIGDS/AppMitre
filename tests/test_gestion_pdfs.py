"""Manuales enlazados: persistencia, permisos y aislamiento en SQLite temporal."""
from contextlib import closing
import sqlite3
import unittest

import accesos
import crud
import gestion
import gestion_mcp
import test_gestion_pin


class ManualesPDF(unittest.TestCase):
    URL = 'https://drive.google.com/file/d/manual-sintetico/view?usp=sharing'
    RUTA = '/app/api/gestion/laboratorio/recursos/1'

    def setUp(self):
        self.f = test_gestion_pin.PinMovimientos()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.client = self.f.client
        with self.client.session_transaction() as ses:
            ses['acceso'] = {'tipo': 'admin', 'clave': accesos.huella_clave()}

    def guardar(self, datos=None, ruta=None, metodo='post', cabeceras=True):
        return getattr(self.client, metodo)(ruta or self.RUTA + '/pdfs',
            json=datos if datos is not None else {'nombre': 'Manual de uso', 'url': self.URL},
            headers={'X-Mitre': '1'} if cabeceras else {})

    def test_varios_pdfs_persisten_se_editan_y_se_quitan_sin_tocar_recurso(self):
        original = self.client.get(self.RUTA).json
        r = self.guardar({'nombre': '  Manual de uso  ', 'url': '  ' + self.URL + '  '})
        self.assertEqual(r.status_code, 200, r.json)
        pdf = r.json['pdfs'][0]
        self.assertEqual(pdf['nombre'], 'Manual de uso')
        self.assertEqual(pdf['url'], self.URL)
        self.assertGreater(r.json['version'], original['version'])
        r = self.guardar({'nombre': 'Guía rápida', 'url': self.URL + '#pagina=2'})
        self.assertEqual(len(r.json['pdfs']), 2)
        ruta = self.RUTA + f"/pdfs/{pdf['id']}"
        r = self.guardar({'nombre': 'Manual técnico', 'url': self.URL + '#pagina=3'}, ruta, 'put')
        self.assertEqual(r.json['pdfs'][0]['nombre'], 'Manual técnico')
        self.assertEqual(self.client.get(self.RUTA).json['pdfs'], r.json['pdfs'])
        with closing(sqlite3.connect(self.f.raiz / 'laboratorio.db')) as con:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM recurso_pdfs').fetchone()[0], 2)
        r = self.guardar({}, ruta, 'delete')
        self.assertEqual(len(r.json['pdfs']), 1)
        for campo in ('nombre', 'descripcion', 'cantidad', 'unidades', 'kit', 'fotos'):
            self.assertEqual(r.json[campo], original[campo])

    def test_rechaza_nombre_vacio_y_enlaces_ajenos_o_ejecutables(self):
        for url in ('', 'javascript:alert(1)', 'http://drive.google.com/file/d/a/view',
                    'https://example.com/a.pdf', 'https://drive.google.com.ejemplo.com/a',
                    'https://drive.google.com@evil.example/a', 'https://drive.google.com:abc/a',
                    'https://drive.google.com/a\nb', 'https://user@drive.google.com/a'):
            with self.subTest(url=url):
                self.assertEqual(self.guardar({'nombre': 'Manual', 'url': url}).status_code, 422)
        self.assertEqual(self.guardar({'nombre': '  ', 'url': self.URL}).status_code, 422)
        self.assertEqual(self.client.get(self.RUTA).json['pdfs'], [])

    def test_no_edita_otro_recurso_ni_otro_inventario(self):
        pdf = self.guardar().json['pdfs'][0]
        with closing(sqlite3.connect(self.f.raiz / 'laboratorio.db')) as con, con:
            con.execute("INSERT INTO recursos (id, nombre) VALUES (2, 'Otro recurso')")
        for ruta in (self.RUTA.replace('/1', '/2'), self.RUTA.replace('laboratorio', 'taller')):
            for metodo in ('put', 'delete'):
                r = self.guardar(ruta=ruta + f"/pdfs/{pdf['id']}", metodo=metodo)
                self.assertEqual(r.status_code, 404, r.json)
        self.assertEqual(len(self.client.get(self.RUTA).json['pdfs']), 1)
        self.assertEqual(self.guardar(ruta=self.RUTA.replace('/1', '/999') + '/pdfs').status_code, 404)

    def test_lectura_sin_edicion_y_csrf(self):
        pdf = self.guardar().json['pdfs'][0]
        self.assertEqual(self.guardar(cabeceras=False).status_code, 400)
        with self.client.session_transaction() as ses:
            ses['acceso'] = {'tipo': 'dispositivo', 'id': 1}
        self.assertEqual(self.client.get(self.RUTA).json['pdfs'][0], pdf)
        for metodo, ruta in (('post', self.RUTA + '/pdfs'),
                             ('put', self.RUTA + f"/pdfs/{pdf['id']}"),
                             ('delete', self.RUTA + f"/pdfs/{pdf['id']}")):
            self.assertEqual(self.guardar(ruta=ruta, metodo=metodo).status_code, 403)

    def test_invalida_cache_y_revision_mcp_y_aparece_en_detalle_agente(self):
        lista = self.RUTA.rsplit('/', 1)[0]
        etag = self.client.get(lista).headers['ETag']
        with closing(sqlite3.connect(self.f.raiz / 'laboratorio.db')) as con:
            con.row_factory = sqlite3.Row
            revision = gestion_mcp.revision_recurso(con.cursor(), 1)[1]
        pdf = self.guardar().json['pdfs'][0]
        self.assertEqual(self.client.get(lista, headers={'If-None-Match': etag}).status_code, 200)
        with closing(sqlite3.connect(self.f.raiz / 'laboratorio.db')) as con:
            con.row_factory = sqlite3.Row
            detalle, nueva = gestion_mcp.revision_recurso(con.cursor(), 1)
            self.assertNotEqual(revision, nueva)
            self.assertEqual(detalle['pdfs'], [pdf])
            secciones = gestion.secciones_detalle('recursos', 1, con.cursor())
            self.assertEqual(secciones[-1]['items'], [{'nombre': pdf['nombre'], 'url': pdf['url']}])

    def test_schema_aditivo_e_idempotente_preserva_recursos(self):
        with closing(sqlite3.connect(':memory:')) as con:
            con.row_factory = sqlite3.Row
            con.executescript(gestion.SCHEMA)
            con.execute("INSERT INTO recursos (nombre) VALUES ('Anterior')")
            con.execute('DROP TABLE recurso_pdfs')
            for _ in range(2):
                con.executescript(gestion.SCHEMA)
                gestion.migrar(con.cursor())
                crud.instalar_versionado(gestion, con.cursor())
            self.assertEqual(con.execute('SELECT nombre FROM recursos').fetchone()[0], 'Anterior')
            self.assertEqual(gestion.pdfs_recurso(con.cursor(), 1), [])


if __name__ == '__main__':
    unittest.main()
