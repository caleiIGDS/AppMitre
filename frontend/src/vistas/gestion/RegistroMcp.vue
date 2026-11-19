<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { api } from '@/api'

const filas = ref([])
const inventarios = ref([])
const siguiente = ref(null)
const inventario = ref('')
const area = ref('')
const buscar = ref('')
const cargando = ref(false)
const error = ref('')
const denegado = ref(false)
let pedido = 0

async function cargar(mas = false) {
  const turno = ++pedido
  cargando.value = true
  error.value = ''
  denegado.value = false
  if (!mas) { filas.value = []; siguiente.value = null }
  const params = new URLSearchParams({ inventario: inventario.value, area: area.value, buscar: buscar.value })
  if (mas && siguiente.value) params.set('antes', siguiente.value)
  try {
    const datos = await api(`/gestion/registro-mcp?${params}`)
    if (turno !== pedido) return
    filas.value = mas ? [...filas.value, ...datos.filas] : datos.filas
    inventarios.value = datos.inventarios
    siguiente.value = datos.siguiente
  } catch (e) {
    if (turno !== pedido) return
    denegado.value = e.status === 401 || e.status === 403
    error.value = denegado.value ? 'Entrá como administración para ver este registro.' : 'No se pudo cargar el registro. Volvé a intentar.'
    if (denegado.value) filas.value = []
  } finally {
    if (turno === pedido) cargando.value = false
  }
}

const etiquetas = { nombre: 'Nombre', tipo: 'Tipo', descripcion: 'Descripción', estado: 'Estado',
  cantidad: 'Cantidad', valor: 'Valor', fecha_revision: 'Última revisión', alias: 'Alias',
  unidades: 'Unidades y ubicaciones', kit: 'Componentes del kit', fotos: 'Fotos (en orden)',
  bajas: 'Bajas', clave_cambiada: 'Cambio de clave', permisos: 'Permisos',
  campos_modificados: 'Campos modificados', etiqueta: 'Destinatario', multiuso: 'Link de varios usos',
  perfil: 'Perfil', expira: 'Vencimiento', creada: 'Creación', creado: 'Creación', slug: 'Inventario', id: 'Número' }
function mostrar(v, campo) {
  if (v === null || v === undefined || v === '') return '—'
  if (typeof v === 'boolean') return v ? 'Sí' : 'No'
  if (Array.isArray(v)) {
    if (!v.length) return 'Ninguno'
    if (campo === 'unidades') return v.map((u) => `Unidad #${u.numero}: ${u.ubicacion || 'Sin ubicar'}`).join('\n')
    if (campo === 'kit') return v.map((k) => `${k.titulo} · Cantidad: ${k.cantidad || '—'}${k.recurso_asignado ? ` · Asignado: ${k.recurso_asignado}` : ''}`).join('\n')
    if (campo === 'fotos') return v.map((f, i) => `${i + 1}. Foto ${f.id.slice(0, 8)}`).join('\n')
    if (campo === 'bajas') return v.map((b) => `${b.numero ? `Unidad #${b.numero}` : 'Recurso'} · ${b.motivo}${b.detalle ? ` · ${b.detalle}` : ''}${b.revertida ? ' (revertida)' : ''}`).join('\n')
    return v.map((x) => String(x).replace(/^comunes\./, '').replaceAll('_', ' ')).join('\n')
  }
  return String(v)
}
function cambios(f) {
  const antes = f.antes || {}, despues = f.despues || {}
  return [...new Set([...Object.keys(antes), ...Object.keys(despues)])]
    .filter((k) => JSON.stringify(antes[k]) !== JSON.stringify(despues[k]))
    .map((k) => ({ campo: etiquetas[k] || k, antes: mostrar(antes[k], k), despues: mostrar(despues[k], k) }))
}
const fecha = (v) => { const [dia, hora] = v.split('T'); return `${dia.split('-').reverse().join('/')} ${hora}` }
onMounted(() => cargar())
onBeforeUnmount(() => { pedido++ })
</script>

<template>
  <div class="g-toolbar">
    <h2>REGISTRO MCP</h2>
    <RouterLink class="g-btn-outline-dark" :to="{ name: 'inventarios' }">‹ INVENTARIOS</RouterLink>
  </div>
  <p class="g-help">Cambios hechos mediante el acceso MCP de administración. Las consultas, los reintentos ya aplicados y las acciones sin cambios no se registran. Las fechas usan la hora de la escuela.</p>
  <form class="mcp-filtros" @submit.prevent="cargar()">
    <label>ÁREA
      <select v-model="area"><option value="">Todas</option><option value="gestion">Gestión</option><option value="salidas">Salidas educativas</option></select>
    </label>
    <label>INVENTARIO
      <select v-model="inventario"><option value="">Todos</option><option v-for="i in inventarios" :key="i.slug" :value="i.slug">{{ i.nombre }}</option></select>
    </label>
    <label>BUSCAR
      <input v-model="buscar" type="search" placeholder="Recurso, proyecto o inventario" maxlength="200">
    </label>
    <button class="g-btn" type="submit" :disabled="cargando">{{ cargando ? 'CARGANDO…' : 'ACTUALIZAR' }}</button>
  </form>
  <div v-if="error" class="g-empty" role="alert">
    <p>{{ error }}</p>
    <RouterLink v-if="denegado" class="g-btn" :to="{ name: 'entrar', query: { volver: '/registro-mcp' } }">ENTRAR COMO ADMINISTRACIÓN</RouterLink>
  </div>
  <p v-else-if="!cargando && !filas.length" class="g-empty">Todavía no hay cambios registrados con estos filtros. El historial comienza al instalar esta versión.</p>
  <div v-if="filas.length" class="g-table-wrap">
    <table class="g-table">
      <thead><tr><th>FECHA</th><th>ACCIÓN</th><th>INVENTARIO / ÁREA</th><th>OBJETO</th><th>CAMBIOS</th></tr></thead>
      <tbody>
        <tr v-for="f in filas" :key="f.id">
          <td data-label="FECHA">{{ fecha(f.fecha) }}</td>
          <td data-label="ACCIÓN">{{ f.accion }}</td>
          <td data-label="INVENTARIO / ÁREA">{{ f.inventario_nombre || (f.area === 'salidas' ? 'Salidas educativas' : 'Gestión') }}</td>
          <td data-label="OBJETO">{{ f.objeto }}</td>
          <td data-label="CAMBIOS">
            <details>
              <summary>Ver cambios</summary>
              <div class="mcp-detalle">
                <div v-for="c in cambios(f)" :key="c.campo">
                  <strong>{{ c.campo }}</strong>
                  <p><span>Antes:</span> {{ c.antes }}</p>
                  <p><span>Después:</span> {{ c.despues }}</p>
                </div>
              </div>
            </details>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
  <button v-if="siguiente" class="g-btn-outline-dark" type="button" :disabled="cargando" @click="cargar(true)">CARGAR MÁS</button>
</template>

<style scoped>
.mcp-filtros { display: flex; flex-wrap: wrap; gap: 12px; align-items: end; margin: 20px 0; }
.mcp-filtros label { display: grid; gap: 6px; font-size: .75rem; flex: 1 1 180px; }
.mcp-filtros input, .mcp-filtros select { width: 100%; min-width: 0; padding: 10px; font: inherit; border: 1px solid var(--primary); background: white; color: var(--primary); }
.mcp-detalle { display: grid; gap: 12px; margin-top: 12px; min-width: 220px; }
.mcp-detalle p { max-height: 240px; max-width: 480px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font-size: .75rem; text-align: left; background: #f1f5f9; padding: 10px; margin: 5px 0; }
.mcp-detalle span { font-weight: bold; }
summary { cursor: pointer; }
@media (max-width: 600px) { .mcp-detalle p { max-width: 100%; } }
</style>
