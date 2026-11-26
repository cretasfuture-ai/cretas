<script setup lang="ts">
import { computed, defineAsyncComponent, defineComponent, h, inject } from 'vue';
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router';
import { ElEmpty } from 'element-plus';
import { fixedBiHasExternalSource } from '@/composables/useFixedBiSource';
import { productionTabs } from '@/router/smartBiSources';
import { useAuthStore } from '@/store/modules/auth';
import { canSeeFactoryTypeGatedTabs, canSeeProductionDataAnalysis } from '@/views/production/productionAnalysisTab';
import type { FixedBiModule } from './blacklakeFixedBi';
import FixedBiSourcePage from './FixedBiSourcePage.vue';
import { useSmartBiSections } from './useSmartBiSections';

const ProductionAnalysis = defineAsyncComponent(() => import('@/views/production-analytics/ProductionAnalysis.vue'));
const NativeProductionAnalysis = defineComponent({
  setup() {
    const auth = useAuthStore();
    const external = inject(fixedBiHasExternalSource);
    return () => canSeeProductionDataAnalysis(auth.factoryType, external?.value ?? false)
      ? h(ProductionAnalysis)
      : h(ElEmpty, { description: '无数据。当前工厂未接入此页所需的外部生产来源。' });
  },
});
const native = {
  'data-analysis': NativeProductionAnalysis,
  'workshop-report': defineAsyncComponent(() => import('@/views/analytics/production-report/index.vue')),
  'bom-achievement': defineAsyncComponent(() => import('@/views/production/BomAchievementView.vue')),
  'process-io': defineAsyncComponent(() => import('@/views/production/ProcessIOComparison.vue')),
  'labor-efficiency': defineAsyncComponent(() => import('@/views/production/labor-efficiency/index.vue')),
  'cost-summary': defineAsyncComponent(() => import('@/views/production-analytics/M67CostSummary.vue')),
  'factory-cost': defineAsyncComponent(() => import('@/views/production-analytics/FactoryCostAnalysis.vue')),
  'yield-cost': defineAsyncComponent(() => import('@/views/production-analytics/M67YieldCost.vue')),
  'cost-variance': defineAsyncComponent(() => import('@/views/finance/cost-variance/index.vue')),
  'cost-exceptions': defineAsyncComponent(() => import('@/views/finance/cost-deviation-cases/index.vue')),
};
const QualityResults = defineAsyncComponent(() => import('@/views/quality/inspections/list.vue'));
const modules: Record<keyof typeof native | 'quality', FixedBiModule> = {
  'data-analysis': 'production', 'workshop-report': 'workshop', 'bom-achievement': 'bom',
  'process-io': 'process', quality: 'quality', 'labor-efficiency': 'labor', 'cost-summary': 'cost',
  'factory-cost': 'cost', 'yield-cost': 'cost', 'cost-variance': 'costVariance', 'cost-exceptions': 'costExceptions',
};

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const canSee = useSmartBiSections();
const tabs = computed(() => productionTabs.filter(tab => canSee(tab.key)
  || (tab.key === 'cost-summary' && canSee('yield-cost'))));
const active = computed(() => tabs.value.find(tab => tab.key === route.query.tab)?.key ?? tabs.value[0]?.key);
const legacySectionsAllowed = computed(() => canSeeFactoryTypeGatedTabs(auth.factoryType));
const section = computed(() => {
  if (active.value === 'data-analysis' && route.query.section === 'workshop-report') return 'workshop-report';
  if (active.value === 'cost-summary' && route.query.section === 'yield-cost') return 'yield-cost';
  if (active.value === 'cost-summary' && route.query.section === 'factory-cost') return 'factory-cost';
  return active.value;
});
const showSection = computed(() => {
  if (section.value === 'workshop-report' || section.value === 'yield-cost') {
    return legacySectionsAllowed.value && canSee(section.value);
  }
  return !!active.value && canSee(active.value);
});

function select(tab: string, section?: string) {
  const query: LocationQueryRaw = { ...route.query, tab, section };
  void router.replace({ query, hash: route.hash });
}
</script>

<template>
  <div>
    <h1>生产与成本</h1>
    <nav v-for="group in (['production', 'cost'] as const)" :key="group" class="bi-tab-group">
      <strong>{{ group === 'production' ? '生产' : '成本' }}</strong>
      <el-button v-for="tab in tabs.filter(tab => tab.group === group)" :key="tab.key"
        :type="active === tab.key ? 'primary' : 'default'" :aria-current="active === tab.key ? 'page' : undefined"
        @click="select(tab.key)">{{ tab.title }}</el-button>
    </nav>
    <nav v-if="active === 'data-analysis' && legacySectionsAllowed && canSee('workshop-report')" class="bi-tab-group">
      <el-button :type="section === 'data-analysis' ? 'primary' : 'default'" @click="select(active)">生产数据分析</el-button>
      <el-button :type="section === 'workshop-report' ? 'primary' : 'default'" @click="select(active, 'workshop-report')">车间实时生产报表</el-button>
    </nav>
    <nav v-if="active === 'cost-summary'" class="bi-tab-group">
      <el-button v-if="canSee('cost-summary')" :type="section === 'cost-summary' ? 'primary' : 'default'" @click="select(active)">成本汇总</el-button>
      <el-button v-if="canSee('cost-summary')" :type="section === 'factory-cost' ? 'primary' : 'default'" @click="select(active, 'factory-cost')">成本分析</el-button>
      <el-button v-if="legacySectionsAllowed && canSee('yield-cost')" :type="section === 'yield-cost' ? 'primary' : 'default'" @click="select(active, 'yield-cost')">成品出厂核算</el-button>
    </nav>
    <FixedBiSourcePage v-if="section && showSection" :key="section" :page="modules[section]">
      <QualityResults v-if="section === 'quality'" analysis-only />
      <component v-else :is="native[section]" />
    </FixedBiSourcePage>
    <el-empty v-else description="无数据。当前工厂类型或权限不支持此分析来源。" />
  </div>
</template>

<style scoped>
.bi-tab-group { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-block: 12px; }
.bi-tab-group :deep(.el-button + .el-button) { margin-left: 0; }
</style>
