"""Administración MCP: contratos explícitos sobre el motor y las reglas de Gestión."""
import base64
import binascii
from contextlib import closing
import hashlib
from io import BytesIO
import json
import re
import warnings

from flask import url_for
from PIL import Image, ImageOps, UnidentifiedImageError

import accesos
from config import ahora
import crud
import fotos_disco
import gestion
from gestion_mcp import detalle_admin, revision_recurso
from salidas_mcp_acceso import es_admin
import texto
import mcp_registro


MAX_FOTO = 24 * 1024 * 1024
ID = {'type': 'integer', 'minimum': 1}
TEXTO = {'type': 'string', 'maxLength': 12000}
NOMBRE = {'type': 'string', 'minLength': 1, 'maxLength': 200}
REVISION = {'type': 'string', 'pattern': '^[0-9a-f]{64}$'}
OPERACION = {'type': 'string', 'minLength': 8, 'maxLength': 128,
             'description': 'ID único (UUID). Reutilizalo con los mismos argumentos al reintentar.'}
NUMEROS = {'type': 'array', 'items': ID, 'minItems': 1, 'maxItems': 10000, 'uniqueItems': True}
FOTO_ID = {'type': 'string', 'pattern': '^[0-9a-f]{32}$'}
INV = {'inventario': {'type': 'string', 'minLength': 1, 'maxLength': 100}}
RECURSO = {**INV, 'id': ID}
CAMBIO = {**RECURSO, 'revision': REVISION, 'operacion': OPERACION}
CFG = gestion.ENTIDADES['recursos']


def _objeto(propiedades, requeridos=None):
    return {'type': 'object', 'properties': propiedades,
            'required': list(propiedades) if requeridos is None else requeridos,
            'additionalProperties': False}


def _campos(creando):
    campos = {}
    for campo in CFG['campos']:
        if campo.get('solo_alta') and not creando:
            continue
        if campo['nombre'] == 'cantidad':
            esquema = {'type': 'integer', 'minimum': 1, 'maximum': 10000}
        elif campo['tipo'] == 'select':
            esquema = {'type': 'string', 'enum': ['', *campo['opciones']]}
        else:
            esquema = TEXTO
        campos[campo['nombre']] = esquema
    campos['alias'] = TEXTO
    return {**_objeto(campos, ['nombre'] if creando else []), 'minProperties': 1}


def _tool(nombre, descripcion, propiedades, requeridos=None, lectura=False, repetible=True):
    return {'name': nombre, 'description': descripcion, 'inputSchema': _objeto(propiedades, requeridos),
            'annotations': {'readOnlyHint': lectura, 'destructiveHint': not lectura,
                            'idempotentHint': lectura or repetible, 'openWorldHint': False}}


TOOLS = [
    _tool('esquema_recursos', 'Campos, estados, motivos y reglas de administración de recursos.', {}, lectura=True),
    _tool('crear_recurso', 'Crea un recurso y sus unidades. Reutilizá operación para no duplicarlo.',
          {**INV, 'operacion': OPERACION, 'campos': _campos(True)}),
    _tool('editar_recurso', 'Cambia solo los campos indicados; consultá primero la revisión del recurso.',
          {**CAMBIO, 'campos': _campos(False)}),
    _tool('eliminar_recurso', 'Da de baja con motivo e historial; conserva la ficha, unidades y fotos.',
          {**CAMBIO, 'motivo': NOMBRE, 'detalle': TEXTO}, [*CAMBIO, 'motivo']),
    _tool('revertir_baja_recurso', 'Revierte la baja y devuelve el recurso al inventario.', CAMBIO),
    _tool('agregar_unidades_recurso', 'Agrega unidades con números explícitos, sin duplicados.', {**CAMBIO, 'numeros': NUMEROS}),
    _tool('eliminar_unidades_recurso', 'Da de baja unidades con motivo. Conserva al menos una; informa las eliminadas.',
          {**CAMBIO, 'numeros': NUMEROS, 'motivo': NOMBRE, 'detalle': TEXTO}, [*CAMBIO, 'numeros', 'motivo']),
    _tool('mover_unidades_recurso', 'Mueve números puntuales o una cantidad. Informa movimientos parciales y avisos.',
          {**CAMBIO, 'destino': NOMBRE, 'numeros': NUMEROS, 'cantidad': {**ID, 'maximum': 10000}, 'origen': TEXTO},
          [*CAMBIO, 'destino']),
    _tool('quitar_ubicacion_recurso', 'Deja las unidades indicadas sin ubicación, sin darlas de baja.', {**CAMBIO, 'numeros': NUMEROS}),
    _tool('consultar_bajas_recursos', 'Historial de bajas de recursos y unidades, incluidas las revertidas.', INV, lectura=True),
    _tool('revertir_baja_unidad', 'Restaura la unidad de una baja si su número sigue libre.', {**CAMBIO, 'baja_id': ID}),
    _tool('agregar_item_kit', 'Agrega un componente al kit, con cantidad y asignación en texto libre.',
          {**CAMBIO, 'titulo': NOMBRE, 'cantidad': TEXTO, 'recurso_asignado': TEXTO}, [*CAMBIO, 'titulo']),
    _tool('editar_item_kit', 'Cambia solo los campos indicados de un componente del kit.',
          {**CAMBIO, 'item_id': ID, 'campos': {**_objeto({'titulo': NOMBRE, 'cantidad': TEXTO, 'recurso_asignado': TEXTO}, []), 'minProperties': 1}}),
    _tool('eliminar_item_kit', 'Elimina un componente del kit indicado.', {**CAMBIO, 'item_id': ID}),
    _tool('subir_foto_recurso', 'Adjunta una imagen real en base64, hasta 24 MiB. No acepta URL ni rutas del servidor.',
          {**CAMBIO, 'tipo': {'type': 'string', 'enum': ['image/png', 'image/jpeg', 'image/webp', 'image/gif']},
           'base64': {'type': 'string', 'minLength': 1, 'maxLength': MAX_FOTO * 4 // 3}}),
    _tool('eliminar_foto_recurso', 'Elimina una foto perteneciente al recurso.', {**CAMBIO, 'foto_id': FOTO_ID}),
    _tool('rotar_foto_recurso', 'Gira la foto en sentido horario y actualiza también la miniatura.',
          {**CAMBIO, 'foto_id': FOTO_ID, 'grados': {'type': 'integer', 'enum': [90, 180, 270]}}),
    _tool('ordenar_fotos_recurso', 'Guarda el orden completo de las fotos del recurso.',
          {**CAMBIO, 'ids': {'type': 'array', 'items': FOTO_ID, 'uniqueItems': True}}),
    _tool('consultar_administracion_inventario', 'Nombre, clave y revisión del inventario. Solo administración.', INV, lectura=True),
    _tool('crear_inventario', 'Crea un inventario vacío. Antes de reintentar comprobá si ya existe.',
          {'nombre': {**NOMBRE, 'minLength': 2, 'maxLength': 80}, 'clave': {**NOMBRE, 'maxLength': 1000}}, repetible=False),
    _tool('editar_inventario', 'Renombra o cambia la clave. El slug se conserva. Requiere la revisión administrativa.',
          {**INV, 'revision': REVISION, 'nombre': {**NOMBRE, 'minLength': 2, 'maxLength': 80}, 'clave': {**NOMBRE, 'maxLength': 1000}},
          [*INV, 'revision'], repetible=False),
    _tool('eliminar_inventario', 'Elimina todo el inventario con respaldo. Requiere revisión y confirmar el nombre.',
          {**INV, 'revision': REVISION, 'confirmar': NOMBRE}, repetible=False),
    _tool('consultar_accesos_inventario', 'Dispositivos, invitaciones y permisos del inventario.', INV, lectura=True),
    _tool('invitar_a_inventario', 'Crea un link con permisos solo de este inventario. No lo envía a nadie. Comprobá antes de reintentar.',
          {**INV, 'etiqueta': {**NOMBRE, 'minLength': 2, 'maxLength': 80},
           'permisos': {'type': 'array', 'items': {'type': 'string', 'enum': sorted(gestion.PERMISOS_AMBITO)}, 'minItems': 1, 'uniqueItems': True},
           'multiuso': {'type': 'boolean'}}, [*INV, 'etiqueta', 'permisos'], repetible=False),
    _tool('quitar_acceso_inventario', 'Quita los permisos del dispositivo solo en este inventario.', {**INV, 'dispositivo_id': ID}, repetible=False),
    _tool('anular_invitacion_inventario', 'Anula una invitación de este inventario.', {**INV, 'invitacion_id': ID}, repetible=False),
]
POR_NOMBRE = {t['name']: t for t in TOOLS}
NOMBRES = frozenset(POR_NOMBRE)
MUTACIONES_RECURSO = {t['name'] for t in TOOLS if 'operacion' in t['inputSchema']['properties']}


def herramientas():
    return TOOLS if es_admin() else []


def _validar(valor, esquema, ruta='argumentos'):
    """Valida el subconjunto JSON Schema de los contratos anteriores también al ejecutar."""
    tipo = esquema['type']
    valido = {'object': isinstance(valor, dict), 'array': isinstance(valor, list),
              'string': isinstance(valor, str), 'integer': type(valor) is int,
              'boolean': type(valor) is bool}[tipo]
    if not valido:
        raise ValueError(f'{ruta}: tipo no válido ({tipo}).')
    if 'enum' in esquema and valor not in esquema['enum']:
        raise ValueError(f'{ruta}: opción no válida.')
    if tipo == 'object':
        propiedades = esquema['properties']
        if set(valor) - set(propiedades) or set(esquema['required']) - set(valor) or len(valor) < esquema.get('minProperties', 0):
            raise ValueError(f'{ruta}: faltan campos o hay campos no admitidos.')
        for clave, v in valor.items():
            _validar(v, propiedades[clave], f'{ruta}.{clave}')
    elif tipo == 'array':
        if not esquema.get('minItems', 0) <= len(valor) <= esquema.get('maxItems', 10000):
            raise ValueError(f'{ruta}: cantidad de elementos no válida.')
        if esquema.get('uniqueItems') and len({json.dumps(v, sort_keys=True) for v in valor}) != len(valor):
            raise ValueError(f'{ruta}: elementos repetidos.')
        for v in valor:
            _validar(v, esquema['items'], ruta)
    elif tipo == 'string':
        if (not esquema.get('minLength', 0) <= len(valor) <= esquema.get('maxLength', 12000)
                or '\x00' in valor or (esquema.get('minLength') and not valor.strip())
                or ('pattern' in esquema and not re.fullmatch(esquema['pattern'], valor))):
            raise ValueError(f'{ruta}: texto no válido.')
    elif tipo == 'integer' and not esquema.get('minimum', -1) <= valor <= esquema.get('maximum', 2**63 - 1):
        raise ValueError(f'{ruta}: número fuera de rango.')


def _huella(valor):
    return hashlib.sha256(json.dumps(valor, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _imagen(crudo, tipo):
    formatos = {'image/png': 'PNG', 'image/jpeg': 'JPEG', 'image/webp': 'WEBP', 'image/gif': 'GIF'}
    if not crudo or len(crudo) > MAX_FOTO:
        raise ValueError('Imagen vacía o mayor a 24 MiB.')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(BytesIO(crudo)) as img:
                if img.format != formatos.get(tipo):
                    raise ValueError('El tipo no coincide con la imagen.')
                img.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError('Imagen no válida.') from exc


def _foto(cur, rid, fid):
    fotos = detalle_admin(cur, rid)['fotos']
    foto = next((f for f in fotos if f['id'] == fid), None)
    if foto is None:
        raise ValueError('La foto no pertenece al recurso indicado.')
    return fotos, foto


def _guardar_fotos(cur, rid, fotos):
    cur.execute('UPDATE recursos SET fotos=? WHERE id=?', (json.dumps(fotos), rid))


def _mutar(cur, nombre, args, nuevas, borrar):
    rid = args.get('id')
    if nombre in ('crear_recurso', 'editar_recurso'):
        creando = nombre == 'crear_recurso'
        valores = {k: str(v).strip() for k, v in args['campos'].items() if k != 'alias'}
        if creando:
            valores = {'tipo': '', 'descripcion': '', 'estado': gestion.ESTADOS_RECURSO[0],
                       'valor': '', 'cantidad': '1',
                       'fecha_revision': ahora().strftime(gestion.FORMATO_FECHA_REVISION), **valores}
        errores = crud._validar(CFG, valores, dict(cur.execute('SELECT * FROM recursos WHERE id=?', (rid,)).fetchone()) if rid else None)
        if errores:
            raise ValueError('; '.join(errores.values()))
        if valores:
            rid = crud._guardar(gestion, 'recursos', CFG, cur, valores, {}, None if creando else rid)
        if 'alias' in args['campos']:
            gestion.guardar_alias(cur, rid, args['campos']['alias'])
        if creando:
            gestion._asegurar_unidades(cur, rid)
        return rid, {}
    if nombre == 'eliminar_recurso':
        if not gestion.dar_de_baja(cur, rid, args['motivo'], args.get('detalle', '')):
            raise ValueError('El motivo de baja es obligatorio.')
    elif nombre == 'revertir_baja_recurso':
        if not gestion.revertir_baja(cur, rid):
            raise ValueError('El recurso no está dado de baja.')
    elif nombre == 'agregar_unidades_recurso':
        error = gestion.agregar_unidades(cur, rid, args['numeros'])
        if error:
            raise ValueError(error)
    elif nombre == 'eliminar_unidades_recurso':
        eliminadas = gestion.eliminar_unidades(cur, rid, args['numeros'], args['motivo'], args.get('detalle', ''))
        return rid, {'eliminadas': eliminadas, 'conservadas': sorted(set(args['numeros']) - set(eliminadas))}
    elif nombre == 'mover_unidades_recurso':
        if ('numeros' in args) == ('cantidad' in args):
            raise ValueError('Indicá números o cantidad, una sola opción.')
        resultado = gestion.mover_unidades(cur, rid, args['destino'], numeros=args.get('numeros'),
                                           cantidad=args.get('cantidad'), origen=args.get('origen'))
        if not resultado['ok']:
            raise ValueError(resultado['error'])
        return rid, resultado
    elif nombre == 'quitar_ubicacion_recurso':
        existentes = {u['numero'] for u in gestion.unidades_recurso(cur, rid)}
        if set(args['numeros']) - existentes:
            raise ValueError('Alguna unidad no existe en este recurso.')
        cur.executemany("UPDATE recurso_unidades SET ubicacion='' WHERE recurso_id=? AND numero=?",
                        [(rid, n) for n in args['numeros']])
    elif nombre == 'revertir_baja_unidad':
        baja = cur.execute('SELECT recurso_id FROM recurso_bajas WHERE id=?', (args['baja_id'],)).fetchone()
        if not baja or baja['recurso_id'] != rid or not gestion.revertir_baja_unidad(cur, args['baja_id']):
            raise ValueError('La baja no corresponde al recurso o no puede revertirse.')
    elif nombre == 'agregar_item_kit':
        cur.execute('INSERT INTO kit_items(recurso_id,titulo,cantidad,recurso_asignado) VALUES (?,?,?,?)',
                    (rid, args['titulo'].strip(), args.get('cantidad', '').strip(), args.get('recurso_asignado', '').strip()))
        return rid, {'item_id': cur.lastrowid}
    elif nombre == 'editar_item_kit':
        if not gestion.editar_kit_item(cur, rid, args['item_id'], **{k: v.strip() for k, v in args['campos'].items()}):
            raise ValueError('El componente no pertenece a este recurso.')
    elif nombre == 'eliminar_item_kit':
        if not gestion.eliminar_kit_item(cur, rid, args['item_id']):
            raise ValueError('El componente no pertenece a este recurso.')
    elif nombre == 'subir_foto_recurso':
        try:
            crudo = base64.b64decode(args['base64'], validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError('Base64 de imagen no válido.') from exc
        _imagen(crudo, args['tipo'])
        fid = fotos_disco.guardar(args['base64'], args['tipo'])
        nuevas.append((fid, args['tipo']))
        fotos = detalle_admin(cur, rid)['fotos']
        fotos.append({'id': fid, 'tipo': args['tipo'], 'fecha': ahora().isoformat()})
        _guardar_fotos(cur, rid, fotos)
        return rid, {'foto_id': fid}
    elif nombre == 'eliminar_foto_recurso':
        fotos, foto = _foto(cur, rid, args['foto_id'])
        _guardar_fotos(cur, rid, [f for f in fotos if f['id'] != foto['id']])
        borrar.append((foto['id'], foto['tipo']))
    elif nombre == 'rotar_foto_recurso':
        fotos, foto = _foto(cur, rid, args['foto_id'])
        try:
            crudo = _leer_foto(foto)
            _imagen(crudo, foto['tipo'])
            with Image.open(BytesIO(crudo)) as img:
                salida = BytesIO()
                ImageOps.exif_transpose(img).rotate(-args['grados'], expand=True).save(salida, 'PNG')
                if salida.tell() > MAX_FOTO:
                    raise ValueError('La imagen girada supera 24 MiB.')
        except (OSError, ValueError) as exc:
            raise ValueError('No se pudo girar esta foto.') from exc
        # Archivo nuevo: si falla el commit la imagen anterior sigue intacta.
        fid = fotos_disco.guardar(base64.b64encode(salida.getvalue()).decode(), 'image/png')
        nuevas.append((fid, 'image/png'))
        borrar.append((foto['id'], foto['tipo']))
        foto.update(id=fid, tipo='image/png', girada=ahora().isoformat())
        _guardar_fotos(cur, rid, fotos)
        return rid, {'foto_id': fid}
    elif nombre == 'ordenar_fotos_recurso':
        fotos = detalle_admin(cur, rid)['fotos']
        por_id = {f['id']: f for f in fotos}
        if set(args['ids']) != set(por_id):
            raise ValueError('El orden debe contener todas las fotos actuales, sin repetir.')
        _guardar_fotos(cur, rid, [por_id[fid] for fid in args['ids']])
    else:
        raise ValueError('Operación no disponible.')
    return rid, {}


def _leer_foto(foto):
    with open(fotos_disco.ruta(foto['id'], foto['tipo']), 'rb') as archivo:
        return archivo.read(MAX_FOTO + 1)


def _cambiar_recurso(nombre, args):
    nuevas, borrar = [], []
    try:
        with closing(gestion.conectar()) as con, con:
            mcp_registro.adjuntar(con)
            con.execute('BEGIN IMMEDIATE')
            cur = con.cursor()
            huella = _huella([nombre, args])
            previa = cur.execute('SELECT huella, resultado FROM mcp_operaciones WHERE operacion=?', (args['operacion'],)).fetchone()
            if previa:
                if previa['huella'] != huella:
                    raise ValueError('Esta operación ya se usó con otros argumentos. Usá un identificador nuevo.')
                return {**json.loads(previa['resultado']), 'repetida': True}
            if nombre != 'crear_recurso':
                _datos, revision = revision_recurso(cur, args['id'])
                if revision != args['revision']:
                    raise ValueError('Conflicto: el recurso cambió. Consultá su revisión y revisá los cambios antes de reintentar.')
            antes = mcp_registro.recurso(cur, args['id']) if nombre != 'crear_recurso' else None
            rid, resultado = _mutar(cur, nombre, args, nuevas, borrar)
            salida = {'inventario': args['inventario'], 'recurso': detalle_admin(cur, rid), 'resultado': resultado}
            mcp_registro.registrar(cur, nombre, antes, mcp_registro.recurso(cur, rid),
                                   inv=gestion.inventario(args['inventario']), objeto=salida['recurso']['nombre'],
                                   operacion=args['operacion'], adjunto=True)
            cur.execute('INSERT INTO mcp_operaciones(operacion,huella,resultado) VALUES(?,?,?)',
                        (args['operacion'], huella, json.dumps(salida, ensure_ascii=False)))
    except Exception:
        for fid, tipo in nuevas:
            fotos_disco.eliminar(fid, tipo)
        raise
    for fid, tipo in borrar:
        fotos_disco.eliminar(fid, tipo)
    return salida


def _administracion(inv):
    return {'id': inv['id'], 'slug': inv['slug'], 'nombre': inv['nombre'],
            'clave': gestion.clave_visible(inv), 'revision': _huella(inv)}


def _administrar(nombre, args, inv):
    if nombre == 'consultar_administracion_inventario':
        return _administracion(inv)
    if nombre in ('editar_inventario', 'eliminar_inventario'):
        with closing(gestion.conectar_registro()) as con, con:
            con.execute('BEGIN IMMEDIATE')
            actual = con.execute('SELECT * FROM inventarios WHERE id=?', (inv['id'],)).fetchone()
            if actual is None or args['revision'] != _huella(dict(actual)):
                raise ValueError('El inventario cambió. Consultá de nuevo su administración.')
            if nombre == 'eliminar_inventario':
                if texto.norm(args['confirmar']) != texto.norm(actual['nombre']):
                    raise ValueError('Para eliminar confirmá el nombre exacto del inventario.')
                mcp_registro.registrar(con.cursor(), nombre, dict(actual), None, inv=inv, objeto=actual['nombre'])
                gestion.eliminar_inventario(inv['id'], con=con)
                return {'eliminado': inv['slug']}
            if not ({'nombre', 'clave'} & set(args)):
                raise ValueError('Indicá nombre o clave.')
            if 'nombre' in args and len(' '.join(args['nombre'].split())) < 2:
                raise ValueError('El nombre necesita al menos dos caracteres.')
            if 'nombre' in args:
                gestion.renombrar_inventario(inv['id'], args['nombre'], con=con)
            if 'clave' in args:
                gestion.fijar_clave(inv['id'], args['clave'], con=con)
            despues = dict(con.execute('SELECT * FROM inventarios WHERE id=?', (inv['id'],)).fetchone())
            mcp_registro.registrar(con.cursor(), nombre, dict(actual), despues, inv=despues,
                                   objeto=despues['nombre'], cambio_clave='clave' in args)
            return _administracion(despues)
    if nombre == 'consultar_bajas_recursos':
        with closing(gestion.conectar()) as con:
            return {'bajas': gestion.bajas_registro(con.cursor())}
    if nombre == 'consultar_accesos_inventario':
        return gestion._api_lista_accesos()
    if nombre in ('invitar_a_inventario', 'quitar_acceso_inventario', 'anular_invitacion_inventario'):
        return _cambiar_accesos(nombre, args, inv)
    raise ValueError('Operación no disponible.')


def _cambiar_accesos(nombre, args, inv):
    with closing(accesos.conectar()) as con, con:
        mcp_registro.adjuntar(con)
        con.execute('BEGIN IMMEDIATE')
        if nombre == 'invitar_a_inventario':
            validos = {c for c, _e, _v, _g in gestion._catalogo_inventario()}
            if not set(args['permisos']) <= validos:
                raise ValueError('Permisos ajenos al inventario.')
            token = accesos.crear_invitacion(args['etiqueta'].strip(), 'custom', args['permisos'],
                                             multiuso=args.get('multiuso', False), ambito=gestion.ambito(), con=con)
            fila = con.execute('SELECT * FROM invitaciones WHERE token=?', (token,)).fetchone()
            mcp_registro.registrar(con.cursor(), nombre, None, dict(fila), inv=inv,
                                   objeto=args['etiqueta'], adjunto=True)
            return {'link': url_for('acceso_canjear_ver', token=token, _external=True), 'multiuso': args.get('multiuso', False)}
        dispositivo = nombre == 'quitar_acceso_inventario'
        tabla, ident = ('dispositivos', args['dispositivo_id']) if dispositivo else ('invitaciones', args['invitacion_id'])
        fila = con.execute(f'SELECT * FROM {tabla} WHERE id=?', (ident,)).fetchone()
        cambiado = accesos.quitar_ambito(ident, gestion.ambito(), con=con) if dispositivo else accesos.borrar_invitacion(ident, gestion.ambito(), con=con)
        despues = con.execute(f'SELECT * FROM {tabla} WHERE id=?', (ident,)).fetchone()
        if cambiado and fila:
            # Sólo el ámbito afectado; no guardar permisos de otras áreas del dispositivo.
            def snapshot(f):
                if f is None:
                    return None
                return {'id': f['id'], 'nombre': f['nombre'] if dispositivo else f['etiqueta'],
                        'permisos': sorted(accesos._propios(json.loads(f['permisos']), gestion.ambito()))}
            mcp_registro.registrar(con.cursor(), nombre, snapshot(fila), snapshot(despues), inv=inv,
                                   objeto=(fila['nombre'] if dispositivo else fila['etiqueta']), adjunto=True)
        return {'quitado' if dispositivo else 'anulada': cambiado}


def llamar(nombre, args):
    if not es_admin():
        raise ValueError('Esta función requiere el token de administración.')
    if nombre not in POR_NOMBRE:
        raise ValueError('Herramienta no disponible.')
    _validar(args, POR_NOMBRE[nombre]['inputSchema'])
    if nombre == 'esquema_recursos':
        return {'crear': _campos(True), 'editar': _campos(False), 'motivos_baja': gestion.MOTIVOS_BAJA,
                'reglas': 'Las bajas conservan historial; cada recurso conserva al menos una unidad. '
                          'Las mutaciones de recursos requieren operación; las existentes además su revisión. '
                          'Los reintentos idénticos devuelven el resultado guardado, sin aplicar otra vez.'}
    if nombre == 'crear_inventario':
        inv = gestion.crear_inventario(args['nombre'], args['clave'], registrar_mcp=True)
        if inv is None:
            raise ValueError('El nombre necesita al menos dos caracteres.')
        return _administracion(inv)
    inv = gestion.inventario(args['inventario'])
    if inv is None:
        raise ValueError('Inventario inexistente.')
    # ContextVar: cada solicitud conserva su inventario incluso en servidores con threads.
    with gestion.usando(inv['slug']):
        if nombre in MUTACIONES_RECURSO:
            return _cambiar_recurso(nombre, args)
        return _administrar(nombre, args, inv)
