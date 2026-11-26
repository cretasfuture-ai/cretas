<script setup lang="ts">
import { computed, provide, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useAuthStore } from '@/store/modules/auth';
import { explicitNativeBiSource, useFixedBiSource } from '@/composables/useFixedBiSource';
import { resolveProductionAnalysisTab, canSeeFactoryTypeGatedTabs } from '@/views/production/productionAnalysisTab';
import { resolveBusinessAnalysisTab } from './businessAnalysisTab';
import BlacklakeFixedBoard from './BlacklakeFixedBoard.vue';
import type { FixedBiModule } from './blacklakeFixedBi';

const props = defineProps<{ page: FixedBiModule | 'business' | 'productionHub' }>();
const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const factoryId = computed(() => auth.isFactoryViewReadOnly ? '' : auth.factoryId || '');
const { state, overview, period, reload } = useFixedBiSource(factoryId);
const nativeSelected = ref(false);
watch(factoryId, () => { nativeSelected.value = false; }, { flush: 'sync' });
provide(explicitNativeBiSource, computed(() => nativeSelected.value || state.value === 'native'));

const businessTabs = [
  { key: 'finance', label: '财务' }, { key: 'sales', label: '销售' },
  { key: 'trend', label: '趋势' }, { key: 'kpi', label: 'KPI·指标' },
  { key: 'factory', label: '工厂图表' },
];
const productionTabs = [
  { key: 'data-analysis', label: '生产数据分析', module: 'production' },
  { key: 'bom-achievement', label: 'BOM 用量对比', module: 'bom' },
  { key: 'process-io', label: '工序投入产出', module: 'process' },
  { key: 'labor-efficiency', label: '人效分析', module: 'labor' },
  { key: 'workshop-report', label: '车间生产报表', module: 'workshop' },
  { key: 'yield-cost', label: '成品出厂核算', module: 'cost' },
] as const;
const visibleProductionTabs = computed(() => canSeeFactoryTypeGatedTabs(auth.factoryType)
  ? productionTabs : productionTabs.slice(0, 4));
const businessTab = computed(() => resolveBusinessAnalysisTab(route.query));
const productionTab = computed(() => resolveProductionAnalysisTab(
  { tab: route.query.tab || 'data-analysis' }, auth.factoryType, true,
));
const selectedModule = computed<FixedBiModule>(() => {
  if (props.page === 'business') return businessTab.value === 'kpi' && route.query.sub === 'indicator'
    ? 'indicator' : businessTab.value;
  if (props.page === 'productionHub') return productionTabs.find(tab => tab.key === productionTab.value)?.module ?? 'production';
  return props.page;
});
function selectTab(tab: string | number) {
  void router.replace({ query: { ...route.query, tab: String(tab) } });
}
function selectKpi(sub: string | number) {
  void router.replace({ query: { ...route.query, tab: 'kpi', sub: String(sub) } });
}
</script>

<template>
  <div v-if="state === 'pending'" role="status">正在核实本厂数据来源…</div>
  <el-alert v-else-if="state === 'failed'" type="error" :closable="false" show-icon>
    <template #title>暂时无法核实本厂分析数据来源</template>
    <el-button size="small" @click="reload">重试</el-button>
  </el-alert>
  <template v-else>
    <div v-if="state === 'blacklake'" class="bi-source-control" data-testid="fixed-bi-source">
      <el-radio-group v-model="nativeSelected" aria-label="分析数据来源">
        <el-radio-button :value="false">黑湖</el-radio-button>
        <el-radio-button :value="true">本系统</el-radio-button>
      </el-radio-group>
      <span v-if="nativeSelected">当前仅使用 Cretas 本系统数据。上传报表另见「AI 问答 / 数据分析」。</span>
      <span v-else>当前仅使用黑湖同步数据。</span>
    </div>
    <template v-if="state === 'blacklake' && !nativeSelected">
      <template v-if="page === 'business'">
        <el-tabs :model-value="businessTab" @tab-change="selectTab">
          <el-tab-pane v-for="tab in businessTabs" :key="tab.key" :name="tab.key" :label="tab.label" />
        </el-tabs>
        <el-radio-group v-if="businessTab === 'kpi'" class="bi-source-control"
          :model-value="route.query.sub === 'indicator' ? 'indicator' : 'kpi'" aria-label="KPI 和指标中心" @change="selectKpi">
          <el-radio-button value="kpi">KPI 看板</el-radio-button>
          <el-radio-button value="indicator">指标中心</el-radio-button>
        </el-radio-group>
      </template>
      <el-tabs v-if="page === 'productionHub'" :model-value="productionTab" @tab-change="selectTab">
        <el-tab-pane v-for="tab in visibleProductionTabs" :key="tab.key" :name="tab.key" :label="tab.label" />
      </el-tabs>
      <BlacklakeFixedBoard :factory-id="factoryId" :module="selectedModule" :default-period="period" :overview="overview" />
    </template>
    <slot v-else />
  </template>
</template>

<style scoped>
.bi-source-control { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 16px; margin-bottom: 14px; }
.bi-source-control span { color: var(--el-text-color-secondary); font-size: 13px; }
</style>
