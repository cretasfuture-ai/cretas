<script setup lang="ts">
import { useT } from '@/i18n-pilot/useT';

const { t } = useT();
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
      : h(ElEmpty, { description: t('common.smartBiNav.missingExternalSource') });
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
    <h1>{{ t('nav.menu.smartbi_production_cost') }}</h1>
    <nav v-for="group in (['production', 'cost'] as const)" :key="group" class="bi-tab-group">
      <strong>{{ group === 'production' ? t('common.smartBiNav.production') : t('common.smartBiNav.cost') }}</strong>
      <el-button v-for="tab in tabs.filter(tab => tab.group === group)" :key="tab.key"
        :type="active === tab.key ? 'primary' : 'default'" :aria-current="active === tab.key ? 'page' : undefined"
        @click="select(tab.key)">{{ t(tab.titleKey) }}</el-button>
    </nav>
    <nav v-if="active === 'data-analysis' && legacySectionsAllowed && canSee('workshop-report')" class="bi-tab-group">
      <el-button :type="section === 'data-analysis' ? 'primary' : 'default'" @click="select(active)">{{ t('common.smartBiNav.productionAnalysis') }}</el-button>
      <el-button :type="section === 'workshop-report' ? 'primary' : 'default'" @click="select(active, 'workshop-report')">{{ t('common.smartBiNav.workshopReport') }}</el-button>
    </nav>
    <nav v-if="active === 'cost-summary'" class="bi-tab-group">
      <el-button v-if="canSee('cost-summary')" :type="section === 'cost-summary' ? 'primary' : 'default'" @click="select(active)">{{ t('common.smartBiNav.costSummary') }}</el-button>
      <el-button v-if="canSee('cost-summary')" :type="section === 'factory-cost' ? 'primary' : 'default'" @click="select(active, 'factory-cost')">{{ t('common.smartBiNav.costAnalysis') }}</el-button>
      <el-button v-if="legacySectionsAllowed && canSee('yield-cost')" :type="section === 'yield-cost' ? 'primary' : 'default'" @click="select(active, 'yield-cost')">{{ t('common.smartBiNav.outboundCosting') }}</el-button>
    </nav>
    <FixedBiSourcePage v-if="section && showSection" :key="section" :page="modules[section]">
      <QualityResults v-if="section === 'quality'" analysis-only />
      <component v-else :is="native[section]" />
    </FixedBiSourcePage>
    <el-empty v-else :description="t('common.smartBiNav.unavailableSource')" />
  </div>
</template>

<style scoped>
.bi-tab-group { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-block: 12px; }
.bi-tab-group :deep(.el-button + .el-button) { margin-left: 0; }
</style>
