import { i18n } from '@/i18n';
import { defaultLocale } from '@/i18n/preferences';

const suffixKeys: Record<string, string> = {
  趋势: 'trend', 对比: 'comparison', 占比: 'share', 分布: 'distribution', 排名: 'ranking',
};

/** Translate known chart captions only. Series, dimensions and category values belong to the data. */
export function localizeAskChartTitle(title: string): string {
  if (i18n.global.locale.value === defaultLocale) return title;
  const { t } = i18n.global;
  const grouped = /^按「([^」]+)」汇总「([^」]+)」$/.exec(title);
  if (grouped) return t('common.ask.chartTitle.grouped', { group: grouped[1], metric: grouped[2] });

  if (title === '数据概览') return t('common.ask.chartTitle.overview');
  const derived = /^(.+?)\s*(趋势|对比|占比|分布|排名)(?:分析)?(\s*\([^)]*\))?$/.exec(title);
  if (!derived) return title;
  const key = suffixKeys[derived[2] ?? ''];
  return t(`common.ask.chartTitle.${key}`, { metric: derived[1] }) + (derived[3] ?? '');
}
