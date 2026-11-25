import { describe, expect, it } from 'vitest';
import { categoryBadge, createIssuesLoader, issueStatus, type IssuesContext } from '../issuesData';

/**
 * 「发现的问题」里的导入对账（B468 S1）：差异变条目、缺的一边不写 0、没核成不画 0 角标、读不到不画数。
 * 假 get 按 URL 回数据；词条桩把 key 和参数原样拼出来，断言「用了哪个词条、填了什么值」，不依赖译文。
 */
type Handler = (url: string) => Promise<unknown>;
const ok = (data: unknown) => Promise.resolve({ success: true, data });
const tStub = (key: string, values?: Record<string, unknown>) => `${key}${values ? JSON.stringify(values) : ''}`;

function makeGet(over: Record<string, Handler>) {
  const calls: string[] = [];
  const get = (url: string) => {
    calls.push(url);
    for (const [frag, h] of Object.entries(over)) if (url.includes(frag)) return h(url) as never;
    if (url.includes('/import-recon/') || url.endsWith('/issues/dispositions')) return ok([]) as never;
    if (url.includes('/production/data-suspects')) return ok({ items: [] }) as never;
    return ok([]) as never;
  };
  return { get, calls };
}

const ctx = (patch: Partial<IssuesContext> = {}): IssuesContext => ({ factoryId: 'F1', canRead: () => true, ...patch });
const side = (file: string, sheet: string, value: number | null, present = true) =>
  JSON.stringify({ kind: 'FILE', fileName: file, sheetName: sheet, present, value, unit: 'kg' });
const diffRow = {
  id: 'd1', bizDate: '2026-10-13', productCode: 'TA001', diffValue: -26.6, unit: 'kg', updatedAt: '2026-11-25T08:00:00',
  sideA: side('周生产表.xlsx', 'Sheet1', 120.4),
  sideB: side('产能分析表.xlsx', '2026年10月13日', 147),
  causes: JSON.stringify([{ type: 'NOTE_QUOTE', fileName: '产能分析表.xlsx', sheet: '2026年10月13日', quote: 'PS：另试包装 5箱' }]),
};
const run = (status: string, extra: Record<string, unknown> = {}) =>
  ({ id: 'r9', status, comparedCount: 3, foundCount: 1, notMeasured: '[]', ...extra });
const loaderWith = (diffs: unknown[], runs: unknown[], over: Record<string, Handler> = {}) =>
  createIssuesLoader({
    t: tStub,
    get: makeGet({ '/import-recon/diffs': () => ok(diffs), '/import-recon/runs': () => ok(runs), ...over }).get as never,
  });

describe('发现的问题：导入对账（B468 S1）', () => {
  it('差异变成「导入对账」条目：两边文件/表/数值都写出来，备注原文作为可能原因', async () => {
    const L = loaderWith([diffRow], [run('MEASURED')]);
    await L.load(ctx());
    const i = L.S.issues.find((x) => x.sourceType === 'IMPORT_RECON_DIFF');
    expect(i).toMatchObject({ key: 'IMPORT_RECON_DIFF:d1', category: 'importRecon', sourceId: 'd1' });
    expect(i?.title).toContain('"date":"2026-10-13"');
    expect(i?.title).toContain('"product":"TA001"');
    expect(i?.title).toContain('"diff":"26.6 kg"'); // 差额取绝对值，写清单位
    expect(i?.summary).toContain('"fileA":"周生产表.xlsx"');
    expect(i?.summary).toContain('"sheetB":"2026年10月13日"');
    expect(i?.summary).toContain('"a":"120.4 kg"');
    expect(i?.summary).toContain('"quote":"PS：另试包装 5箱"');
    expect(categoryBadge('importRecon', L.S.src, L.S.issues, L.S.dispositions, true)).toBe(1);
  });

  it('缺的一边写「没有这一条」，不写成 0', async () => {
    const L = loaderWith([{ ...diffRow, causes: '[]', sideB: side('产能分析表.xlsx', '', null, false) }], [run('MEASURED')]);
    await L.load(ctx());
    const s = L.S.issues[L.S.issues.length - 1].summary;
    expect(s).toContain('"b":"issues.importRecon.missing"');
    expect(s).not.toContain('"b":"0');
  });

  it('量到了且没有差异 ⇒ 角标 0；最近一次没核成 ⇒ 不画 0，写「没核：原因」', async () => {
    const clean = loaderWith([], [run('MEASURED', { foundCount: 0 })]);
    await clean.load(ctx());
    expect(clean.S.src.importRecon.state).toBe('ok');
    expect(categoryBadge('importRecon', clean.S.src, clean.S.issues, clean.S.dispositions, true)).toBe(0);

    const notMeasured = loaderWith([], [run('NOT_MEASURED', {
      comparedCount: 0, foundCount: 0, notMeasured: JSON.stringify([{ source: '*', reason: '本厂只有这一份产量表' }]),
    })]);
    await notMeasured.load(ctx());
    expect(notMeasured.S.src.importRecon.state).toBe('na');
    expect(notMeasured.S.src.importRecon.note).toContain('issues.importRecon.notMeasured');
    expect(notMeasured.S.src.importRecon.note).toContain('本厂只有这一份产量表');
    expect(categoryBadge('importRecon', notMeasured.S.src, notMeasured.S.issues, notMeasured.S.dispositions, true)).toBeNull();

    const failed = loaderWith([], [run('FAILED', { notMeasured: JSON.stringify([{ source: '*', reason: '对账出错没核成' }]) })]);
    await failed.load(ctx());
    expect(failed.S.src.importRecon.state).toBe('na');
  });

  it('读不到 ⇒ 这一路标读取失败、不画数；没有读权限 ⇒ 不发请求', async () => {
    const bad = loaderWith([], [], { '/import-recon/diffs': () => Promise.reject(new Error('503')) });
    await bad.load(ctx());
    expect(bad.S.src.importRecon.state).toBe('error');
    expect(bad.S.src.importRecon.note).toContain('503');
    expect(categoryBadge('importRecon', bad.S.src, bad.S.issues, bad.S.dispositions, true)).toBeNull();

    const a = makeGet({});
    const L = createIssuesLoader({ t: tStub, get: a.get as never });
    await L.load(ctx({ canRead: (m) => m.includes('sales') && !m.includes('finance') }));
    expect(L.S.src.importRecon.state).toBe('na');
    expect(a.calls.some((u) => u.includes('/import-recon'))).toBe(false);
  });

  it('处置记录按 IMPORT_RECON_DIFF:id 对上，已关闭的不进角标', async () => {
    const L = loaderWith([diffRow], [run('MEASURED')], {
      '/issues/dispositions': () => ok([
        { sourceType: 'IMPORT_RECON_DIFF', sourceId: 'd1', status: 'CLOSED', conclusion: 'HANDLED', reason: '已补齐', title: 't' }]),
    });
    await L.load(ctx());
    expect(categoryBadge('importRecon', L.S.src, L.S.issues, L.S.dispositions, true)).toBe(0);
    expect(issueStatus(L.S.issues.find((x) => x.sourceId === 'd1')!, L.S.dispositions)).toBe('closed');
  });
});
