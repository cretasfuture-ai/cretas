import type { LocationQuery } from 'vue-router';
import { smartBiPaths } from './smartBiNavigation';

// Each section uses the permissions of the page that supplied its content.
export const biSources = {
  dashboard: ['/smart-bi/dashboard'],
  overview: ['/analytics/overview'],
  indicators: ['/analytics/indicators'],
  report: ['/analytics/ai-reports'],
  warnings: ['/analytics/alert-dashboard'],
  'data-analysis': ['/production/analysis-query'],
  'workshop-report': ['/production/analysis-query'],
  'bom-achievement': ['/production/analysis-query'],
  'process-io': ['/production/analysis-query'],
  quality: ['/quality/inspections'],
  'labor-efficiency': ['/production/analysis-query', '/production-analytics/efficiency'],
  'cost-summary': ['/production-analytics/cost-summary'],
  'yield-cost': ['/production/analysis-query'],
  'cost-variance': ['/production/cost-variance', '/finance/cost-variance'],
  'cost-exceptions': ['/production/cost-deviation-cases', '/finance/cost-deviation-cases'],
  inventory: ['/analytics/supply-chain'],
  'material-price': ['/warehouse/material-price-trend'],
} as const;

export type BiSource = keyof typeof biSources;

export const productionTabs = [
  { key: 'data-analysis', title: '生产数据分析', group: 'production' },
  { key: 'bom-achievement', title: 'BOM 用量对比', group: 'production' },
  { key: 'process-io', title: '工序投入产出', group: 'production' },
  { key: 'quality', title: '质量分析', group: 'production' },
  { key: 'labor-efficiency', title: '人效', group: 'production' },
  { key: 'cost-summary', title: '成本汇总', group: 'cost' },
  { key: 'cost-variance', title: '成本差异', group: 'cost' },
  { key: 'cost-exceptions', title: '成本损耗异常', group: 'cost' },
] as const;

export function smartBiSourcesForRoute(path: string, query: LocationQuery): readonly BiSource[] {
  if (path === smartBiPaths.overview) {
    if (query.focus === 'report') return ['report'];
    if (query.focus === 'warnings') return ['warnings'];
    return ['dashboard', 'overview', 'indicators', 'report', 'warnings'];
  }
  if (path === smartBiPaths.inventory) {
    if (query.section === 'inventory' || query.section === 'material-price') return [query.section];
    return ['inventory', 'material-price'];
  }
  if (path === smartBiPaths.production) {
    if (query.tab === 'data-analysis' && query.section === 'workshop-report') return ['workshop-report'];
    if (query.tab === 'cost-summary' && query.section === 'yield-cost') return ['yield-cost'];
    const tab = productionTabs.find(tab => tab.key === query.tab);
    return tab ? [tab.key] : productionTabs.map(tab => tab.key);
  }
  return [];
}
