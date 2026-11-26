<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { get } from '@/api/request';
import { useAuthStore } from '@/store/modules/auth';
import { useFixedBiSource } from '@/composables/useFixedBiSource';
import { smartBiPaths } from '@/router/smartBiNavigation';
import FixedBiSourcePage from './FixedBiSourcePage.vue';
import { useSmartBiSections } from './useSmartBiSections';

const Dashboard = defineAsyncComponent(() => import('./Dashboard.vue'));
const AnalysisOverview = defineAsyncComponent(() => import('@/views/analytics/index.vue'));
const Indicators = defineAsyncComponent(() => import('@/views/indicator-center/IndicatorCenterDashboard.vue'));
const Alerts = defineAsyncComponent(() => import('@/views/analytics/AlertDashboard.vue'));
const Reports = defineAsyncComponent(() => import('@/views/analytics/ai-reports/index.vue'));
const route = useRoute();
const canSee = useSmartBiSections();
const auth = useAuthStore();
const factoryId = computed(() => auth.factoryId || '');
const { state } = useFixedBiSource(computed(() => auth.isFactoryViewReadOnly ? '' : factoryId.value));
const warningCount = ref<number | null>(null);
const warningLoading = ref(false);
watch([factoryId, state, () => canSee('warnings')], async ([id, source, allowed], _, onCleanup) => {
  warningCount.value = null;
  warningLoading.value = false;
  if (!id || !allowed || source !== 'native') return;
  let current = true;
  onCleanup(() => { current = false; });
  warningLoading.value = true;
  try {
    const response = await get<{ activeCount?: number }>(`/${id}/alerts/summary`);
    const count = response?.success ? response.data?.activeCount : undefined;
    if (current && typeof count === 'number' && Number.isSafeInteger(count) && count >= 0) {
      warningCount.value = count;
    }
  } catch {
    // The summary explicitly shows that the count was unavailable.
  } finally {
    if (current) warningLoading.value = false;
  }
}, { immediate: true });

watch(() => route.query.focus, async (focus) => {
  if (focus !== 'report' && focus !== 'warnings') return;
  await nextTick();
  document.getElementById(`bi-${focus}`)?.scrollIntoView({ block: 'start' });
}, { immediate: true, flush: 'post' });
</script>

<template>
  <div class="bi-overview">
    <h1>总览</h1>
    <FixedBiSourcePage v-if="canSee('dashboard') || canSee('overview') || canSee('indicators')"
      :page="canSee('dashboard') ? 'summary' : canSee('overview') ? 'overview' : 'indicator'">
      <Dashboard v-if="canSee('dashboard')" />
      <AnalysisOverview v-if="canSee('overview')" />
      <Indicators v-if="canSee('indicators')" />
    </FixedBiSourcePage>
    <el-card v-if="canSee('warnings')" id="bi-warnings" shadow="never">
      <template #header>预警汇总</template>
      <p>生产异常预警 · {{ warningLoading ? '正在读取' : warningCount === null ? '未取得条数' : `${warningCount} 条` }}</p>
      <router-link v-if="route.query.focus !== 'warnings'"
        :to="{ path: smartBiPaths.overview, query: { ...route.query, focus: 'warnings' } }">查看预警详情</router-link>
      <FixedBiSourcePage v-else page="alerts"><Alerts /></FixedBiSourcePage>
      <p v-if="canSee('quality')"><router-link
        :to="{ path: smartBiPaths.production, query: { ...route.query, tab: 'quality' } }">质量分析</router-link> · 未取得条数</p>
      <p v-if="canSee('cost-exceptions')"><router-link
        :to="{ path: smartBiPaths.production, query: { ...route.query, tab: 'cost-exceptions' } }">成本损耗异常</router-link> · 未取得条数</p>
    </el-card>
    <section v-if="canSee('report')" id="bi-report">
      <Reports v-if="route.query.reportId" />
      <FixedBiSourcePage v-else page="report"><Reports /></FixedBiSourcePage>
    </section>
  </div>
</template>

<style scoped>
.bi-overview { display: grid; gap: 16px; }
.bi-overview :is(h1, p) { margin-block: 0 12px; }
</style>
