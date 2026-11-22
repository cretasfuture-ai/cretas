<script setup lang="ts">
import type { ExternalCostData, ExternalProductionOverview } from '@/api/smartbi/factoryGold';

defineProps<{
  data: ExternalProductionOverview | null;
  cost: ExternalCostData | null;
  error: string;
  costError: string;
  costLoading: boolean;
}>();

const dateTime = new Intl.DateTimeFormat('zh-CN', {
  dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Shanghai', hourCycle: 'h23',
});
const quantity = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 6 });

function displayOutput(rows: ExternalProductionOverview['latestOutput']) {
  return rows.map(row => `${quantity.format(Number(row.quantity))} ${row.unit}`).join('、');
}
</script>

<template>
  <UCard v-if="data || error" class="blacklake-overview" data-testid="blacklake-production-overview">
    <template #header>
      <div class="overview-header">
        <div>
          <h2>生产概览</h2>
          <p v-if="data">本厂生产数据来自{{ data.sourceLabel }} · 成品入库良品量</p>
        </div>
        <nav v-if="data" aria-label="生产分析入口">
          <UButton to="/production/analysis-query?tab=data-analysis" variant="soft">生产数据分析</UButton>
          <UButton to="/production-analytics/cost" variant="outline">成本分析</UButton>
        </nav>
      </div>
    </template>
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-else-if="data">
      <p v-if="data.snapshotCollectedAt" class="snapshot" :class="{ stale: data.stale }">
        <span v-if="data.stale">数据未更新 · </span>采集于
        <time :datetime="data.snapshotCollectedAt">{{ dateTime.format(new Date(data.snapshotCollectedAt)) }}</time>（北京时间）
      </p>
      <p v-else class="snapshot">黑湖快照尚未同步</p>
      <dl class="production-metrics">
        <div>
          <dt>最近一天产量<span v-if="data.latestReportDate"> · {{ data.latestReportDate }}</span></dt>
          <dd>{{ displayOutput(data.latestOutput) || '暂无成品入库记录' }}</dd>
        </div>
        <div>
          <dt>本周产量 · {{ data.weekStart }} 至 {{ data.weekEnd }}</dt>
          <dd>{{ displayOutput(data.weekOutput) || '暂无成品入库记录' }}</dd>
        </div>
        <div>
          <dt>本周工单数（按工单成本日期）</dt>
          <dd v-if="costLoading">读取中…</dd>
          <dd v-else-if="costError || cost?.permissionMessage">{{ costError || cost?.permissionMessage }}</dd>
          <dd v-else-if="cost?.summary?.workOrderCount">{{ quantity.format(cost.summary.workOrderCount) }} 单</dd>
          <dd v-else>暂无工单记录</dd>
          <dd v-if="cost?.costCollectedAt && !cost.permissionMessage" class="snapshot" :class="{ stale: cost.stale }">
            <span v-if="cost.stale">数据未更新 · </span>采集于
            <time :datetime="cost.costCollectedAt">{{ dateTime.format(new Date(cost.costCollectedAt)) }}</time>
          </dd>
        </div>
      </dl>
    </template>
  </UCard>
</template>

<style scoped>
.blacklake-overview { margin-bottom: 16px; }
.overview-header, .overview-header nav { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.overview-header { justify-content: space-between; }
.overview-header h2 { font-size: 16px; font-weight: 600; }
.overview-header p, .snapshot { color: var(--ui-text-muted); font-size: 13px; }
.snapshot.stale { color: var(--ui-warning); }
.production-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 215px), 1fr)); gap: 16px; margin-top: 12px; }
.production-metrics dt { color: var(--ui-text-muted); }
.production-metrics dd { margin: 4px 0; font-size: 16px; font-weight: 600; }
.production-metrics dd.snapshot { font-size: 13px; font-weight: 400; }
</style>
