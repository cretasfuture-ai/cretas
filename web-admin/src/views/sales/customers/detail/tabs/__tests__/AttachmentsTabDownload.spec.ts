/**
 * 客户详情「文件附件」下载: 附件桶已私有 (2026-11-28 关公共读)。
 * 必须先经带登录凭证的 /download-url 取短时签名链接再打开;
 * 不能直接 window.open 后端 /download (新窗口不带 Authorization 头, 会被拦)。
 */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { get } from '@/api/request';
import { getAttachmentDownloadUrl } from '@/api/attachment';
import { useAuthStore } from '@/store/modules/auth';
import AttachmentsTab from '../AttachmentsTab.vue';
import { customerTabStubs } from './customerTabStubs';

vi.mock('@/api/request', () => ({ get: vi.fn() }));
vi.mock('@/api/attachment', () => ({ getAttachmentDownloadUrl: vi.fn() }));
vi.mock('element-plus', () => ({ ElMessage: vi.fn() }));
vi.mock('@/utils/errorToast', () => ({
  handleCatchError: vi.fn(),
  getErrorMessage: (e: unknown, f: string) => (e instanceof Error ? e.message : f),
}));

const SIGNED = 'https://cretas-media.oss-cn-shanghai.aliyuncs.com/F006/attachments/2026/08/07/a.pdf?Expires=1&Signature=x';
let openSpy: ReturnType<typeof vi.spyOn>;

async function mountTab() {
  const pinia = createPinia();
  setActivePinia(pinia);
  useAuthStore().user = {
    id: 1, username: 'QA-user', email: '', createdAt: '', updatedAt: '', isActive: true,
    userType: 'factory', factoryUser: { factoryId: 'F006', role: 'factory_super_admin', permissions: [] },
  } as never;
  vi.mocked(get).mockResolvedValueOnce({
    success: true,
    data: [{ id: 'ATT-1', fileName: '合同.pdf', fileSize: 2048, contentType: 'application/pdf' }],
  } as never);
  const wrapper = mount(AttachmentsTab, {
    props: { customerId: 'QA-C1' },
    global: { plugins: [pinia], stubs: customerTabStubs },
  });
  await flushPromises();
  return wrapper;
}

beforeEach(() => {
  openSpy = vi.spyOn(window, 'open').mockReturnValue(null);
});
afterEach(() => {
  openSpy.mockRestore();
  vi.clearAllMocks();
});

it('opens a freshly signed link fetched with credentials, never the unauthenticated /download route', async () => {
  vi.mocked(getAttachmentDownloadUrl).mockResolvedValueOnce({ success: true, data: { url: SIGNED } });
  const wrapper = await mountTab();

  await wrapper.get('[data-testid="customer-attachment-download-ATT-1"]').trigger('click');
  await flushPromises();

  expect(getAttachmentDownloadUrl).toHaveBeenCalledWith('ATT-1', 'F006');
  expect(openSpy).toHaveBeenCalledTimes(1);
  expect(openSpy).toHaveBeenCalledWith(SIGNED, '_blank', 'noopener');
  expect(openSpy.mock.calls.flat().join(' ')).not.toContain('/attachments/ATT-1/download');
  wrapper.unmount();
});

it('re-fetches a new signature on every click so an expired link is never reused', async () => {
  vi.mocked(getAttachmentDownloadUrl)
    .mockResolvedValueOnce({ success: true, data: { url: `${SIGNED}&n=1` } })
    .mockResolvedValueOnce({ success: true, data: { url: `${SIGNED}&n=2` } });
  const wrapper = await mountTab();
  const button = wrapper.get('[data-testid="customer-attachment-download-ATT-1"]');

  await button.trigger('click');
  await flushPromises();
  await button.trigger('click');
  await flushPromises();

  expect(getAttachmentDownloadUrl).toHaveBeenCalledTimes(2);
  expect(openSpy.mock.calls.map((c) => c[0])).toEqual([`${SIGNED}&n=1`, `${SIGNED}&n=2`]);
  wrapper.unmount();
});

it('hands a backend refusal (e.g. cross-factory 403) to the shared error toast and opens nothing', async () => {
  const { handleCatchError } = await import('@/utils/errorToast');
  const refusal = Object.assign(new Error('无权访问该工厂'), { status: 403 });
  vi.mocked(getAttachmentDownloadUrl).mockRejectedValueOnce(refusal);
  const wrapper = await mountTab();

  await wrapper.get('[data-testid="customer-attachment-download-ATT-1"]').trigger('click');
  await flushPromises();

  expect(openSpy).not.toHaveBeenCalled();
  expect(handleCatchError).toHaveBeenCalledWith(refusal, expect.stringContaining('合同.pdf'));
  wrapper.unmount();
});
