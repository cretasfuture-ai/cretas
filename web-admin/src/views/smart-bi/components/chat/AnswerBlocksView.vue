<script setup lang="ts">
import { computed, ref } from 'vue';
import { effectiveLocale } from '@/i18n/preferences';
import { cellDisplay, columnHeading, copyAnswerTable, emphasisParts, localizeNumberDisplay, type AnswerBlocks, type AnswerTable, type FollowUp } from './answerBlocks';

const props = defineProps<{ blocks: AnswerBlocks; chartBlocks?: readonly boolean[]; busy: boolean }>();
const emit = defineEmits<{
  view: [index: number, chart: boolean];
  export: [table: AnswerTable, notice: string, sheet: string];
  followUp: [item: FollowUp];
}>();

const labels = {
  'zh-CN': {
    chart: '图', table: '表', switchView: '结果视图', copy: '复制', export: '导出 Excel', copied: '已复制',
    copyFailed: '复制失败，请重试', show: (n: number) => `看全部 ${n} 行`, collapse: '收起',
    fields: '字段', filter: '筛选', formula: '公式', scope: '计算范围', dates: '日期范围',
    truncated: '只含前 500 行', sheet: '问答数据',
  },
  'en-US': {
    chart: 'Chart', table: 'Table', switchView: 'Result view', copy: 'Copy', export: 'Export Excel', copied: 'Copied',
    copyFailed: 'Copy failed. Try again.', show: (n: number) => `Show all ${n} rows`, collapse: 'Show fewer',
    fields: 'Fields', filter: 'Filter', formula: 'Formula', scope: 'Calculation scope', dates: 'Date range',
    truncated: 'Includes only the first 500 rows', sheet: 'Answer data',
  },
  'it-IT': {
    chart: 'Grafico', table: 'Tabella', switchView: 'Vista dei risultati', copy: 'Copia', export: 'Esporta Excel', copied: 'Copiato',
    copyFailed: 'Copia non riuscita. Riprova.', show: (n: number) => `Mostra tutte le ${n} righe`, collapse: 'Mostra meno',
    fields: 'Campi', filter: 'Filtro', formula: 'Formula', scope: 'Ambito del calcolo', dates: 'Intervallo di date',
    truncated: 'Include solo le prime 500 righe', sheet: 'Dati della risposta',
  },
};
const words = computed(() => labels[effectiveLocale.value as keyof typeof labels] ?? labels['en-US']);
const views = ref(new Map<number, 'table' | 'chart'>());
const expanded = ref(new Set<AnswerTable>());
const copyStatus = ref('');
const copying = ref(false);
const conclusion = computed(() => emphasisParts(props.blocks.conclusion));

function showChart(index: number, block: AnswerTable): boolean {
  return Boolean(props.chartBlocks?.[index] && (views.value.get(index) ?? block.initialView) === 'chart');
}

function selectView(index: number, block: AnswerTable, next: 'table' | 'chart') {
  if (props.busy || next === (showChart(index, block) ? 'chart' : 'table')) return;
  views.value.set(index, next);
  emit('view', index, next === 'chart');
}

function toggleRows(table: AnswerTable) {
  if (expanded.value.has(table)) expanded.value.delete(table);
  else expanded.value.add(table);
}

function visibleRows(table: AnswerTable) {
  return expanded.value.has(table) ? table.rows : table.rows.slice(0, table.previewRows);
}

async function copy(table: AnswerTable) {
  if (props.busy || copying.value) return;
  copying.value = true;
  copyStatus.value = '';
  try {
    await copyAnswerTable(table, words.value.truncated, effectiveLocale.value);
    copyStatus.value = words.value.copied;
  } catch {
    copyStatus.value = words.value.copyFailed;
  } finally {
    copying.value = false;
  }
}
</script>

<template>
  <section class="answer-blocks" data-testid="ai-answer-blocks">
    <p class="conclusion">
      <template v-for="(part, index) in conclusion" :key="index">
        <strong v-if="part.strong">{{ part.text }}</strong><template v-else>{{ part.text }}</template>
      </template>
    </p>

    <template v-for="(block, index) in blocks.items" :key="index">
      <dl v-if="block.type === 'metrics'" class="metrics" data-testid="answer-metrics">
        <div v-for="(metric, metricIndex) in block.items" :key="metricIndex" class="metric">
          <dt>{{ metric.label }}</dt><dd class="metric-value">{{ localizeNumberDisplay(metric.display, effectiveLocale) }}</dd>
          <dd v-if="metric.context" class="subtle">{{ metric.context }}</dd>
        </div>
      </dl>
      <div v-else-if="block.type === 'table'" class="table-block" data-testid="answer-table-block">
        <div class="table-actions">
          <div v-if="chartBlocks?.[index]" class="view-switch" role="group" :aria-label="words.switchView">
            <UButton :variant="showChart(index, block) ? 'soft' : 'ghost'" :aria-pressed="showChart(index, block)" :disabled="busy" @click="selectView(index, block, 'chart')">{{ words.chart }}</UButton>
            <UButton :variant="showChart(index, block) ? 'ghost' : 'soft'" :aria-pressed="!showChart(index, block)" :disabled="busy" @click="selectView(index, block, 'table')">{{ words.table }}</UButton>
          </div>
          <div class="data-actions">
            <UButton variant="ghost" color="neutral" :disabled="busy || copying" @click="copy(block)">{{ words.copy }}</UButton>
            <UButton variant="ghost" color="neutral" :disabled="busy" @click="emit('export', block, words.truncated, words.sheet)">{{ words.export }}</UButton>
          </div>
        </div>
        <p v-if="copyStatus" class="subtle" role="status">{{ copyStatus }}</p>
        <p v-if="block.truncated" class="subtle">{{ words.truncated }}</p>
        <slot v-if="showChart(index, block)" name="chart" :index="index" />
        <template v-else>
          <div class="responsive-results" :class="{ 'wide-mobile': block.columns.length > 4, 'wide-desktop': block.columns.length > 8 }">
            <table class="result-table">
              <thead>
                <tr>
                  <th v-for="(column, i) in block.columns" :key="i" scope="col" :class="{ numeric: column.kind !== 'text' }">{{ columnHeading(column) }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(row, r) in visibleRows(block)" :key="r">
                  <td v-for="(column, c) in block.columns" :key="c" :class="{ numeric: column.kind !== 'text' }">
                    {{ cellDisplay(row[c] ?? null, column, effectiveLocale) }}
                    <span v-if="column.kind === 'percent' && typeof row[c] === 'object' && row[c] !== null"
                      class="share-track" aria-hidden="true">
                      <span :style="{ width: `${Math.max(0, Math.min(100, Number(row[c]?.value)))}%` }"></span>
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
            <div class="record-list">
              <dl v-for="(row, r) in visibleRows(block)" :key="r" class="record">
                <div v-for="(column, c) in block.columns" :key="c">
                  <dt>{{ columnHeading(column) }}</dt>
                  <dd :class="{ numeric: column.kind !== 'text' }">{{ cellDisplay(row[c] ?? null, column, effectiveLocale) }}</dd>
                </div>
              </dl>
            </div>
          </div>
          <UButton v-if="block.rows.length > block.previewRows" variant="ghost" color="neutral" :aria-expanded="expanded.has(block)"
            @click="toggleRows(block)">{{ expanded.has(block) ? words.collapse : words.show(block.rows.length) }}</UButton>
        </template>
      </div>
      <p v-else-if="block.type === 'note'" class="subtle">{{ block.text }}</p>
      <div v-else-if="block.kind === 'fields'" class="fields">
        <p v-if="block.fields.length">{{ block.title }} · {{ block.fields.join(' · ') }}</p>
        <div v-if="block.followUps?.length" class="follow-ups">
          <UButton v-for="(item, i) in block.followUps" :key="i" variant="outline" color="neutral" :disabled="busy"
            @click="emit('followUp', item)">{{ item.label }}</UButton>
        </div>
      </div>
      <details v-else class="answer-details" :data-kind="block.kind">
        <summary>{{ block.title }}</summary>
        <dl v-if="block.kind === 'calculation'">
          <div><dt>{{ words.fields }}</dt><dd>{{ block.fields.join(' · ') }}</dd></div>
          <div><dt>{{ words.filter }}</dt><dd>{{ block.filter }}</dd></div>
          <div><dt>{{ words.formula }}</dt><dd>{{ block.formula }}</dd></div>
          <div><dt>{{ words.scope }}</dt><dd>{{ block.scope }}</dd></div>
          <div v-if="block.dateRange"><dt>{{ words.dates }}</dt><dd>{{ block.dateRange.join(' – ') }}</dd></div>
        </dl>
        <dl v-else>
          <div v-for="(group, i) in block.items" :key="i"><dt>{{ group.label }}</dt><dd>{{ group.values.join(' · ') }}</dd></div>
        </dl>
      </details>
    </template>
  </section>
</template>

<style scoped>
.answer-blocks { display: grid; gap: 12px; min-width: 0; container-type: inline-size; font-size: 16px; line-height: 1.5; overflow-wrap: anywhere; }
.answer-blocks p, .answer-blocks dl, .answer-blocks dd { margin: 0; }
.conclusion strong, .metric-value { white-space: nowrap; font-variant-numeric: tabular-nums; }
.metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(180px, 100%), 1fr)); gap: 8px; }
.metric, .record { padding: 10px 12px; border: 1px solid var(--ui-border); border-radius: 8px; }
.metric dt, .subtle, .answer-details { color: var(--ui-text-muted); font-size: 13px; }
.metric-value { font-size: 20px; font-weight: 650; }
.table-block { min-width: 0; display: grid; justify-items: start; gap: 8px; }
.table-actions, .view-switch, .data-actions, .follow-ups { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
.table-actions { width: 100%; justify-content: flex-end; gap: 8px; }
.view-switch { margin-inline-end: auto; }
.table-actions :deep(button), .table-block > :deep(button), .follow-ups :deep(button) { min-height: 32px; font-size: 13px; }
.follow-ups { margin-top: 8px; gap: 8px; }
.follow-ups :deep(button) { max-width: 220px; white-space: normal; font-size: 16px; }
.responsive-results, .table-block :deep(.message-chart) { width: 100%; min-width: 0; }
.result-table { width: 100%; table-layout: fixed; border-collapse: collapse; font-size: 13px; text-align: start; }
.result-table th, .result-table td { padding: 7px 8px; text-align: start; border-bottom: 1px solid var(--ui-border); }
.result-table th { background: var(--ui-bg-muted); }
.result-table .numeric, .record .numeric { text-align: end; font-variant-numeric: tabular-nums; }
.share-track { display: block; margin: 3px 0 0 auto; max-width: 100px; height: 4px; background: var(--ui-bg-muted); }
.share-track span { display: block; height: 100%; background: var(--ui-primary); border-radius: inherit; }
.record-list, .wide-desktop .result-table { display: none; }
.wide-desktop .record-list { display: grid; gap: 8px; }
.record > div { display: flex; justify-content: space-between; gap: 8px; font-size: 13px; }
.answer-details summary { width: fit-content; min-height: 32px; padding-block: 5px; cursor: pointer; }
.answer-details dl { display: grid; gap: 6px; }
.answer-details dt { font-weight: 650; }
@container (max-width: 420px) {
  .metrics { grid-template-columns: 1fr; }
  .share-track, .wide-mobile .result-table { display: none; }
  .wide-mobile .record-list { display: grid; gap: 8px; }
  .result-table th, .result-table td { padding-inline: 4px; }
}
</style>
