<script setup lang="ts">
import { computed, defineAsyncComponent, ref, shallowRef, watch } from 'vue';
import { getExternalCost, getExternalProduction, type ExternalProductionOverview } from '@/api/smartbi/factoryGold';
import { getReportComparison } from '@/api/externalIntegrations';
import { recentCalendarRange } from '@/utils/dateFormat';
import BlacklakeFixedChart from './BlacklakeFixedChart.vue';
import BlacklakeCostAnalysis from '@/views/production-analytics/BlacklakeCostAnalysis.vue';
import { BLACKLAKE_MODULES, fixedBiSnapshot, type FixedBiModule, type Period, type Snapshot } from './blacklakeFixedBi';

const props = defineProps<{ factoryId: string; module: FixedBiModule; defaultPeriod: Period | null; overview: ExternalProductionOverview | null }>();
const FactoryAnalysisChat = defineAsyncComponent(() => import('./FactoryAnalysisChat.vue'));
const aiPanelOpen = ref(false);
const costDetailsOpen = ref(false);
const dateRange = ref<Period | null>(null);
const current = shallowRef<Snapshot>({ production: null, cost: null });
const prior = shallowRef<Snapshot>({ production: null, cost: null });
const loaded = ref(false);
const errors = ref<string[]>([]);
const compareError = ref('');
const revision = ref(0);
const module = computed(() => BLACKLAKE_MODULES[props.module]);
const selection = computed(() => dateRange.value?.[0] && dateRange.value?.[1] ? dateRange.value : props.defaultPeriod);
const metrics = computed<readonly string[]>(() => module.value.metrics);
const costMetrics = ['cost', 'materials', 'issuePrice'];
const needsProduction = computed(() => metrics.value.some(metric => !costMetrics.includes(metric)));
const needsCost = computed(() => metrics.value.some(metric => costMetrics.includes(metric)));
const snapshot = computed(() => fixedBiSnapshot(props.module, current.value, prior.value));
const comparisonPeriod = computed<Period | null>(() => {
  if (!selection.value) return null;
  const start = new Date(`${selection.value[0]}T12:00:00`);
  const end = new Date(`${selection.value[1]}T12:00:00`);
  const days = Math.round((end.getTime() - start.getTime()) / 86400000) + 1;
  start.setDate(start.getDate() - 1);
  return recentCalendarRange(days, start);
});

watch(() => props.factoryId, () => { dateRange.value = null; compareError.value = ''; }, { flush: 'sync' });
watch([() => props.factoryId, selection, comparisonPeriod, needsProduction, needsCost, revision],
  async ([factoryId, period, before, production, cost], _, onCleanup) => {
    let active = true;
    onCleanup(() => { active = false; });
    current.value = { production: null, cost: null };
    prior.value = { production: null, cost: null };
    errors.value = [];
    loaded.value = !period || !before || (!production && !cost);
    if (loaded.value || !period || !before || !factoryId) return;

    async function load(window: Period, label: string) {
      const query = { factoryId, startDate: window[0], endDate: window[1] };
      const [p, c] = await Promise.allSettled([
        production ? getExternalProduction(query, false, true) : null,
        cost ? getExternalCost(query, true) : null,
      ]);
      const failed = (result: typeof p | typeof c) => result.status === 'rejected' || result.value?.success === false;
      return {
        period: window,
        production: p.status === 'fulfilled' && p.value?.success ? p.value.data : null,
        cost: c.status === 'fulfilled' && c.value?.success ? c.value.data : null,
        errors: [failed(p) ? `${label}黑湖报工读取失败` : '', failed(c) ? `${label}黑湖工单或领料读取失败` : ''].filter(Boolean),
      };
    }

    const [now, previous] = await Promise.all([load(period, '本期'), load(before, '对比期')]);
    if (!active) return;
    current.value = now;
    prior.value = previous;
    errors.value = [...now.errors, ...previous.errors];
    loaded.value = true;
  }, { immediate: true, flush: 'sync' });

async function useComparisonPeriod() {
  compareError.value = '';
  const factory = props.factoryId;
  try {
    const response = await getReportComparison(factory, 'blacklake');
    if (factory !== props.factoryId) return;
    const comparison = response.data;
    if (!response.success || !comparison?.available || !comparison.from || !comparison.to) throw new Error();
    dateRange.value = [comparison.from, comparison.to];
  } catch {
    if (factory === props.factoryId) compareError.value = '暂时无法读取外部软件对照的同期日期。';
  }
}

const collectedAt = computed(() => {
  const value = props.overview?.snapshotCollectedAt;
  return value ? new Intl.DateTimeFormat('zh-CN', {
    dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Shanghai', hourCycle: 'h23',
  }).format(new Date(value)) : '尚未同步';
});
</script>

<template>
  <section class="blacklake-board" data-testid="blacklake-fixed-board" :aria-label="module.title">
    <header class="scope">
      <div><h2>{{ module.title }}</h2><p>数据来源　黑湖 · 报工快照 {{ collectedAt }}（北京时间）</p></div>
      <div class="filters">
        <el-date-picker :model-value="selection" aria-label="黑湖统计期间" type="daterange" value-format="YYYY-MM-DD"
          start-placeholder="开始日期" end-placeholder="结束日期" @update:model-value="dateRange = $event" />
        <el-button @click="useComparisonPeriod">外部对照同期</el-button>
      </div>
      <p v-if="compareError" role="alert">{{ compareError }}</p>
    </header>
    <div v-if="!loaded" role="status">正在读取黑湖快照和对比期间…</div>
    <template v-else>
      <section class="synthesis" data-testid="blacklake-synthesis" aria-label="综合分析">
        <h3>综合分析</h3>
        <p v-if="selection">本期 {{ selection.join(' 至 ') }}，对比 {{ comparisonPeriod?.join(' 至 ') }}。期间按业务日期统计。</p>
        <p v-else>尚无可确定统计日期的黑湖报工快照。</p>
        <ul v-if="snapshot.charts.length">
          <li v-for="chart in snapshot.charts" :key="chart.key">{{ chart.finding }}</li>
        </ul>
        <h4>异常与需核实事项</h4>
        <ul v-if="overview?.stale || current.cost?.stale || snapshot.notices.length || errors.length">
          <li v-if="overview?.stale || current.cost?.stale">快照超过 36 小时未更新，请核实同步状态。</li>
          <li v-for="notice in snapshot.notices" :key="notice">{{ notice }}</li>
          <li v-for="error in errors" :key="error">{{ error }}</li>
        </ul>
        <p v-else>本页指标未标记缺数或待核异常。</p>
        <el-button v-if="errors.length" @click="revision++">重试读取</el-button>
      </section>
      <div v-if="snapshot.charts.length" class="charts">
        <BlacklakeFixedChart v-for="chart in snapshot.charts" :key="chart.key" :chart="chart" />
      </div>
      <el-empty v-else description="本期暂无可用的黑湖图表" />
      <section v-if="module.title === '成本分析' && current.cost && !current.cost.permissionMessage">
        <el-button @click="costDetailsOpen = !costDetailsOpen">{{ costDetailsOpen ? '收起' : '核对' }}工单与领料明细</el-button>
        <BlacklakeCostAnalysis v-if="costDetailsOpen" :data="current.cost" :factory-id="factoryId" can-view-price details-only
          :date-range="selection?.join('/')" />
      </section>
    </template>
    <div class="related">
      <router-link to="/external-software">核对外部软件数据</router-link>
      <el-button link type="primary" @click="aiPanelOpen = true">用黑湖数据问数</el-button>
    </div>
    <el-drawer v-model="aiPanelOpen" title="黑湖数据分析" destroy-on-close size="min(860px, 100%)">
      <FactoryAnalysisChat blacklake />
    </el-drawer>
  </section>
</template>

<style scoped>
.blacklake-board { display: grid; gap: 16px; }
.scope { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; }
.filters { display: flex; flex-wrap: wrap; gap: 8px; }
h2, h3, h4 { margin: 0; }
h2 { font-size: 22px; }
.scope p { margin: 4px 0 0; color: var(--el-text-color-secondary); }
.synthesis { background: var(--el-fill-color-light); border: 1px solid var(--el-border-color-light); border-radius: 12px; padding: 16px 20px; }
.synthesis h3 { font-size: 17px; }
.synthesis p, .synthesis ul { margin: 7px 0 10px; }
.synthesis ul { padding-inline-start: 20px; }
.synthesis li { line-height: 1.65; }
.charts { display: grid; gap: 14px; grid-template-columns: repeat(auto-fit, minmax(min(100%, 430px), 1fr)); }
.related { display: flex; flex-wrap: wrap; gap: 14px; font-size: 13px; }
</style>
