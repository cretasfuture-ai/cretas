import { flushPromises, mount } from '@vue/test-utils';
import ElementPlus from 'element-plus';
import { beforeEach, expect, it, vi } from 'vitest';
import { get } from '@/api/request';
import DashboardFinance from '../DashboardFinance.vue';

vi.mock('@/api/request', () => ({ get: vi.fn() }));
vi.mock('@/store/modules/auth', () => ({ useAuthStore: () => ({ factoryId: 'F006' }) }));
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }));

beforeEach(() => vi.clearAllMocks());

it.each([
  { cost: 20000, hidden: false, expected: ['3.0 万元', '2.0 万元', '1.0 万元', '33.3 %'] },
  { cost: null, hidden: false, expected: ['3.0 万元', '--', '--', '--'] },
  { cost: 20000, hidden: true, expected: ['--', '--', '--', '--'] },
])('renders the profit report amounts (cost=$cost, hidden=$hidden)', async ({ cost, hidden, expected }) => {
  vi.mocked(get).mockResolvedValueOnce({
    success: true,
    data: {
      amountsHidden: hidden,
      trendChart: { data: [{ period: '2026-11', revenue: 30000, cost }] },
      metrics: [
        { metricCode: 'GROSS_PROFIT', value: 10000 },
        { metricCode: 'GROSS_MARGIN', value: 33.33 },
      ],
    },
  });
  const wrapper = mount(DashboardFinance, { global: { plugins: [ElementPlus] } });
  await flushPromises();
  expect(get).toHaveBeenCalledWith('/F006/smart-bi/analysis/finance', expect.objectContaining({
    params: expect.objectContaining({ analysisType: 'profit' }),
  }));
  expect(wrapper.findAll('.stat-value').map(value => value.text().replace(/\s+/g, ' '))).toEqual(expected);
  wrapper.unmount();
});
