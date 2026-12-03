# Pipeline de Datos — AppMitre

> Complementa `CLAUDE.md`. Leer ese primero para contexto general.
> El formato que debe respetar el Google Sheet (contrato para otras escuelas) está en `PLANTILLA_SHEET.md`.

---

## Flujo completo: Sheets → SQLite

```
Google Sheets (privado) → Web App de Apps Script (proxy firmado con HMAC)
  → descargar_sheet()        # urllib + firma HMAC, reintentos, normaliza headers
  → cargar_desde_sheets()    # una hoja por año (1ro–7mo)
  → cargar_horarios_preceptores()
  → cargar_personal_no_docente()
  → escuela.db (SQLite)
```

Todo el pipeline vive en `horarios/datos.py` (ex-`database.py`). Se dispara en dos situaciones:
1. **Arranque directo** (`python app.py`): el bloque `__main__` llama `horarios.cargar_inicial()` — `init_tablas()` + `tiene_datos()` + carga atómica si está vacío.
2. **Petición manual**: `POST /app-horarios/api/actualizar` (detrás del login de horarios, sin permiso extra) llama `actualizar_desde_sheets()`: carga y valida las tres tablas en memoria y las publica juntas en una transacción; si falla, conserva el último horario completo.

**Importante — producción (PythonAnywhere/WSGI):** el bloque `__main__` no se ejecuta cuando el servidor WSGI importa el módulo. En PythonAnywhere el `escuela.db` persiste entre reinicios, pero en un deploy nuevo la DB está vacía y todas las rutas fallan. En ese caso hay que disparar `/app-horarios/api/actualizar` desde el botón. Solución estructural pendiente: ver `dev-log/tasks/TODO.md` #1.

---

## `descargar_sheet(sheet_id, gid, skip_rows, intentos, demora)`

- **URL construida**: pega al Web App de Apps Script (`SHEETS_PROXY_URL`) con la petición firmada — `?gid={gid}&t={ms}&sig={hex}`, donde `sig = HMAC_SHA256(SHEETS_PROXY_SECRET, ms)`. El proxy corre como el dueño y devuelve el mismo CSV que el viejo `/export`. El `sheet_id` que recibe la función se ignora (lo resuelve el proxy). Sin `SHEETS_PROXY_URL`/`SHEETS_PROXY_SECRET` lanza `RuntimeError`. Setup del proxy: `apps_script/README.md`.
- La planilla de Google Sheets ya **no** necesita ser pública; el Drive está en privado y el proxy es el único que la lee.
- **Apps Script responde todo con HTTP 200**, incluso cuando falla: el error viene en el cuerpo, como `MITRE_PROXY_ERROR: ...` (nuestro: firma/timestamp inválidos) o como una página HTML de Google con la excepción del script adentro (sin permisos, Sheet inaccesible, deploy viejo, gid inexistente). `_verificar_csv()` corta ambos casos con `ProxyError` (subclase de `RuntimeError`), extrayendo el texto `Exception: ...` de Google. Un `ProxyError` **no se reintenta** (no es transitorio). Sin esto, ese HTML se le pasaría a `csv.DictReader` y la carga metería basura sin avisar.
- Los tres loaders (`cargar_desde_sheets`, `cargar_horarios_preceptores`, `cargar_personal_no_docente`) **propagan** el fallo nombrando la hoja; ya no lo tragan con un `print`. `/app-horarios/api/actualizar` lo devuelve como `{"status":"error","message": <motivo>}` HTTP 500.
- `skip_rows`: salta N filas antes de procesar. Actualmente se llama con `skip_rows=0` en todos los casos. En `cargar_horarios_preceptores` la fila de labels ("MAÑANA/TARDE/VESPERTINO") se descarta con `next(reader, None)`, y la fila de cabecera real (Preceptor|Curso|...) se filtra con el guard `preceptor.upper() != "PRECEPTOR"`.
- **Reintentos**: 3 intentos con `time.sleep(2)` entre fallidos (0.5s antes del primer intento). Si el tercer intento falla, propaga la excepción.
- **Normalización de headers**: la primera línea se convierte a minúsculas, sin acentos, con espacios → `_`. Esto permite que `csv.DictReader` use claves predecibles independientemente de mayúsculas en la planilla.

---

## `cargar_desde_sheets(sheet_id, gids)`

Itera sobre `GIDS_CURSOS` (las hojas de 1ro a 7mo) y por cada hoja:
1. Descarga el CSV.
2. Lee con `csv.DictReader` (acceso por nombre de columna, no por índice).
3. Verifica encabezados, omite las filas sin datos de clase (curso, división, materia, profesor, aula, día e inicio/fin; los checkboxes y columnas extra no cuentan), aplica la normalización existente y hace `INSERT INTO clases` en la copia privada, sin exigir campos completos ni validar días u horas de las clases. Los loaders aceptan una conexión opcional; quien la proporciona controla commit y cierre.

### Columnas esperadas en el CSV de clases

| Columna en sheet | Columna en DB | Procesamiento |
|---|---|---|
| `curso` | `curso` | directo |
| `division` | `division` | directo |
| `especialidad` | `especialidad` | directo |
| `materia` | `materia` | `eliminar_acentos().upper().strip()` |
| `tipo_materia` | `tipo_materia` | directo |
| `profesor` | `profesor` | `limpiar_profesor()` |
| `dni`, `telefono`, `email` | ídem | directos |
| `aula` | `aula` | `limpiar_aula()` |
| `tipo_aula` | `tipo_aula` | directo |
| `dia` | `dia` | directo (ej: "Lunes") |
| `hora_inicio`, `hora_fin` | ídem | directos (formato "HH:MM") |
| `grupo` | `grupo` | directo ("A", "B", o vacío) |
| `superposicion` | `superposicion` INTEGER | ver abajo |
| `suplente_activo` | `suplente_activo` INTEGER | ver abajo |
| `prof_suplente` | `prof_suplente` | `limpiar_profesor()` |
| `sup_ini`, `sup_fin` | ídem | directos |

---

## Normalización de datos

### `limpiar_profesor(nombre)`

Pasos en orden:
1. `unicodedata.normalize('NFD', nombre)` → descompone caracteres acentuados
2. Filtra caracteres de categoría `Mn` (marcas diacríticas) → elimina tildes
3. `.upper()` → todo mayúsculas
4. `.replace(',', ' ')` → quita comas (formato "Apellido, Nombre" → "Apellido  Nombre")
5. `.replace('.', ' ')` → quita puntos (iniciales "J.PABLO" → "J PABLO")
6. `re.sub(r'\s+', ' ', n).strip()` → colapsa espacios múltiples
7. Lookup en `_NOMBRE_MAPEOS` (cargado desde `nombre_mapeos.json` al importar el módulo)

**Resultado**: nombre canónico en mayúsculas sin acentos, usado como clave de búsqueda en DB y como display en el frontend.

### `nombre_mapeos.json`

Archivo JSON `{nombre_sucio: nombre_canónico}`. Ambas claves ya deben estar en el formato post-normalización de los pasos 1–6 (sin acentos, mayúsculas, sin comas/puntos, espacios simples).

```json
{
    "CASALE SERVIN BETTINA": "CASALE SERVINI BETTINA",
    "ALONSO EVELYN": "ALONSO EVELIN"
}
```

**Para agregar un nuevo mapeo:**
1. Determinar cómo llega el nombre desde Sheets (aplicar los pasos 1–6 mentalmente).
2. Agregar la entrada en `nombre_mapeos.json`.
3. Hacer `POST /app-horarios/api/actualizar` (o reiniciar) — el archivo se recarga al importar el módulo, por lo que requiere restart o recarga de la DB.

**Limitación**: `_NOMBRE_MAPEOS` se carga una vez al iniciar. Editar el JSON sin reiniciar o sin disparar `/app-horarios/api/actualizar` no tiene efecto.

### `limpiar_aula(aula)`

1. `eliminar_acentos(aula).upper().strip()`
2. Si el resultado es `'P'` → devuelve `'PATIO'`
3. Detecta si es taller: `re.search(r'\b(TALLER|T)\s*\d+', aula_limpia)` → True para "T1", "T 1", "Taller 1"
4. Extrae todos los dígitos con `re.findall(r'\d+', aula_limpia)` → los une en string
5. Si es taller → devuelve `"T{numero}"` (ej: "T12")
6. Si tiene números pero no es taller → devuelve solo el número (ej: "Aula 101" → "101", "B 12" → "12")
7. Sin números → devuelve el nombre limpio en mayúsculas (ej: "GYM", "PATIO")

**Casos edge conocidos:**
- `"P"` → `"PATIO"` (único mapeo hardcodeado por nombre)
- El regex `\b(TALLER|T)\s*\d+` puede matchear "T" solo si va seguido de espacios+dígito. "T12" matchea. "T sin número" no matchea y el aula se devuelve sin cambios.

---

## Detección de `superposicion` y `suplente_activo`

Ambos campos llegan del CSV como strings y pueden tener valores tipo checkbox de Google Sheets:
- Verdadero: `"TRUE"`, `"1"`, `"VERDADERO"` (case-insensitive)
- Falso: cualquier otra cosa → `0`

**`superposicion`**:
- `0` = conflicto real: dos clases en el mismo aula/horario que no deberían estar juntas → bloque rojo de advertencia en el calendario.
- `1` = solapamiento permitido: mismo espacio, grupos A/B distintos → se renderizan lado a lado.

**`suplente_activo`**:
- `0` = el profesor titular está activo.
- `1` = el titular está en licencia; usar `prof_suplente` como nombre del docente. El bloque se renderiza con estilo "LICENCIADA" (texto rojo) en la vista del profesor titular, y muestra al suplente en las demás vistas.

---

## `cargar_horarios_preceptores(sheet_id, gid)`

La hoja tiene un layout en 3 bloques horizontales yuxtapuestos (no una tabla estándar):

```
[fila ignorada: "MAÑANA,,,,,,,,,TARDE,,,,,,,,,VESPERTINO..."]
[headers: Preceptor|Curso|Div|Lun|Mar|Mie|Jue|Vie | <sep> | Preceptor|Curso|Div|Lun|Mar|Mie|Jue|Vie | ...]
[datos fila 1 ...]
```

- `skip_rows=0` (default). `next(reader, None)` descarta la fila de labels ("MAÑANA/TARDE/VESPERTINO").
- La fila de cabecera (Preceptor|Curso|...) se filtra con el guard `preceptor.upper() != "PRECEPTOR"`.
- Bloques: `MAÑANA` en offset 0, `TARDE` en offset 9, `VESPERTINO` en offset 18 (8 cols de datos + 1 col separadora vacía = paso 9).
- Celda de día: **cualquier valor no vacío distinto de `"FALSO"`** (case-insensitive) marca presencia — sirven los checkboxes de Google Sheets (`VERDADERO`/`FALSO`).

**Fragilidad (riesgo aceptado)**: si el sheet de preceptores agrega o mueve columnas, los offsets 0/9/18 quedan mal y los datos se corrompen silenciosamente. Por decisión 2026-07-13 el layout es fijo por contrato (E4 descartado) — el formato exacto está en `PLANTILLA_SHEET.md`.

---

## `cargar_personal_no_docente(sheet_id, gid)`

Hoja tabular estándar. Columnas esperadas:
- `nombre` → `limpiar_profesor()`
- `rol` → `eliminar_acentos().upper().strip()`
- `lunes_inicio`, `lunes_fin`, `martes_inicio`, `martes_fin`, ... (una par por día)

Solo se inserta una fila en DB por cada día donde `inicio` y `fin` estén presentes y no vacíos.

---

## Agregar un año nuevo o hoja nueva

1. Crear la hoja en el Google Sheet con el mismo formato de columnas que las demás.
2. Obtener el GID de la nueva hoja (visible en la URL de Google Sheets: `?gid=XXXXXXXXX`).
3. En `horarios/config.py`, agregar la entrada en `GIDS`:
   ```python
   GIDS = {
       ...
       "8vo": "NUEVO_GID_AQUI",
   }
   ```
4. `GIDS_CURSOS` se genera automáticamente excluyendo `horarios_preceptores` y `personal_no_docente`, así que el nuevo año se incluirá en la próxima carga.
5. Disparar `POST /app-horarios/api/actualizar` (botón ACTUALIZAR HORARIOS, visible para cualquiera con la sesión de horarios).

No hay nada más que cambiar en el código para un año adicional.

---

## Comportamiento ante errores

- **Sheets caído / proxy sin permisos / firma inválida**: `descargar_sheet()` lanza (`ProxyError` es inmediato; un fallo de red reintenta 3 veces). Los tres loaders envuelven el error nombrando la hoja y lo propagan → `/app-horarios/api/actualizar` devuelve HTTP 500 con el motivo concreto en `message`. La carga temporal se descarta y las tres tablas del servidor conservan el snapshot anterior. La publicación usa una sola transacción, y `/datos` lee todas las tablas en una sola transacción para no mezclar versiones.
- **CSV malformado**: se rechazan encabezados requeridos faltantes/repetidos, layout de preceptores incorrecto e intervalos no interpretables o no crecientes del personal no docente. Las clases se cargan sin validar sus campos; las filas de separación se ignoran aunque contengan checkboxes.
- **Campos `hora_inicio`/`hora_fin` vacíos en clases**: se conservan vacíos, sin inferir horas de fin. Una carga sin ninguna clase se rechaza para conservar el último horario.
- **Producción (PythonAnywhere/WSGI)**: el bloque `__main__` no corre al importar el módulo. En un deploy nuevo la DB está vacía → primera petición falla. Disparar `/app-horarios/api/actualizar` para inicializar. Solución estructural pendiente: ver `dev-log/tasks/TODO.md` #1.
