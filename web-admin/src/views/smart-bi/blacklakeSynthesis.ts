import type { ExternalProductionOverview, ExternalProductionRow } from '@/api/smartbi/factoryGold';
import type { Period, Snapshot } from './blacklakeFixedBi';

type Translate = (key: string, values?: Record<string, string | number>) => string;

export function blacklakeSynthesis(snapshot: Snapshot, overview: ExternalProductionOverview | null,
  previous: Period | null, t: Translate) {
  const rows = snapshot.production?.rows ?? [];
  const number = (n: number, digits: number) => n.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const findings: string[] = [];
  const finished = new Map<string, number>();
  for (const row of rows) if (row.processName === '成品入库' && row.unit) {
    finished.set(row.unit, (finished.get(row.unit) ?? 0) + row.goodQty);
  }
  if (finished.size) findings.push(t('common.blacklakeFixed.synthesis.finished', {
    values: [...finished].map(([unit, value]) => `${number(value, unit.toUpperCase() === 'KG' ? 1 : 0)} ${unit}`).join(' / '),
  }));
  const cost = snapshot.cost;
  if (cost && !cost.permissionMessage && cost.summary?.totalCost != null) {
    const top = cost.products.filter(p => p.totalCost != null).sort((a, b) => (b.totalCost ?? 0) - (a.totalCost ?? 0))[0];
    findings.push(t('common.blacklakeFixed.synthesis.cost', { total: number(cost.summary.totalCost, 2),
      product: top?.productName || top?.productCode || '—', amount: top?.totalCost == null ? '—' : number(top.totalCost, 2) }));
  }
  const groups = new Map<string, ExternalProductionRow[]>();
  for (const row of rows) if (row.processName && row.unit) {
    const key = JSON.stringify([row.processName, row.unit]);
    groups.set(key, [...(groups.get(key) ?? []), row]);
  }
  const positive = new Set<string>();
  const zero = new Set<string>();
  const quality: string[] = [];
  for (const group of groups.values()) {
    const first = group[0];
    const defect = group.reduce((n, row) => n + row.defectQty, 0);
    const good = group.reduce((n, row) => n + row.goodQty, 0);
    if (defect <= 0) { zero.add(first.processName); continue; }
    positive.add(first.processName);
    const days = new Map<string, {good: number; defect: number}>();
    for (const row of group) {
      const day = days.get(row.reportDate) ?? { good: 0, defect: 0 };
      day.good += row.goodQty; day.defect += row.defectQty; days.set(row.reportDate, day);
    }
    const rate = (d: {good: number; defect: number}) => d.good + d.defect > 0 ? 100 * d.defect / (d.good + d.defect) : 0;
    const peak = [...days].sort((a, b) => rate(b[1]) - rate(a[1]))[0];
    quality.push(t('common.blacklakeFixed.synthesis.quality', { process: first.processName, unit: first.unit,
      rate: number(100 * defect / (good + defect), 1), date: peak[0], peak: number(rate(peak[1]), 1) }));
  }
  for (const name of positive) zero.delete(name);
  if (quality.length) findings.push(quality.join('；'));
  if (zero.size) findings.push(t('common.blacklakeFixed.synthesis.zero', { count: zero.size }));
  const warnings: string[] = [];
  if (overview?.stale || cost?.stale) warnings.push(t('common.blacklakeFixed.synthesis.stale'));
  if (cost?.summary?.overheadMissingCount) warnings.push(t('common.blacklakeFixed.synthesis.overhead'));
  if (snapshot.period && rows.length) {
    const reported = new Set(rows.map(row => row.reportDate));
    const start = new Date(`${snapshot.period[0]}T00:00:00Z`);
    const end = new Date(`${snapshot.period[1]}T00:00:00Z`);
    const missing: string[] = [];
    if ((end.getTime() - start.getTime()) / 86400000 <= 62) {
      for (let day = start.getTime(); day <= end.getTime(); day += 86400000) {
        const date = new Date(day).toISOString().slice(0, 10);
        if (!reported.has(date)) missing.push(date);
      }
      if (missing.length) warnings.push(t('common.blacklakeFixed.synthesis.missingDays', { count: missing.length, dates: missing.slice(-3).join(', ') }));
    }
  }
  const incomplete = !!previous && (!overview?.earliestActivityDate || previous[0] < overview.earliestActivityDate);
  if (incomplete) warnings.push(t('common.blacklakeFixed.synthesis.incomplete'));
  if (warnings.length) findings.push(warnings.join('；'));
  return { findings: findings.slice(0, 5), incomplete };
}
