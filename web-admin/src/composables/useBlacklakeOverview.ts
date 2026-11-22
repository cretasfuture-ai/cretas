import { computed, ref, shallowRef, watch, type Ref } from 'vue';
import {
  getExternalCost, getExternalProductionOverview,
  type ExternalCostData, type ExternalProductionOverview,
} from '@/api/smartbi/factoryGold';
import type { PythonServiceError } from '@/api/smartbi/common';
import { getFactoryExternalAuthorizations, isExternalAuthorized } from '@/api/externalIntegrations';

export function useBlacklakeOverview(factoryId: Ref<string>) {
  const source = ref<'pending' | 'native' | 'blacklake' | 'failed'>('pending');
  const data = shallowRef<ExternalProductionOverview | null>(null);
  const cost = shallowRef<ExternalCostData | null>(null);
  const error = ref('');
  const costError = ref('');
  const costLoading = ref(false);
  const refresh = ref(0);

  watch([factoryId, refresh], async ([factory], _, onCleanup) => {
    let cancelled = false;
    onCleanup(() => { cancelled = true; });
    source.value = factory ? 'pending' : 'native';
    data.value = null;
    cost.value = null;
    error.value = '';
    costError.value = '';
    costLoading.value = false;
    if (!factory) return;

    try {
      const result = await getExternalProductionOverview(factory);
      if (cancelled) return;
      if (!result.success) throw new Error(result.message);
      data.value = result.data;
    } catch (cause) {
      if (cancelled) return;
      if ((cause as PythonServiceError | undefined)?.status === 403) {
        try {
          const authorizations = await getFactoryExternalAuthorizations(factory, true);
          if (cancelled) return;
          const isBlacklake = isExternalAuthorized(authorizations, 'blacklake');
          source.value = isBlacklake ? 'blacklake' : 'native';
          if (isBlacklake) error.value = '本厂生产数据来自黑湖。当前身份没有经营分析查看权限。';
        } catch {
          if (cancelled) return;
          source.value = 'failed';
          error.value = '暂时无法核实本厂生产数据来源，请刷新重试';
        }
      } else {
        source.value = 'failed';
        error.value = cause instanceof Error && cause.message
          ? cause.message : '暂时无法读取本厂生产来源，请刷新重试';
      }
      return;
    }

    source.value = data.value?.sourceSystem === 'blacklake' ? 'blacklake' : 'native';
    if (source.value !== 'blacklake' || !data.value) return;
    costLoading.value = true;
    try {
      const result = await getExternalCost({
        factoryId: factory, startDate: data.value.weekStart, endDate: data.value.weekEnd,
      }, true);
      if (cancelled) return;
      if (!result.success) throw new Error(result.message);
      cost.value = result.data;
    } catch (cause) {
      if (!cancelled) costError.value = cause instanceof Error && cause.message
        ? cause.message : '黑湖工单读取失败，请刷新重试';
    } finally {
      if (!cancelled) costLoading.value = false;
    }
  }, { immediate: true, flush: 'sync' });

  return {
    source, data, cost, error, costError, costLoading,
    showNative: computed(() => source.value === 'native'),
    reload: () => { refresh.value++; },
  };
}
