<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { useGuardarPdf, useEliminarPdf } from '@/gestion/datos'
import { avisar, avisarError } from '@/avisos'

const props = defineProps({
  inv: { type: String, required: true },
  recurso: { type: Object, required: true },
})
const guardar = useGuardarPdf(() => props.inv)
const eliminar = useEliminarPdf(() => props.inv)
const ocupado = computed(() => guardar.isPending.value || eliminar.isPending.value)
const borradores = reactive({})
const nuevo = ref({ nombre: '', url: '' })

watch(() => props.recurso.pdfs, (pdfs) => {
  for (const pdf of pdfs || []) {
    if (!borradores[pdf.id]?.tocado) borradores[pdf.id] = { ...pdf, tocado: false }
  }
}, { immediate: true, deep: true })

async function guardarPdf(pdf, existente = false) {
  try {
    await guardar.mutateAsync({ id: props.recurso.id, pdf: { ...pdf } })
    if (existente) borradores[pdf.id].tocado = false
    else nuevo.value = { nombre: '', url: '' }
    avisar(existente ? 'PDF actualizado.' : 'PDF agregado.')
  } catch (e) {
    avisarError(e, 'No se guardó el PDF')
  }
}

function quitar(pdf) {
  eliminar.mutate({ id: props.recurso.id, pdfId: pdf.id }, {
    onSuccess: () => avisar('Enlace al PDF quitado.'),
    onError: (e) => avisarError(e, 'No se quitó el PDF'),
  })
}
</script>

<template>
  <section class="g-form-kit">
    <h3>MANUALES PDF</h3>
    <p class="g-help">
      Agregá un nombre y el enlace de Google Drive para cada PDF. Compartí el archivo como
      “Cualquier persona con el enlace”. Cada cambio se guarda por separado del formulario de arriba.
    </p>

    <div v-for="pdf in recurso.pdfs || []" :key="pdf.id" class="pdf-fila">
      <form v-if="borradores[pdf.id]" class="pdf-form" @submit.prevent="guardarPdf(borradores[pdf.id], true)">
        <label>
          Nombre
          <input v-model="borradores[pdf.id].nombre" type="text" required :disabled="ocupado"
            @input="borradores[pdf.id].tocado = true">
        </label>
        <label class="pdf-enlace">
          Enlace de Drive
          <input v-model="borradores[pdf.id].url" type="url" required :disabled="ocupado"
            @input="borradores[pdf.id].tocado = true">
        </label>
        <button type="submit" class="g-btn g-btn-mini" :disabled="ocupado || !borradores[pdf.id].tocado">Guardar PDF</button>
        <button type="button" class="g-btn-mini g-btn-danger" :disabled="ocupado"
          :aria-label="`Quitar PDF ${pdf.nombre}`" @click="quitar(pdf)">Quitar</button>
      </form>
    </div>

    <form class="pdf-form" @submit.prevent="guardarPdf(nuevo)">
      <label>
        Nombre del PDF nuevo
        <input v-model="nuevo.nombre" type="text" placeholder="Ej: Manual del multímetro" required :disabled="ocupado">
      </label>
      <label class="pdf-enlace">
        Enlace de Drive del PDF nuevo
        <input v-model="nuevo.url" type="url" placeholder="https://drive.google.com/file/d/…/view" required :disabled="ocupado">
      </label>
      <button type="submit" class="g-btn g-btn-mini" :disabled="ocupado">Agregar PDF</button>
    </form>
  </section>
</template>

<style scoped>
.pdf-form { display: flex; align-items: end; flex-wrap: wrap; gap: 10px; }
.pdf-form label { display: flex; flex-direction: column; gap: 4px; flex: 1 1 180px; min-width: 0; }
.pdf-form input { width: 100%; box-sizing: border-box; }
.pdf-form .pdf-enlace { flex-grow: 2; }
.pdf-fila { margin-bottom: 16px; padding-bottom: 16px; border-bottom: 1px solid var(--border); }
</style>
