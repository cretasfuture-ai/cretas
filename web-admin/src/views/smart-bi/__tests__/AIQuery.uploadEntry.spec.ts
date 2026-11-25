/**
 * B355-S1B: 问数据 AIQuery.vue 统一入口。
 * 开关 (feature-config ai_upload_entry) 开 + 显式选表 => 走 Java 流入口 (contractVersion/uploadId/sourceScope);
 * 开关关 / 没读到 => 与改前逐字一致 (直连 chatAnalysisStream, 不碰 fetch)。
 * 真实组件收发: 只 mock fetch (SSE) 与开关读取, 其余是产品代码。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { setExplicitLocale } from '@/i18n/preferences';

const executeIntentMock = vi.fn();
const chatAnalysisStreamMock = vi.fn(() => ({ abort: vi.fn() }));
const chatAnalysisMock = vi.fn(async () => ({ success: false }));
const entryEnabledMock = vi.fn(async (_factoryId: string) => true);

vi.mock('@/api/smartbi/intent-chat', () => ({
  executeIntent: (...args: unknown[]) => executeIntentMock(...args),
  confirmIntentAction: vi.fn(),
  fetchCachedXlsx: vi.fn(),
  submitIntentFeedback: vi.fn(async () => true),
}));
vi.mock('@/api/smartbi', () => ({
  chatAnalysis: (...args: unknown[]) => chatAnalysisMock(...(args as [])),
  chatAnalysisStream: (...args: unknown[]) => chatAnalysisStreamMock(...(args as [])),
  getUploadHistory: vi.fn(async () => []),
  deduplicateUploads: vi.fn(async () => ({})),
  logFeedback: vi.fn(async () => ({})),
}));
vi.mock('@/api/smartbi/uploadEntry', async importOriginal => ({
  ...await importOriginal<typeof import('@/api/smartbi/uploadEntry')>(),
  getUploadEntryEnabled: (factoryId: string) => entryEnabledMock(factoryId),
  uploadEntryBlockedForViewer: () => false,
}));
vi.mock('@/store/modules/auth', () => ({
  useAuthStore: () => ({ factoryId: 'F001', businessDomain: 'FACTORY', user: { id: 1 } }),
}));
vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {} }),
  useRouter: () => ({ push: vi.fn() }),
}));
vi.mock('@/utils/echarts', () => ({
  default: { init: () => ({ setOption: vi.fn(), resize: vi.fn(), dispose: vi.fn() }) },
}));
vi.mock('@/utils/echarts-fmt', () => ({ processEChartsOptions: (o: unknown) => o }));
vi.mock('@/composables/useChartResize', () => ({
  useChartResize: () => ({ observe: vi.fn(), disconnect: vi.fn() }),
}));
vi.mock('marked', () => ({ marked: (s: string) => s }));
vi.mock('dompurify', () => ({ default: { sanitize: (s: string) => s } }));
vi.mock('@/components/smartbi', () => ({ AIInsightPanel: { template: '<div />' } }));
vi.mock('@/components/smartbi/SmartBIEmptyState.vue', () => ({ default: { template: '<div />' } }));
vi.mock('@/components/smart-bi/MaterializedAnalysisPanel.vue', () => ({ default: { template: '<div />' } }));
vi.mock('@/api/smartbi/materialized', () => ({ listFactoryTemplates: vi.fn(async () => []) }));

import AIQuery from '../AIQuery.vue';
import { usePermissionStore } from '@/store/modules/permission';

const globalStubs = {
  'el-button': {
    props: ['disabled', 'loading'],
    emits: ['click'],
    template: '<button class="el-button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  'el-link': { emits: ['click'], template: '<a class="el-link" @click="$emit(\'click\')"><slot /></a>' },
  'el-icon': { template: '<i><slot /></i>' },
  'el-input': { template: '<input />' },
  'el-autocomplete': { template: '<div class="el-autocomplete"><slot :item="{ value: \'\' }" /></div>' },
  'el-tag': { template: '<span><slot /></span>' },
  'el-tooltip': { template: '<div><slot /></div>' },
  'el-table': { template: '<table><slot /></table>' },
  'el-table-column': { template: '<td><slot /></td>' },
  'el-select': { template: '<select><slot /></select>' },
  'el-option': { template: '<option><slot /></option>' },
  'el-switch': { template: '<input type="checkbox" />' },
  'el-empty': { template: '<div><slot /></div>' },
  'el-alert': { template: '<div><slot /></div>' },
  'el-segmented': { props: ['modelValue', 'options'], emits: ['update:modelValue'], template: '<div class="el-segmented" />' },
};

interface Msg {
  role: string;
  content: string;
  loading?: boolean;
  incompleteReason?: string;
  clarifyActions?: string[];
}
interface Vm {
  inputQuery: string;
  selectedUploadId: number | null;
  handleSendMessage: () => Promise<void>;
  chatHistory: Msg[];
}

const ev = (name: string, data: unknown) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
const okResult = {
  status: 'COMPLETED', intentCode: 'UPLOAD_ANALYSIS', intentRecognized: true,
  resultData: { success: true, answer: '各产品销售额占比如下', charts: [] },
};

function stubSse(...streams: string[][]) {
  const queue = [...streams];
  const fetchMock = vi.fn(async () => {
    const frames = queue.shift() ?? [];
    return new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        for (const frame of frames) controller.enqueue(new TextEncoder().encode(frame));
        controller.close();
      },
    }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

async function mountAs(role = 'factory_super_admin'): Promise<VueWrapper> {
  usePermissionStore().setRole(role, 'F001', 'FACTORY', 1, { skipDbLoad: true });
  const wrapper = mount(AIQuery, { global: { stubs: globalStubs } });
  await flushPromises();
  return wrapper;
}

async function ask(wrapper: VueWrapper, question: string) {
  const vm = wrapper.vm as unknown as Vm;
  vm.inputQuery = question;
  await vm.handleSendMessage();
  await flushPromises();
  await new Promise(resolve => setTimeout(resolve, 30));
  await flushPromises();
}

const lastAssistant = (wrapper: VueWrapper) =>
  [...(wrapper.vm as unknown as Vm).chatHistory].reverse().find(m => m.role === 'assistant')!;

describe('AIQuery 问数据统一入口 (B355-S1B)', () => {
  afterEach(() => { setExplicitLocale(); vi.unstubAllGlobals(); });
  beforeEach(() => {
    setActivePinia(createPinia());
    sessionStorage.clear();
    executeIntentMock.mockReset();
    chatAnalysisStreamMock.mockReset();
    chatAnalysisStreamMock.mockImplementation(() => ({ abort: vi.fn() }));
    chatAnalysisMock.mockClear();
    entryEnabledMock.mockReset();
    entryEnabledMock.mockResolvedValue(true);
  });

  it('开关关: 直连 chatAnalysisStream, 请求参数与改前一致, 不发 fetch', async () => {
    entryEnabledMock.mockResolvedValue(false);
    const fetchMock = stubSse([]);
    const wrapper = await mountAs();
    (wrapper.vm as unknown as Vm).selectedUploadId = 77;
    await ask(wrapper, '各产品的销售额占比是多少？');
    expect(fetchMock).not.toHaveBeenCalled();
    expect(executeIntentMock).not.toHaveBeenCalled();
    expect(chatAnalysisStreamMock).toHaveBeenCalledOnce();
    expect((chatAnalysisStreamMock.mock.calls[0] as unknown[])[0]).toEqual({
      query: '各产品的销售额占比是多少？',
      templateCode: undefined,
      data: undefined,
      fields: undefined,
      table_type: undefined,
      uploadId: '77',
      uploadExplicitlySelected: true,
      history: undefined,
      sessionId: expect.any(String),
      turnId: expect.any(String),
    });
    wrapper.unmount();
  });

  it('开关没读到 (读取失败按 false): 同样走旧路径', async () => {
    entryEnabledMock.mockRejectedValue(new Error('feature-config down'));
    const fetchMock = stubSse([]);
    const wrapper = await mountAs();
    (wrapper.vm as unknown as Vm).selectedUploadId = 77;
    await ask(wrapper, '各产品的销售额占比是多少？');
    expect(fetchMock).not.toHaveBeenCalled();
    expect(chatAnalysisStreamMock).toHaveBeenCalledOnce();
    wrapper.unmount();
  });

  it('开关开 + 显式选表: 走 Java 流入口, 带 contractVersion/uploadId/sourceScope, 首块即显示, 一个终态', async () => {
    const fetchMock = stubSse([
      ev('progress', { stage: 'upload_analysis', message: '正在分析' }),
      ev('chunk', '各产品'),
      ev('result', okResult),
      ev('complete', { status: 'COMPLETED' }),
    ]);
    const wrapper = await mountAs();
    (wrapper.vm as unknown as Vm).selectedUploadId = 77;
    await ask(wrapper, '各产品的销售额占比是多少？');
    expect(chatAnalysisStreamMock).not.toHaveBeenCalled();
    expect(chatAnalysisMock).not.toHaveBeenCalled();
    expect(executeIntentMock).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledOnce();
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('/api/mobile/F001/ai-intents/execute/stream');
    expect(JSON.parse(String(init.body))).toEqual({
      userInput: '各产品的销售额占比是多少？', mode: 'READ', contractVersion: 1, uploadId: 77,
      sourceScope: 'current_upload', sessionId: expect.any(String),
    });
    const assistants = (wrapper.vm as unknown as Vm).chatHistory.filter(m => m.role === 'assistant' && m.content !== undefined);
    const answer = assistants[assistants.length - 1];
    expect(answer.content).toContain('各产品销售额占比如下');
    expect(answer.loading).toBe(false);
    wrapper.unmount();
  });

  it('开关开但没选具体表: 仍走旧路径 (不发 fetch)', async () => {
    const fetchMock = stubSse([]);
    const wrapper = await mountAs();
    await ask(wrapper, '查一下今天的库存');
    expect(fetchMock).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it.each([
    ['上传分析失败', '表格分析中断了，没有得到完整结果，请重新提问。'],
    ['选项失效', '选项已失效，请重新提问。'],
    ['无权/找不到表', '找不到这张表，或当前账号无权使用它。请重新选择表格。'],
  ])('%s: 服务端原话显示, 不静默改投直连上传问答', async (_name, message) => {
    stubSse([ev('chunk', '半截'), ev('result', { status: 'FAILED', intentRecognized: false, message }), ev('complete', {})]);
    const wrapper = await mountAs();
    (wrapper.vm as unknown as Vm).selectedUploadId = 77;
    await ask(wrapper, '各产品的销售额占比是多少？');
    expect(lastAssistant(wrapper).content).toBe(message);
    expect(chatAnalysisStreamMock).not.toHaveBeenCalled();
    expect(chatAnalysisMock).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('断开: 没有终态就断流 = 标记为中断, 不补投', async () => {
    stubSse([ev('chunk', '半截答案')]);
    const wrapper = await mountAs();
    (wrapper.vm as unknown as Vm).selectedUploadId = 77;
    await ask(wrapper, '各产品的销售额占比是多少？');
    expect(lastAssistant(wrapper).incompleteReason).toBe('connection_interrupted');
    expect(chatAnalysisMock).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('先问按钮点选带 intentCode + sessionId; 再点一次得到失效提示, 不静默答旧问题', async () => {
    const clarify = {
      status: 'NEED_CLARIFICATION', intentRecognized: true, message: '请选择要分析的数据',
      suggestedActions: [{ actionCode: 'SELECT_INTENT', actionName: '分析已选的表', parameters: { intentCode: 'UPLOAD_ANALYSIS:77' } }],
    };
    const expired = { status: 'FAILED', intentRecognized: false, message: '选项已失效，请重新提问。' };
    const fetchMock = stubSse(
      [ev('result', clarify), ev('complete', {})],
      [ev('result', okResult), ev('complete', {})],
      [ev('result', expired), ev('complete', {})],
    );
    const wrapper = await mountAs();
    (wrapper.vm as unknown as Vm).selectedUploadId = 77;
    await ask(wrapper, '各产品的销售额占比是多少？');
    expect(lastAssistant(wrapper).clarifyActions).toEqual(['分析已选的表']);

    await wrapper.find('[data-testid="suggested-action-0"]').trigger('click');
    await flushPromises();
    await new Promise(resolve => setTimeout(resolve, 30));
    await flushPromises();
    const first = JSON.parse(String((fetchMock.mock.calls[0] as unknown as [string, RequestInit])[1].body));
    const second = JSON.parse(String((fetchMock.mock.calls[1] as unknown as [string, RequestInit])[1].body));
    expect(second).toMatchObject({ intentCode: 'UPLOAD_ANALYSIS:77', sessionId: first.sessionId, uploadId: 77, contractVersion: 1 });
    expect(lastAssistant(wrapper).content).toContain('各产品销售额占比如下');

    // 再点一次 (按文字发送同一句): 服务端回失效 -> 原话显示, 没有掉回旧答案
    await ask(wrapper, '分析已选的表');
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(lastAssistant(wrapper).content).toBe('选项已失效，请重新提问。');
    expect(chatAnalysisMock).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});
