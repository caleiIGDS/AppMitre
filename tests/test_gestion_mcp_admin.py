"""Administración MCP sobre SQLite y fotos sintéticas, sin tocar datos locales."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import threading
import unittest
from unittest.mock import patch
import uuid

from PIL import Image

import accesos
import crud
import fotos_disco
import gestion
import gestion_mcp_admin
import respaldos
import test_gestion_mcp
import mcp_registro


class AdministracionMCP(unittest.TestCase):
    def setUp(self):
        self.f = test_gestion_mcp.GestionMCP('test_inventario_completo_y_fotos')
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.raiz = Path(gestion.DIR_INVENTARIOS)
        for p in (patch.object(fotos_disco, 'MINI_DIR', str(self.raiz / 'mini')),
                  patch.object(respaldos, 'BACKUP_DIR', str(self.raiz / 'backups'))):
            p.start()
            self.addCleanup(p.stop)
        # Triggers de la app real: las escrituras MCP también invalidan la caché web.
        for slug in ('taller', 'otro'):
            with closing(sqlite3.connect(self.raiz / f'{slug}.db')) as con, con:
                con.executescript(gestion.SCHEMA)
                crud.instalar_versionado(gestion, con.cursor())
        self.f.app.register_blueprint(gestion.bp_api)
        self.f.app.register_blueprint(gestion.bp_api_registro)
        self.f.app.add_url_rule('/accesos/canjear/<token>', 'acceso_canjear_ver', lambda token: '')
        accesos.declarar(gestion.GRUPO_PERMISOS, gestion.PERMISOS, gestion.PERMISOS_AMBITO)
        self.web = self.f.app.test_client()
        with self.web.session_transaction() as ses:
            ses['acceso'] = {'tipo': 'admin', 'clave': accesos.huella_clave()}

    def rpc(self, herramienta, **args):
        return self.f.mcp('tools/call', {'name': herramienta, 'arguments': args},
                          headers={'Authorization': 'Bearer ' + self.f.ADMIN})

    def ok(self, herramienta, **args):
        r = self.rpc(herramienta, **args)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json['result']['isError'], r.text)
        return r.json['result']['structuredContent']

    def error(self, herramienta, **args):
        r = self.rpc(herramienta, **args)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json['result']['isError'], r.text)
        return r.json['result']

    def detalle(self, id=1, inventario='taller'):
        return self.ok('consultar_recurso', inventario=inventario, id=id)['recursos'][0]

    def cambio(self, nombre, id=1, inventario='taller', **args):
        return self.ok(nombre, inventario=inventario, id=id, revision=self.detalle(id, inventario)['revision'],
                       operacion=str(uuid.uuid4()), **args)

    def png(self, size=(3, 2)):
        archivo = BytesIO()
        Image.new('RGB', size, 'red').save(archivo, 'PNG')
        return base64.b64encode(archivo.getvalue()).decode()

    def test_descubrimiento_y_llamada_directa_solo_admin(self):
        nombres = {t['name'] for t in self.f.mcp('tools/list', headers={'Authorization': 'Bearer '+self.f.LECTURA}).json['result']['tools']}
        self.assertTrue(gestion_mcp_admin.NOMBRES.isdisjoint(nombres))
        for nombre in gestion_mcp_admin.NOMBRES:
            with self.subTest(nombre=nombre):
                self.assertEqual(self.f.tool_con_token(self.f.LECTURA, nombre).status_code, 403)
                self.assertEqual(self.f.tool_con_token(self.f.HORARIOS, nombre).status_code, 401)
        admin = self.f.mcp('tools/list', headers={'Authorization': 'Bearer '+self.f.ADMIN}).json['result']['tools']
        self.assertTrue(gestion_mcp_admin.NOMBRES <= {t['name'] for t in admin})
        for tool in admin:
            if tool['name'] in gestion_mcp_admin.MUTACIONES_RECURSO:
                self.assertFalse(tool['annotations']['readOnlyHint'])
                self.assertTrue(tool['annotations']['idempotentHint'])

    def test_crear_reintentar_editar_parcial_y_conflicto_web(self):
        args = dict(inventario='taller', operacion=str(uuid.uuid4()), campos={'nombre': 'Tester', 'cantidad': 2,
                    'descripcion': 'Original', 'estado': gestion.ESTADOS_RECURSO[0], 'alias': 'multímetro'})
        alta = self.ok('crear_recurso', **args)
        rid = alta['recurso']['id']
        repetida = self.ok('crear_recurso', **args)
        self.assertTrue(repetida['repetida'])
        self.assertEqual(repetida['recurso']['id'], rid)
        self.assertEqual(len(alta['recurso']['unidades']), 2)
        self.assertTrue(alta['recurso']['fecha_revision'])
        url = f'/app/api/gestion/taller/recursos/{rid}'
        web = self.web.get(url)
        self.assertEqual(web.status_code, 200, web.text)
        self.assertEqual(web.json['nombre'], 'Tester')
        self.assertEqual(web.json['version'], alta['recurso']['version'])
        self.error('crear_recurso', **{**args, 'campos': {'nombre': 'Distinto'}})
        anterior = self.detalle(rid)
        cambio = self.cambio('editar_recurso', rid, campos={'nombre': 'Tester nuevo'})
        self.assertEqual(cambio['recurso']['descripcion'], 'Original')
        self.assertEqual(cambio['recurso']['alias'], 'multímetro')
        self.error('editar_recurso', inventario='taller', id=rid, revision=anterior['revision'],
                   operacion=str(uuid.uuid4()), campos={'nombre': 'Pisado'})
        version = cambio['recurso']['version']
        web = self.web.get(url)
        editado = self.web.put(url, json={**web.json, 'descripcion': 'Editado en la app'}, headers={'X-Mitre': '1'})
        self.assertEqual(editado.status_code, 200, editado.text)
        self.error('editar_recurso', inventario='taller', id=rid, revision=cambio['recurso']['revision'],
                   operacion=str(uuid.uuid4()), campos={'nombre': 'Pisado'})
        self.assertGreater(editado.json['version'], version)
        self.assertEqual(self.detalle(rid)['descripcion'], 'Editado en la app')

    def test_validacion_campos_sin_escritura_ni_ids_fuera_de_inventario(self):
        for campos in ({'nombre': ''}, {'nombre': ' '}, {'nombre': 'Prueba', 'cantidad': -1},
                       {'nombre': 'Prueba', 'cantidad': True}, {'nombre': 'Prueba', 'cantidad': 'abc'},
                       {'nombre': 'Prueba', 'estado': 'Inventado'}, {'nombre': 'Prueba', 'fotos': '[]'}):
            self.error('crear_recurso', inventario='taller', operacion=str(uuid.uuid4()), campos=campos)
        original = self.detalle()
        self.error('editar_recurso', inventario='taller', id=1, revision=original['revision'],
                   operacion=str(uuid.uuid4()), campos={'cantidad': 8})
        for inv, rid in (('../taller', 1), ('otro', 1), ('taller', True)):
            self.error('editar_recurso', inventario=inv, id=rid, revision=original['revision'],
                       operacion=str(uuid.uuid4()), campos={'nombre': 'No'})
        self.assertEqual(self.detalle()['nombre'], original['nombre'])

    def test_bajas_y_reversion_con_historial_y_fotos_conservadas(self):
        antes = self.detalle()
        args = dict(inventario='taller', id=1, revision=antes['revision'], operacion=str(uuid.uuid4()), motivo='Rotura')
        baja = self.ok('eliminar_recurso', **args)
        self.assertEqual(baja['recurso']['estado'], gestion.ESTADO_BAJA)
        self.assertEqual(baja['recurso']['fotos'], antes['fotos'])
        self.ok('eliminar_recurso', **args)
        self.assertEqual(len(self.ok('consultar_bajas_recursos', inventario='taller')['bajas']), 1)
        self.assertNotIn(1, [r['id'] for r in self.ok('consultar_inventario', inventario='taller')['recursos']])
        actual = self.cambio('revertir_baja_recurso')
        self.assertEqual(actual['recurso']['estado'], gestion.ESTADOS_RECURSO[0])
        self.assertTrue(self.ok('consultar_bajas_recursos', inventario='taller')['bajas'][0]['revertida'])

    def test_unidades_movimientos_parciales_quitar_y_reversion(self):
        self.cambio('agregar_unidades_recurso', numeros=[2, 5])
        con = self.detalle()
        revision = con['revision']
        self.error('agregar_unidades_recurso', inventario='taller', id=1, revision=revision,
                   operacion=str(uuid.uuid4()), numeros=[5, 6])
        self.assertEqual(self.detalle()['revision'], revision)
        movido = self.cambio('mover_unidades_recurso', numeros=[2, 99], destino='Laboratorio')
        self.assertEqual(movido['resultado']['movidas'], [2])
        self.assertTrue(movido['resultado']['avisos'])
        cantidad = self.cambio('mover_unidades_recurso', cantidad=99, destino='Taller')
        self.assertEqual(len(cantidad['resultado']['movidas']), 5)
        self.assertTrue(cantidad['resultado']['avisos'])
        self.cambio('quitar_ubicacion_recurso', numeros=[2])
        self.assertEqual(next(u for u in self.detalle()['unidades'] if u['numero'] == 2)['ubicacion'], '')
        baja = self.cambio('eliminar_unidades_recurso', numeros=[2], motivo='Extravío')
        self.assertEqual(baja['resultado']['eliminadas'], [2])
        registro = self.ok('consultar_bajas_recursos', inventario='taller')['bajas'][0]
        self.cambio('revertir_baja_unidad', baja_id=registro['id'])
        self.assertIn(2, [u['numero'] for u in self.detalle()['unidades']])
        bajas = self.cambio('eliminar_unidades_recurso', numeros=[1, 2, 3, 4, 5], motivo='Rotura')
        self.assertEqual(len(bajas['recurso']['unidades']), 1)
        self.assertEqual(len(bajas['resultado']['conservadas']), 1)

    def test_kits_edicion_parcial_y_pertenencia(self):
        alta = self.cambio('agregar_item_kit', titulo='Fuente', cantidad='2', recurso_asignado='Caja 3')
        item = alta['resultado']['item_id']
        self.cambio('editar_item_kit', item_id=item, campos={'cantidad': '4'})
        kit = next(k for k in self.detalle()['kit'] if k['id'] == item)
        self.assertEqual((kit['titulo'], kit['cantidad'], kit['recurso_asignado']), ('Fuente', '4', 'Caja 3'))
        self.error('eliminar_item_kit', inventario='taller', id=2, revision=self.detalle(2)['revision'],
                   operacion=str(uuid.uuid4()), item_id=item)
        self.cambio('eliminar_item_kit', item_id=item)
        self.assertNotIn(item, [k['id'] for k in self.detalle()['kit']])

    def test_fotos_subir_reintentar_ordenar_rotar_y_borrar(self):
        imagen = self.png()
        args = dict(inventario='taller', id=1, revision=self.detalle()['revision'],
                    operacion=str(uuid.uuid4()), tipo='image/png', base64=imagen)
        subida = self.ok('subir_foto_recurso', **args)
        fid = subida['resultado']['foto_id']
        self.ok('subir_foto_recurso', **args)
        self.assertEqual(len(self.detalle()['fotos']), 3)
        self.assertEqual(Path(fotos_disco.ruta(fid, 'image/png')).read_bytes(), base64.b64decode(imagen))
        mini = fotos_disco.ruta_mini(fid, 'image/png')
        orden = [fid, 'b' * 32, 'a' * 32]
        self.cambio('ordenar_fotos_recurso', ids=orden)
        self.assertEqual([f['id'] for f in self.detalle()['fotos']], orden)
        self.error('ordenar_fotos_recurso', inventario='taller', id=1, revision=self.detalle()['revision'],
                   operacion=str(uuid.uuid4()), ids=[fid])
        girada = self.cambio('rotar_foto_recurso', foto_id=fid, grados=90)
        nuevo = girada['resultado']['foto_id']
        self.assertFalse(Path(fotos_disco.ruta(fid, 'image/png')).exists())
        self.assertFalse(Path(mini).exists())
        with Image.open(fotos_disco.ruta(nuevo, 'image/png')) as img:
            self.assertEqual(img.size, (2, 3))
        self.cambio('eliminar_foto_recurso', foto_id=nuevo)
        self.assertFalse(Path(fotos_disco.ruta(nuevo, 'image/png')).exists())
        self.assertEqual(len(self.detalle()['fotos']), 2)

    def test_fotos_invalidas_ajenas_y_rollback_no_dejan_archivos(self):
        anterior = self.detalle()
        for datos, tipo in (('no-base64', 'image/png'), (base64.b64encode(b'no imagen').decode(), 'image/png'),
                            (self.png(), 'image/jpeg')):
            self.error('subir_foto_recurso', inventario='taller', id=1, revision=anterior['revision'],
                       operacion=str(uuid.uuid4()), tipo=tipo, base64=datos)
        self.error('eliminar_foto_recurso', inventario='taller', id=2, revision=self.detalle(2)['revision'],
                   operacion=str(uuid.uuid4()), foto_id='a' * 32)
        self.assertTrue(Path(fotos_disco.ruta('a' * 32, 'image/png')).exists())
        with patch.object(gestion_mcp_admin, '_guardar_fotos', side_effect=ValueError('Fallo simulado')):
            self.error('subir_foto_recurso', inventario='taller', id=1, revision=anterior['revision'],
                       operacion=str(uuid.uuid4()), tipo='image/png', base64=self.png())
        self.assertEqual(len(list(self.raiz.glob('*.png'))), 2)
        self.assertEqual(self.detalle()['revision'], anterior['revision'])

    def test_foto_mayor_96kb_y_limites_por_token_y_operacion(self):
        # Imagen válida con suficiente contenido para superar el límite usual de RPC.
        salida = BytesIO()
        Image.effect_noise((350, 350), 100).save(salida, 'PNG')
        datos = base64.b64encode(salida.getvalue()).decode()
        self.assertGreater(len(datos), 96 * 1024)
        self.cambio('subir_foto_recurso', tipo='image/png', base64=datos)
        grande = dict(inventario='taller', operacion=str(uuid.uuid4()), campos={'nombre': 'x' * 100000})
        self.assertEqual(self.rpc('crear_recurso', **grande).status_code, 413)
        self.assertEqual(self.f.tool_con_token(self.f.LECTURA, 'subir_foto_recurso', base64=datos).status_code, 413)

    def test_administrar_inventarios_y_borrado_respaldado(self):
        creado = self.ok('crear_inventario', nombre='Banco nuevo', clave='clave-sintética')
        slug = creado['slug']
        actual = self.ok('editar_inventario', inventario=slug, revision=creado['revision'], nombre='Banco renombrado', clave='otra-sintética')
        self.assertEqual(actual['slug'], slug)
        self.assertEqual(actual['clave'], 'otra-sintética')
        self.error('editar_inventario', inventario=slug, revision=creado['revision'], nombre='Viejo')
        self.error('eliminar_inventario', inventario=slug, revision=actual['revision'], confirmar='Incorrecto')
        self.ok('crear_recurso', inventario=slug, operacion=str(uuid.uuid4()), campos={'nombre': 'Banco'})
        self.ok('eliminar_inventario', inventario=slug, revision=actual['revision'], confirmar='Banco renombrado')
        self.assertIsNone(gestion.inventario(slug))
        self.assertFalse((self.raiz / f'{slug}.db').exists())
        self.assertTrue(list((self.raiz / 'backups').glob(f"inv{creado['id']}-*.db")))

    def test_accesos_invitacion_y_revocacion_solo_del_ambito(self):
        invitacion = self.ok('invitar_a_inventario', inventario='taller', etiqueta='Docente', permisos=['gestion.leer', 'gestion.editar'])
        self.assertIn('/accesos/canjear/', invitacion['link'])
        with closing(accesos.conectar()) as con, con:
            fila = con.execute('SELECT id,permisos FROM invitaciones').fetchone()
            self.assertEqual(set(json.loads(fila['permisos'])), {'inv:1/gestion.leer', 'inv:1/gestion.editar'})
            iid = fila['id']
            con.execute('UPDATE dispositivos SET permisos=? WHERE id=1', (json.dumps(['inv:1/gestion.leer', 'inv:2/gestion.leer', 'salidas.editar']),))
        self.assertFalse(self.ok('anular_invitacion_inventario', inventario='otro', invitacion_id=iid)['anulada'])
        self.assertTrue(self.ok('anular_invitacion_inventario', inventario='taller', invitacion_id=iid)['anulada'])
        self.error('invitar_a_inventario', inventario='taller', etiqueta='No', permisos=['accesos.admin'])
        self.assertTrue(self.ok('quitar_acceso_inventario', inventario='taller', dispositivo_id=1)['quitado'])
        with closing(accesos.conectar()) as con:
            self.assertEqual(set(json.loads(con.execute('SELECT permisos FROM dispositivos WHERE id=1').fetchone()[0])),
                             {'inv:2/gestion.leer', 'salidas.editar'})

    def test_mcp_no_crea_sesion_web_y_token_consulta_conserva_recorte(self):
        r = self.rpc('esquema_recursos')
        self.assertNotIn('Set-Cookie', r.headers)
        self.assertEqual(self.f.app.test_client().get('/app/api/gestion/taller/recursos',
                         headers={'Authorization': 'Bearer '+self.f.ADMIN}).status_code, 401)
        self.cambio('editar_recurso', campos={'descripcion': 'Texto privado', 'alias': 'Término privado'})
        r = self.f.tool_con_token(self.f.LECTURA, 'consultar_recurso', inventario='taller', id=1)
        self.assertEqual(set(r.json['result']['structuredContent']['recursos'][0]), {'id', 'nombre', 'tipo', 'estado', 'cantidad'})

    def test_concurrencia_reintentos_y_contextos_de_inventario(self):
        args = dict(inventario='taller', operacion=str(uuid.uuid4()), campos={'nombre': 'Una sola vez'})
        def crear(_):
            return self.ok('crear_recurso', **args)['recurso']['id']
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(len(set(pool.map(crear, range(2)))), 1)
        barrera = threading.Barrier(2)
        def aislado(slug):
            with gestion.usando(slug):
                barrera.wait(timeout=5)
                return gestion.slug_activo()
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(aislado, ['taller', 'otro'])), ['taller', 'otro'])

    def test_migracion_conserva_recursos_y_crea_registro_operaciones(self):
        with closing(sqlite3.connect(self.raiz / 'taller.db')) as con, con:
            con.execute('DROP TABLE mcp_operaciones')
        gestion.init_inventario('taller')
        self.assertEqual(self.detalle()['nombre'], 'Pinzas')
        alta = self.ok('crear_recurso', inventario='taller', operacion=str(uuid.uuid4()), campos={'nombre': 'Tras migración'})
        self.assertEqual(alta['recurso']['nombre'], 'Tras migración')

    def historial(self):
        r = self.web.get('/app/api/gestion/registro-mcp')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers['Cache-Control'], 'no-store')
        return r.json['filas']

    def test_historial_solo_cambios_sin_consultas_fallos_ni_reintentos(self):
        self.detalle()
        self.ok('consultar_inventario', inventario='taller')
        self.ok('esquema_recursos')
        self.ok('consultar_administracion_inventario', inventario='taller')
        self.assertEqual(self.historial(), [])
        args = dict(inventario='taller', id=1, revision=self.detalle()['revision'],
                    operacion=str(uuid.uuid4()), campos={'nombre': 'Pinzas nuevas'})
        self.ok('editar_recurso', **args)
        self.ok('editar_recurso', **args)
        registro = self.historial()
        self.assertEqual(len(registro), 1)
        self.assertEqual(registro[0]['antes']['nombre'], 'Pinzas')
        self.assertEqual(registro[0]['despues']['nombre'], 'Pinzas nuevas')
        self.cambio('editar_recurso', campos={'nombre': 'Pinzas nuevas'})
        self.cambio('mover_unidades_recurso', numeros=[1], destino='Armario')
        self.cambio('quitar_ubicacion_recurso', numeros=[4])
        self.cambio('ordenar_fotos_recurso', ids=['a' * 32, 'b' * 32])
        self.error('editar_recurso', **{**args, 'operacion': str(uuid.uuid4())})
        self.assertEqual(len(self.historial()), 1)
        self.cambio('mover_unidades_recurso', numeros=[1, 3], destino='Laboratorio')
        self.assertEqual(len(self.historial()), 2)
        self.assertEqual(self.historial()[0]['despues']['unidades'][0]['ubicacion'], 'Laboratorio')

    def test_fallo_historial_revierte_el_cambio(self):
        original = self.detalle()
        with patch.object(mcp_registro, 'registrar', side_effect=ValueError('Historial no disponible')):
            self.error('editar_recurso', inventario='taller', id=1, revision=original['revision'],
                       operacion=str(uuid.uuid4()), campos={'nombre': 'No guardar'})
        self.assertEqual(self.detalle()['nombre'], 'Pinzas')
        self.assertEqual(self.historial(), [])

    def test_historial_se_respalda_aun_sin_inventarios(self):
        self.cambio('editar_recurso', campos={'nombre': 'Conservar registro'})
        with closing(gestion.conectar_registro()) as con, con:
            con.execute('DELETE FROM inventarios')
        gestion.init_db()
        copias = list((self.raiz / 'backups').glob('gestion-registro-*.db'))
        self.assertTrue(copias)
        with closing(sqlite3.connect(copias[-1])) as con:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM mcp_historial').fetchone()[0], 1)

    def test_historial_secretos_fotos_accesos_e_inventario_eliminado(self):
        alta = self.ok('crear_inventario', nombre='Transitorio', clave='clave-nunca-en-log')
        slug = alta['slug']
        self.ok('crear_recurso', inventario=slug, operacion=str(uuid.uuid4()), campos={'nombre': 'Equipo temporal'})
        actual = self.ok('editar_inventario', inventario=slug, revision=alta['revision'], clave='clave-nueva-privada')
        self.ok('eliminar_inventario', inventario=slug, revision=actual['revision'], confirmar='Transitorio')
        self.assertEqual(len(self.historial()), 4)
        self.assertEqual(self.historial()[0]['accion'], 'Eliminar inventario')
        invitacion = self.ok('invitar_a_inventario', inventario='taller', etiqueta='Docente', permisos=['gestion.leer'])
        self.cambio('subir_foto_recurso', tipo='image/png', base64=self.png())
        texto = json.dumps(self.historial())
        for secreto in ('clave-nunca-en-log', 'clave-nueva-privada', invitacion['link'].rsplit('/', 1)[-1], self.png(), self.f.ADMIN):
            self.assertNotIn(secreto, texto)
        self.assertIn('clave_cambiada', texto)
        self.assertNotIn('clave_hash', texto)
        self.ok('quitar_acceso_inventario', inventario='otro', dispositivo_id=1)
        self.assertEqual(len(self.historial()), 6)

    def test_historial_salidas_registra_campos_sin_datos_personales(self):
        campos = {'comunes.denominacion_proyecto': 'Visita sintética',
                  'personas': [{'rol': 'estudiante', 'apellido_nombre': 'Persona sintética', 'documento': 'DOC-NUNCA-EN-LOG'}]}
        operacion = str(uuid.uuid4())
        salida = self.ok('crear_salida', operacion=operacion, campos=campos)
        self.ok('crear_salida', operacion=operacion, campos=campos)
        consulta = self.ok('consultar_salida', id=salida['id'])
        self.ok('editar_salida', id=salida['id'], revision=consulta['revision'], campos={'comunes.denominacion_proyecto': 'Visita sintética'})
        self.assertEqual(len(self.historial()), 1)
        self.ok('editar_salida', id=salida['id'], revision=consulta['revision'], campos={'comunes.denominacion_proyecto': 'Visita nueva'})
        log = self.historial()
        self.assertEqual(len(log), 2)
        self.assertEqual(log[0]['area'], 'salidas')
        self.assertNotIn('DOC-NUNCA-EN-LOG', json.dumps(log))
        self.assertEqual(log[0]['despues']['campos_modificados'], ['comunes.denominacion_proyecto'])

    def test_historial_solo_sesion_admin_y_paginacion_filtros(self):
        url = '/app/api/gestion/registro-mcp'
        for cliente, status in ((self.f.anonimo, 401), (self.f.editor, 403)):
            self.assertEqual(cliente.get(url).status_code, status)
        self.assertEqual(self.f.anonimo.get(url, headers={'Authorization': 'Bearer '+self.f.ADMIN}).status_code, 401)
        with closing(accesos.conectar()) as con, con:
            con.execute("UPDATE dispositivos SET permisos='[\"*\"]' WHERE id=1")
        self.assertEqual(self.f.editor.get(url).status_code, 403)
        with closing(gestion.conectar_registro()) as con, con:
            for i in range(55):
                mcp_registro.registrar(con.cursor(), 'editar_recurso', {'nombre': 'Anterior'}, {'nombre': f'Nombre {i}'},
                                       inv={'slug': 'taller', 'nombre': 'Taller'}, objeto=f'Nombre {i}')
        primera = self.web.get(url).json
        self.assertEqual(len(primera['filas']), 50)
        segunda = self.web.get(url, query_string={'antes': primera['siguiente']}).json
        self.assertEqual(len(segunda['filas']), 5)
        self.assertFalse({f['id'] for f in primera['filas']} & {f['id'] for f in segunda['filas']})
        self.assertEqual(self.web.get(url, query_string={'inventario': 'otro'}).json['filas'], [])
        self.assertEqual(self.web.get(url, query_string={'area': 'salidas'}).json['filas'], [])
        self.assertEqual(len(self.web.get(url, query_string={'buscar': 'Nombre 54'}).json['filas']), 1)

    def test_http_real_creacion_consulta_y_rechazo_lectura(self):
        from test_mcp_tokens_http import TokensHTTP
        helper = TokensHTTP()
        # El fixture ya está preparado: no inicializarlo por segunda vez.
        from werkzeug.serving import make_server, WSGIRequestHandler
        class Silencioso(WSGIRequestHandler):
            def log(self, *args, **kwargs):
                pass
        server = make_server('127.0.0.1', 0, self.f.app, threaded=True, request_handler=Silencioso)
        hilo = threading.Thread(target=server.serve_forever, daemon=True)
        hilo.start()
        try:
            url = f'http://127.0.0.1:{server.server_port}/mcp/gestion'
            params = {'name': 'crear_recurso', 'arguments': {'inventario': 'taller', 'operacion': str(uuid.uuid4()), 'campos': {'nombre': 'HTTP'}}}
            self.assertEqual(helper.rpc(url, self.f.LECTURA, 'tools/call', params)[0], 403)
            status, data = helper.rpc(url, self.f.ADMIN, 'tools/call', params)
            self.assertEqual(status, 200)
            rid = data['result']['structuredContent']['recurso']['id']
            status, data = helper.rpc(url, self.f.ADMIN, 'tools/call', {'name': 'consultar_recurso', 'arguments': {'inventario': 'taller', 'id': rid}})
            self.assertEqual(data['result']['structuredContent']['recursos'][0]['nombre'], 'HTTP')
        finally:
            server.shutdown()
            hilo.join(timeout=5)
            server.server_close()
