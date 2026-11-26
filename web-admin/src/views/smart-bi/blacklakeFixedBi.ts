import type { ExternalCostData, ExternalMaterialIssue, ExternalProductionData, ExternalProductionRow } from '@/api/smartbi/factoryGold';

type Metric = 'finished' | 'products' | 'quality' | 'stages' | 'cost' | 'materials' | 'issuePrice';
interface Module {
  title: string;
  metrics: readonly Metric[];
  missing?: string;
}

export const BLACKLAKE_MODULES = {
  dashboard: { title: '经营驾驶舱', metrics: ['finished', 'products', 'cost', 'quality'] },
  overview: { title: '分析概览', metrics: ['finished', 'quality', 'cost', 'materials'] },
  report: { title: 'AI 经营报告', metrics: ['finished', 'products', 'quality', 'cost', 'materials'] },
  finance: { title: '财务', metrics: ['cost'], missing: '黑湖快照未提供收入、利润和应收应付；工单成本仅涵盖生产成本。' },
  sales: { title: '销售', metrics: [], missing: '黑湖快照未提供销售订单、出货、成交金额或客户。成品入库不能作为销量。' },
  trend: { title: '趋势', metrics: ['finished', 'cost'] },
  kpi: { title: 'KPI 看板', metrics: ['finished', 'quality', 'stages'], missing: '黑湖未同步 KPI 目标、合格率目标或达标阈值。' },
  indicator: { title: '指标中心', metrics: ['finished', 'quality', 'stages'], missing: '黑湖未同步计划量、标准工时或 KPI 目标。' },
  factory: { title: '工厂图表', metrics: ['finished', 'products', 'quality', 'stages', 'cost', 'materials'] },
  production: { title: '生产数据分析', metrics: ['finished', 'products', 'stages', 'quality'], missing: '黑湖报工快照不含投入量。出成率以成本页中具有同单位领料与产出的可比工单为准。' },
  workshop: { title: '车间生产报表', metrics: ['stages'], missing: '黑湖同步频率以快照时间为准，无法显示实时工位状态。' },
  bom: { title: 'BOM 用量对比', metrics: ['materials'], missing: '黑湖领料有实领数量，未同步 BOM 标准投入，无法计算标准差。' },
  process: { title: '工序投入产出', metrics: ['stages'], missing: '黑湖报工未提供工序投入，无法核算工序投入产出比。' },
  labor: { title: '人效分析', metrics: [], missing: '黑湖快照未提供实做工时、人员工时或人效分母。' },
  quality: { title: '质量分析', metrics: ['quality'], missing: '仅统计报工不良，黑湖快照未提供质检单及抽检结果。' },
  alerts: { title: '异常预警', metrics: ['quality', 'cost'], missing: '黑湖未同步预警阈值。仅显示快照过期、缺数、报工不良和有凭据的计价异常。' },
  cost: { title: '成本分析', metrics: ['cost', 'materials'] },
  costVariance: { title: '成本差异', metrics: ['cost'], missing: '黑湖未同步标准成本，图表只比较两段实绩。' },
  costExceptions: { title: '成本损耗异常', metrics: ['cost', 'materials'], missing: '黑湖未同步损耗阈值。请结合缺价、冲销及已登记的异常核对工单和领料。' },
  supply: { title: '进销存总览', metrics: ['materials'], missing: '黑湖同步仅涵盖生产领料，未提供采购入库、销售出库或期末库存。' },
  price: { title: '物料均价趋势', metrics: ['issuePrice', 'materials'], missing: '按黑湖领料的有效单价计算；库存收发存的历史均价缺少源数据。' },
} as const satisfies Record<string, Module>;

export type FixedBiModule = keyof typeof BLACKLAKE_MODULES;
export type Period = [string, string];
export type Snapshot = { production: ExternalProductionData | null; cost: ExternalCostData | null; period?: Period };

export interface Point { label: string; value: number }
export interface FixedChart {
  key: string;
  title: string;
  unit: string;
  kind: 'line' | 'bar';
  points: Point[];
  basis: string;
  total: number;
  previous: number | null;
  finding: string;
}

const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 6 });
export const formatBiValue = (value: number, unit: string) => `${number.format(value)} ${unit}`;
const productLabel = (name: string | null, code: string) => name && name !== code ? `${name} · ${code}` : name || code || '未登记产品';
const total = (points: Point[]) => points.reduce((sum, point) => sum + point.value, 0);

function grouped<Row>(rows: Row[], key: (row: Row) => string, value: (row: Row) => number): Point[] {
  const totals = new Map<string, number>();
  for (const row of rows) {
    const label = key(row);
    totals.set(label, (totals.get(label) ?? 0) + value(row));
  }
  return [...totals.entries()].map(([label, value]) => ({ label, value }));
}

type ChartInput = Omit<FixedChart, 'finding' | 'total' | 'previous'>;
function chart(input: ChartInput, prior: Point[], totals?: { current: number; previous: number | null }): FixedChart[] {
  if (!input.points.length) return [];
  const points = [...input.points].sort(input.kind === 'line'
    ? (a, b) => a.label.localeCompare(b.label)
    : (a, b) => b.value - a.value || a.label.localeCompare(b.label, 'zh-CN'));
  const highest = points.reduce((high, point) => point.value > high.value ? point : high);
  const current = totals?.current ?? total(points);
  const previous = totals ? totals.previous : (prior.length ? total(prior) : null);
  const changeUnit = input.unit === '%' ? '个百分点' : input.unit;
  const comparison = previous === null ? '前一等长期间缺少可比记录'
    : `前一等长期间为 ${formatBiValue(previous, input.unit)}，变化 ${formatBiValue(current - previous, changeUnit)}`;
  return [{ ...input, points, total: current, previous,
    finding: `${input.title}为 ${formatBiValue(current, input.unit)}。${highest.label}最高，为 ${formatBiValue(highest.value, input.unit)}。${comparison}。` }];
}

const finished = (rows: ExternalProductionRow[], unit: string) => rows.filter(row => row.processName === '成品入库' && row.unit === unit);
function costPoints(data: ExternalCostData | null): Point[] {
  if (data?.permissionMessage) return [];
  // The cost page's plotted values are the daily total returned by this endpoint.
  return (data?.daily ?? []).flatMap(row => row.totalCost === null ? [] : [{ label: row.costDate, value: row.totalCost }]);
}

function productCosts(data: ExternalCostData | null): Point[] {
  if (data?.permissionMessage) return [];
  return (data?.products ?? []).flatMap(row => row.totalCost === null ? [] : [{
    label: productLabel(row.productName, row.productCode), value: row.totalCost,
  }]);
}

function rate(rows: ExternalProductionRow[]) {
  const { good, defect } = rows.reduce((acc, row) => ({
    good: acc.good + row.goodQty, defect: acc.defect + row.defectQty,
  }), { good: 0, defect: 0 });
  return good + defect > 0 ? defect * 100 / (good + defect) : null;
}

function dailyRates(rows: ExternalProductionRow[]): Point[] {
  const days = new Map<string, ExternalProductionRow[]>();
  for (const row of rows) {
    const day = days.get(row.reportDate) ?? [];
    day.push(row);
    days.set(row.reportDate, day);
  }
  return [...days].flatMap(([label, rows]) => {
    const value = rate(rows);
    return value === null ? [] : [{ label, value }];
  });
}

function weightedPrices(rows: ExternalMaterialIssue[]) {
  const days = new Map<string, { quantity: number; extendedPrice: number }>();
  let quantity = 0;
  let extendedPrice = 0;
  for (const row of rows) {
    if (row.effectiveUnitPrice === null || row.quantity <= 0
        || row.priceSource === 'price_missing' || row.priceSource === 'invalid_valuation') continue;
    const day = days.get(row.issueDate) ?? { quantity: 0, extendedPrice: 0 };
    day.quantity += row.quantity;
    day.extendedPrice += row.quantity * row.effectiveUnitPrice;
    days.set(row.issueDate, day);
    quantity += row.quantity;
    extendedPrice += row.quantity * row.effectiveUnitPrice;
  }
  return {
    average: quantity > 0 ? extendedPrice / quantity : null,
    points: [...days].map(([label, day]) => ({ label, value: day.extendedPrice / day.quantity })),
  };
}

function issuesByDate(snapshot: Snapshot) {
  const rows = snapshot.cost?.materialIssues ?? [];
  const period = snapshot.period;
  return period ? rows.filter(row => row.issueDate >= period[0] && row.issueDate <= period[1]) : rows;
}

export function fixedBiSnapshot(moduleKey: FixedBiModule, current: Snapshot, previous: Snapshot) {
  const module: Module = BLACKLAKE_MODULES[moduleKey];
  const rows = current.production?.rows ?? [];
  const prior = previous.production?.rows ?? [];
  const units = [...new Set(rows.map(row => row.unit).filter(Boolean))].sort();
  const notices = module.missing ? [module.missing] : [];
  const charts: FixedChart[] = [];

  for (const metric of module.metrics) {
    const start = charts.length;
    switch (metric) {
      case 'finished':
      case 'products': {
        const byDate = metric === 'finished';
        const key = byDate ? (row: ExternalProductionRow) => row.reportDate
          : (row: ExternalProductionRow) => productLabel(row.productName, row.productCode);
        const basis = '黑湖报工 · 成品入库工序 · 按同一单位汇总良品，其他工序与单位分别统计。';
        for (const unit of units) {
          charts.push(...chart({ key: `${metric}-${unit}`, title: byDate ? '成品入库良品' : '成品良品排行',
            unit, basis, kind: byDate ? 'line' : 'bar', points: grouped(finished(rows, unit), key, row => row.goodQty) },
          grouped(finished(prior, unit), key, row => row.goodQty)));
        }
        break;
      }
      case 'quality': {
        const keys = new Map(rows.map(row => [JSON.stringify([row.processName, row.unit]), row]));
        for (const [key, { processName, unit }] of keys) {
          if (!unit || !processName) continue;
          const same = (row: ExternalProductionRow) => row.processName === processName && row.unit === unit;
          const selected = rows.filter(same);
          const previousRows = prior.filter(same);
          const currentRate = rate(selected);
          if (currentRate === null) continue;
          const defects = selected.filter(row => row.defectQty > 0);
          const top = defects.reduce<ExternalProductionRow | null>((max, row) => !max || row.defectQty > max.defectQty ? row : max, null);
          const title = `${processName}报工不良率（${unit}）`;
          charts.push(...chart({ key: `quality-${key}`, title, unit: '%', kind: 'line', points: dailyRates(selected),
            basis: '同一工序、同一计量单位的不良量 ÷（良品量 + 不良量）。无分母日期留空。' },
          dailyRates(previousRows), { current: currentRate, previous: rate(previousRows) }));
          if (top) notices.push(`需核实 · ${top.reportDate} ${productLabel(top.productName, top.productCode)}，${processName}报工不良 ${formatBiValue(top.defectQty, unit)}，为该工序和单位内最高单个产品日记录。`);
        }
        break;
      }
      case 'stages':
        for (const unit of units) {
          const points = (data: ExternalProductionRow[]) => grouped(
            data.filter(row => row.unit === unit && row.processName), row => row.processName, row => row.goodQty);
          const before = new Map(points(prior).map(point => [point.label, point.value]));
          // Processes are independent; a batch can appear in multiple stages.
          for (const point of points(rows)) {
            const process = point.label;
            const trend = (data: ExternalProductionRow[]) => grouped(
              data.filter(row => row.unit === unit && row.processName === process), row => row.reportDate, row => row.goodQty);
            charts.push(...chart({ key: `stage-${JSON.stringify([process, unit])}`, title: `${process}良品`, unit, kind: 'line',
              points: trend(rows), basis: '按工序和单位独立统计，同一批次可跨工序，工序间不可相加。' },
            trend(prior), { current: point.value, previous: before.get(process) ?? null }));
          }
        }
        break;
      case 'cost': {
        const cost = current.cost;
        charts.push(...chart({ key: 'cost-daily', title: '每日工单总成本', unit: '元', kind: 'line',
          points: costPoints(cost), basis: '按工单成本日，取同期间成本页的黑湖总成本。工单成本不含制费。' }, costPoints(previous.cost)));
        charts.push(...chart({ key: 'cost-product', title: '产品工单总成本', unit: '元', kind: 'bar',
          points: productCosts(cost), basis: '按黑湖产品编码与工单成本日汇总，含已记录的冲销。' }, productCosts(previous.cost)));
        const summary = cost?.summary;
        if (summary?.costMissingOrders) notices.push(`需核实 · ${summary.costMissingOrders} 张工单缺总成本。`);
        if (summary?.overheadMissingCount) notices.push(`缺数 · ${summary.overheadMissingCount} 张工单未提供制费。`);
        for (const day of cost?.daily.filter(row => row.hasMaterialCredit) ?? []) {
          notices.push(`需核实 · ${day.costDate} 含材料冲销或退料。`);
        }
        break;
      }
      case 'materials': {
        const issues = current.cost?.materialIssues ?? [];
        const before = previous.cost?.materialIssues ?? [];
        const issueUnits = new Set(issues.map(row => row.unit));
        for (const unit of issueUnits) {
          if (!unit) continue;
          const points = (data: typeof issues) => grouped(data.filter(row => row.unit === unit),
            row => productLabel(row.materialName, row.materialCode), row => row.quantity);
          charts.push(...chart({ key: `issues-${unit}`, title: '物料领料净量', unit, kind: 'bar', points: points(issues),
            basis: '黑湖领料及退料，含本期工单关联的跨期领料。按同单位加总。' }, points(before)));
        }
        const missing = issues.filter(row => row.priceSource === 'price_missing' || row.priceSource === 'invalid_valuation');
        if (missing.length) {
          const sample = missing[0];
          notices.push(`需核实 · ${missing.length} 条领料缺价或计价待核，例如 ${sample.issueDate} ${productLabel(sample.materialName, sample.materialCode)}（工单 ${sample.workOrderCode || '未登记'}）。`);
        }
        break;
      }
      case 'issuePrice': {
        const rows = issuesByDate(current);
        const earlier = issuesByDate(previous);
        const key = (row: ExternalMaterialIssue) => JSON.stringify([row.materialCode, row.unit]);
        const eligible = rows.filter(row => row.unit && row.materialCode && row.effectiveUnitPrice !== null && row.quantity > 0
          && (row.priceSource === 'reported' || row.priceSource === 'moving_avg'));
        const byMaterial = new Map(eligible.map(row => [key(row), row]));
        const ranked = grouped(eligible, key, () => 1).sort((a, b) => b.value - a.value || a.label.localeCompare(b.label));
        if (ranked.length > 3) notices.push('按有效计价行数显示前三个物料与单位组合，完整领料仍可在成本分析核对。');
        for (const { label } of ranked.slice(0, 3)) {
          const example = byMaterial.get(label);
          if (!example?.unit) continue;
          const currentPrice = weightedPrices(eligible.filter(row => key(row) === label));
          const previousPrice = weightedPrices(earlier.filter(row => key(row) === label));
          if (currentPrice.average === null) continue;
          charts.push(...chart({
            key: `issue-price-${label}`, title: `${productLabel(example.materialName, example.materialCode)}领料加权均价`,
            unit: `元/${example.unit}`, kind: 'line', points: currentPrice.points,
            basis: '同物料、同单位的正数领料，按领用量加权有效单价。退料和缺价或待核行不参与。',
          }, previousPrice.points, { current: currentPrice.average, previous: previousPrice.average }));
        }
        break;
      }
    }
    if (charts.length === start) {
      const missing: Record<Metric, string> = {
        finished: '成品入库良品', products: '产品良品排行', quality: '可计算分母的报工不良率',
        stages: '带工序与单位的报工', cost: '有金额的工单成本', materials: '带计量单位的领料', issuePrice: '有效领料单价',
      };
      notices.push(`缺数 · 所选期间没有可展示的${missing[metric]}。`);
    }
  }
  if (module.metrics.some(metric => metric === 'cost' || metric === 'materials') && current.cost?.permissionMessage) {
    notices.push(current.cost.permissionMessage);
  }
  return { charts, notices };
}
