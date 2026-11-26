import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter, type RouteRecordRaw } from 'vue-router';
import { appRoutes, setupRouterGuards } from '@/router';

const auth = vi.hoisted(() => ({
  isAuthenticated: true, isPlatform: false, factoryId: 'F-BI', factoryType: 'CENTRAL_KITCHEN',
  currentRole: 'factory_super_admin', user: { id: 1, username: 'test' },
}));
const access = vi.hoisted(() => ({
  canAccess: vi.fn<(module: string) => boolean>(), setRole: vi.fn(),
  loadFromDb: vi.fn(), isDbLoaded: false,
}));
vi.mock('@/store/modules/auth', () => ({ useAuthStore: () => auth }));
vi.mock('@/store/modules/permission', () => ({ usePermissionStore: () => access }));
vi.mock('@/api/externalIntegrations', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/api/externalIntegrations')>(),
  getFactoryExternalAuthorizations: vi.fn(async () => ({ blacklake: { authorized: true } })),
}));

const blank = { template: '<div />' };
function withBlankComponents(records: readonly RouteRecordRaw[]): RouteRecordRaw[] {
  return records.map(record => ({
    ...record,
    ...('component' in record && record.component ? { component: blank } : {}),
    ...(record.children ? { children: withBlankComponents(record.children) } : {}),
  }) as RouteRecordRaw);
}
const router = createRouter({ history: createMemoryHistory(), routes: withBlankComponents(appRoutes) });
setupRouterGuards(router);

const legacy = [
  ['/smart-bi', '/smart-bi/overview'],
  ['/analytics', '/smart-bi/overview'],
  ['/smart-bi/dashboard', '/smart-bi/overview'],
  ['/smart-bi/whatif', '/smart-bi/overview'],
  ['/smart-bi/gold-preview', '/smart-bi/overview'],
  ['/analytics/overview', '/smart-bi/overview'],
  ['/analytics/indicators', '/smart-bi/overview'],
  ['/analytics/ai-reports', '/smart-bi/overview?focus=report'],
  ['/analytics/alert-dashboard', '/smart-bi/overview?focus=warnings'],
  ['/production/analysis-query', '/smart-bi/production-cost?tab=data-analysis'],
  ['/production-analytics/production', '/smart-bi/production-cost?tab=data-analysis'],
  ['/production/bom-achievement', '/smart-bi/production-cost?tab=bom-achievement'],
  ['/production/process-io', '/smart-bi/production-cost?tab=process-io'],
  ['/production/labor-efficiency', '/smart-bi/production-cost?tab=labor-efficiency'],
  ['/production-analytics/efficiency', '/smart-bi/production-cost?tab=labor-efficiency'],
  ['/analytics/production-report', '/smart-bi/production-cost?tab=data-analysis&section=workshop-report'],
  ['/production-analytics/yield-cost', '/smart-bi/production-cost?tab=cost-summary&section=yield-cost'],
  ['/production-analytics/cost', '/smart-bi/production-cost?tab=cost-summary'],
  ['/production-analytics/cost-summary', '/smart-bi/production-cost?tab=cost-summary'],
  ['/lsm/cost', '/smart-bi/production-cost?tab=cost-summary'],
  ['/production/cost-variance', '/smart-bi/production-cost?tab=cost-variance'],
  ['/finance/cost-variance', '/smart-bi/production-cost?tab=cost-variance'],
  ['/production/cost-deviation-cases', '/smart-bi/production-cost?tab=cost-exceptions'],
  ['/finance/cost-deviation-cases', '/smart-bi/production-cost?tab=cost-exceptions'],
  ['/analytics/supply-chain', '/smart-bi/inventory-material?section=inventory'],
  ['/warehouse/material-price-trend', '/smart-bi/inventory-material?section=material-price'],
  ['/smart-bi/finance', '/smart-bi/analysis-hub?tab=finance&section=analysis'],
  ['/smart-bi/financial-dashboard', '/smart-bi/analysis-hub?tab=finance'],
  ['/smart-bi/sales', '/smart-bi/analysis-hub?tab=sales'],
  ['/analytics/trends', '/smart-bi/analysis-hub?tab=trend'],
  ['/analytics/kpi', '/smart-bi/analysis-hub?tab=kpi'],
  ['/indicator-center', '/smart-bi/analysis-hub?tab=kpi&sub=indicator'],
  ['/smart-bi/query', '/smart-bi/analysis?tab=query'],
] as const;

beforeEach(() => {
  Object.assign(auth, { currentRole: 'factory_super_admin', factoryId: 'F-BI', user: { id: 1, username: 'test' } });
  access.canAccess.mockReturnValue(true);
});

async function checkLanding(from: string, target: string) {
  const input = router.resolve(from);
  const query = { ...input.query, startDate: '2026-11-01', q: '产量', order: '91', session: 'qa', tags: ['a', 'b'] };
  await router.push({ path: input.path, query, hash: '#details', force: true });
  const expected = router.resolve(target);
  expect(router.currentRoute.value.path).toBe(expected.path);
  expect(router.currentRoute.value.query).toEqual({ ...query, ...expected.query });
  expect(router.currentRoute.value.hash).toBe('#details');
}

describe('B504 正式路由', () => {
  it.each(legacy)('%s → %s', checkLanding);

  it.each([
    ['/analytics/ai-reports/71', '/smart-bi/overview?focus=report&reportId=71'],
    ['/analytics/overview?view=product-cost', '/smart-bi/production-cost?tab=cost-summary'],
    ['/production/analysis-query?tab=process-io', '/smart-bi/production-cost?tab=process-io'],
    ['/production/analysis-query?tab=workshop-report', '/smart-bi/production-cost?tab=data-analysis&section=workshop-report'],
    ['/production/analysis-query?tab=yield-cost', '/smart-bi/production-cost?tab=cost-summary&section=yield-cost'],
    ['/quality/inspections', '/smart-bi/production-cost?tab=quality'],
    ['/quality/inspections?view=records', '/quality/inspections'],
    ['/quality/inspections?batchId=42&stage=final', '/quality/inspections'],
    ['/smart-bi/analysis-hub?tab=factory', '/smart-bi/analysis-hub?tab=kpi&section=factory'],
    ['/smart-bi/analysis-hub?tab=indicator', '/smart-bi/analysis-hub?tab=kpi&sub=indicator'],
    ['/smart-bi/analysis-hub?tab=kpi&sub=indicator', '/smart-bi/analysis-hub?tab=kpi&sub=indicator'],
    ['/unified/reports', '/smart-bi/query-templates?view=custom-reports'],
    ['/smart-bi/query-templates?view=custom-reports', '/smart-bi/query-templates?view=custom-reports'],
  ])('兼容深链 %s → %s', checkLanding);

  it('财务旧视图保留子页签与财务分析定位', async () => {
    await router.push('/smart-bi/finance?tab=cost&storeId=42');
    expect(router.currentRoute.value.query).toEqual({ financeTab: 'cost', tab: 'finance', section: 'analysis', storeId: '42' });
  });

  it('财务主管可进原财务来源，成本差异的生产旧链仍被拒绝', async () => {
    auth.currentRole = 'finance_manager';
    await router.push('/finance/cost-variance');
    expect(router.currentRoute.value.path).toBe('/smart-bi/production-cost');
    await router.push('/dashboard');
    await router.push('/production/cost-variance');
    expect(router.currentRoute.value.path).toBe('/403');
  });

  it('数据分析权限不能打开仓储来源，进销存总览仍可用', async () => {
    access.canAccess.mockImplementation(module => module === 'analytics');
    await router.push('/smart-bi/inventory-material?section=inventory');
    expect(router.currentRoute.value.path).toBe('/smart-bi/inventory-material');
    for (const path of ['/warehouse/material-price-trend', '/smart-bi/inventory-material?section=material-price']) {
      await router.push(path);
      expect(router.currentRoute.value.path).toBe('/403');
    }
  });

  it('真实租户与账号组合限制体验入口，同角色常规身份仍能进业务路由', async () => {
    await router.push('/system/products');
    expect(router.currentRoute.value.path).toBe('/system/products');
    Object.assign(auth, { factoryId: 'LIUSHANMEN', user: { id: 2, username: 'lsm_trial' } });
    await router.push('/dashboard');
    expect(router.currentRoute.value.path).toBe('/smart-bi/overview');
    for (const path of ['/system/products', '/quality/inspections?view=records', '/smart-bi/upload', '/smart-bi/food-kb-feedback']) {
      await router.push(path);
      expect(router.currentRoute.value.path).toBe('/403');
    }
    await router.push('/smart-bi/query?session=trial');
    expect(router.currentRoute.value.fullPath).toBe('/smart-bi/analysis?session=trial&tab=query');
  });
});
