"""Historial de cambios MCP en gestion.db; sin consultas ni credenciales."""
import json

from config import ahora


SCHEMA = """
CREATE TABLE IF NOT EXISTS mcp_historial (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha TEXT NOT NULL,
    herramienta TEXT NOT NULL,
    area TEXT NOT NULL,
    inventario TEXT NOT NULL DEFAULT '',
    inventario_nombre TEXT NOT NULL DEFAULT '',
    objeto TEXT NOT NULL DEFAULT '',
    operacion TEXT NOT NULL DEFAULT '',
    antes TEXT NOT NULL,
    despues TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS mcp_historial_inventario ON mcp_historial(inventario, id);
"""
OCULTOS = {'clave', 'clave_hash', 'clave_ver', 'token', 'base64', 'revision', 'version'}
ETIQUETAS = {
    'crear_recurso': 'Crear recurso', 'editar_recurso': 'Editar recurso',
    'eliminar_recurso': 'Dar de baja recurso', 'revertir_baja_recurso': 'Revertir baja de recurso',
    'agregar_unidades_recurso': 'Agregar unidades', 'eliminar_unidades_recurso': 'Dar de baja unidades',
    'mover_unidades_recurso': 'Mover unidades', 'quitar_ubicacion_recurso': 'Quitar ubicación',
    'revertir_baja_unidad': 'Revertir baja de unidad', 'agregar_item_kit': 'Agregar componente',
    'editar_item_kit': 'Editar componente', 'eliminar_item_kit': 'Eliminar componente',
    'subir_foto_recurso': 'Agregar foto', 'eliminar_foto_recurso': 'Eliminar foto',
    'rotar_foto_recurso': 'Girar foto', 'ordenar_fotos_recurso': 'Ordenar fotos',
    'crear_inventario': 'Crear inventario', 'editar_inventario': 'Editar inventario',
    'eliminar_inventario': 'Eliminar inventario', 'invitar_a_inventario': 'Crear invitación',
    'quitar_acceso_inventario': 'Quitar acceso', 'anular_invitacion_inventario': 'Anular invitación',
    'crear_salida': 'Crear salida educativa', 'editar_salida': 'Editar salida educativa',
}


def limpiar(valor):
    if isinstance(valor, dict):
        return {k: limpiar(v) for k, v in valor.items() if k not in OCULTOS}
    if isinstance(valor, list):
        return [limpiar(v) for v in valor]
    return valor


def adjuntar(con):
    """El cambio y su historial se confirman en la misma transacción SQLite."""
    import gestion
    con.execute('ATTACH DATABASE ? AS registro_mcp', (gestion.DB_PATH,))


def registrar(cur, herramienta, antes, despues, *, inv=None, objeto='', operacion='', adjunto=False, cambio_clave=False):
    if herramienta not in ETIQUETAS:
        raise ValueError('Solo se registran herramientas de escritura.')
    antes, despues = limpiar(antes), limpiar(despues)
    if antes == despues and not cambio_clave:
        return False
    if cambio_clave:
        # Se registra el hecho de la rotación, nunca la clave ni su hash.
        despues = {**(despues or {}), 'clave_cambiada': True}
    if isinstance(antes, dict) and isinstance(despues, dict):
        campos = {k for k in antes.keys() | despues.keys()
                  if k not in antes or k not in despues or antes[k] != despues[k]}
        antes = {k: v for k, v in antes.items() if k in campos}
        despues = {k: v for k, v in despues.items() if k in campos}
    tabla = 'registro_mcp.mcp_historial' if adjunto else 'mcp_historial'
    inv = inv or {}
    cur.execute(f'INSERT INTO {tabla} (fecha,herramienta,area,inventario,inventario_nombre,objeto,operacion,antes,despues) '
                'VALUES (?,?,?,?,?,?,?,?,?)',
                (ahora().isoformat(timespec='seconds'), herramienta, 'salidas' if herramienta.endswith('_salida') else 'gestion',
                 inv.get('slug', ''), inv.get('nombre', ''), objeto, operacion,
                 json.dumps(antes, ensure_ascii=False), json.dumps(despues, ensure_ascii=False)))
    return True


def recurso(cur, rid):
    from gestion_mcp import detalle_admin
    datos = detalle_admin(cur, rid)
    datos['bajas'] = [dict(f) for f in cur.execute('SELECT * FROM recurso_bajas WHERE recurso_id=? ORDER BY id', (rid,))]
    return datos


def listar(con, antes=None, inventario='', area='', buscar=''):
    condiciones, valores = [], []
    if antes:
        condiciones.append('id < ?')
        valores.append(antes)
    for campo, valor in (('inventario', inventario), ('area', area)):
        if valor:
            condiciones.append(f'{campo} = ?')
            valores.append(valor)
    if buscar:
        condiciones.append('(objeto LIKE ? OR herramienta LIKE ? OR inventario_nombre LIKE ?)')
        valores.extend(['%' + buscar + '%'] * 3)
    where = ' WHERE ' + ' AND '.join(condiciones) if condiciones else ''
    filas = con.execute('SELECT * FROM mcp_historial' + where + ' ORDER BY id DESC LIMIT 51', valores).fetchall()
    siguiente = filas[49]['id'] if len(filas) > 50 else None
    salida = []
    for f in filas[:50]:
        d = dict(f)
        d['accion'] = ETIQUETAS.get(d['herramienta'], d['herramienta'])
        d['antes'], d['despues'] = json.loads(d['antes']), json.loads(d['despues'])
        salida.append(d)
    inventarios = [dict(f) for f in con.execute(
        "SELECT inventario AS slug, MAX(inventario_nombre) AS nombre FROM mcp_historial WHERE inventario<>'' GROUP BY inventario ORDER BY nombre")]
    return {'filas': salida, 'siguiente': siguiente, 'inventarios': inventarios}
