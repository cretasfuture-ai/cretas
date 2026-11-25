import { describe, expect, it } from 'vitest';
import { categoryBadge, createIssuesLoader, issueStatus, reconCurrentRun, type IssuesContext } from '../issuesData';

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
  causes: '[]',
};
const run = (status: string, extra: Record<string, unknown> = {}) =>
  ({ id: 'r9', status, comparedCount: 3, foundCount: 1, uploadIds: '[]', notMeasured: '[]', ...extra });
const nm = (...items: [string, number, string[]][]) =>
  JSON.stringify(items.map(([code, count, examples]) => ({ code, reason: `兜底-${code}`, count, examples })));
const badge = (L: ReturnType<typeof createIssuesLoader>) =>
  categoryBadge('importRecon', L.S.src, L.S.issues, L.S.dispositions, true);
const loaderWith = (diffs: unknown[], runs: unknown[], over: Record<string, Handler> = {}) =>
  createIssuesLoader({
    t: tStub,
    get: makeGet({ '/import-recon/diffs': () => ok(diffs), '/import-recon/runs': () => ok(runs),
      '/import-recon/profiles': () => ok([{ id: 'p1', enabled: true }]), ...over }).get as never,
  });

describe('发现的问题：导入对账（B468 S1）', () => {
  it('差异变成「导入对账」条目：两边文件/表/数值都写出来', async () => {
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
    expect(badge(clean)).toBe(0);

    for (const status of ['NOT_MEASURED', 'FAILED']) {
      const code = status === 'FAILED' ? 'FAILED' : 'NO_COUNTERPART';
      const L = loaderWith([], [run(status, { comparedCount: 0, foundCount: 0, notMeasured: nm([code, 1, []]) })]);
      await L.load(ctx());
      expect(L.S.src.importRecon.state).toBe('na');
      expect(L.S.src.importRecon.note).toContain('issues.importRecon.notMeasured');
      expect(L.S.src.importRecon.note).toContain(`兜底-${code}`);
      expect(badge(L)).toBeNull();
    }
  });

  it('没有配置来源 ⇒ na，写「没有配置要核对的来源，没核」，不画 0；停用的配置不算', async () => {
    for (const profiles of [[], [{ id: 'p1', enabled: false }]]) {
      const L = loaderWith([], [run('MEASURED', { foundCount: 0 })], { '/import-recon/profiles': () => ok(profiles) });
      await L.load(ctx());
      expect(L.S.src.importRecon.state).toBe('na');
      expect(L.S.src.importRecon.note).toContain('issues.importRecon.noProfile');
      expect(badge(L)).toBeNull();
    }
  });

  it('还没有终态运行（没跑过 / 排队中 / 执行中）⇒ na，不画 0', async () => {
    for (const runs of [[], [run('PENDING')], [run('RUNNING')]]) {
      const L = loaderWith([], runs);
      await L.load(ctx());
      expect(L.S.src.importRecon.state).toBe('na');
      expect(L.S.src.importRecon.note).toContain('issues.importRecon.noRun');
      expect(badge(L)).toBeNull();
    }
  });

  it('没核成的那次没被后来的成功覆盖 ⇒ 不画 0；覆盖了才恢复', async () => {
    const failed = run('FAILED', { id: 'f', uploadIds: '[1,2]', notMeasured: nm(['FAILED', 1, []]) });
    const good = (uploadIds: string, extra = {}) => run('MEASURED', { id: 'g', foundCount: 0, uploadIds, ...extra });
    for (const hidden of [[good('[3]'), failed], [good('[2,3]'), failed], [good('[]', { dateFrom: '2026-10-01' }), failed],
      [run('NOT_MEASURED', { uploadIds: '[]' }), failed]]) {
      const L = loaderWith([], hidden);
      await L.load(ctx());
      expect(L.S.src.importRecon.state).toBe('na');
      expect(badge(L)).toBeNull();
    }
    for (const covered of [[good('[]'), failed], [good('[1,2,3]'), failed]]) {
      const L = loaderWith([], covered);
      await L.load(ctx());
      expect(L.S.src.importRecon.state).toBe('ok');
      expect(badge(L)).toBe(0);
    }
    // 先成功、后失败：失败在前（更新），不能被更早的成功盖住
    expect(reconCurrentRun([failed, good('[]')])).toMatchObject({ uncoveredFailure: true });
    const shown = loaderWith([], [good('[3]'), failed]);
    await shown.load(ctx());
    expect(shown.S.src.importRecon.note).toContain('issues.importRecon.uncoveredFailure');
  });

  it('传了一份不相干的文件（表头没配置）不会把已核好的结果变成没核', async () => {
    const unrelated = run('NOT_MEASURED', { id: 'u', uploadIds: '[9]', notMeasured: nm(['HEADER_UNMATCHED', 1, ['销售.xlsx']]) });
    const L = loaderWith([], [unrelated, run('MEASURED', { foundCount: 0 })]);
    await L.load(ctx());
    expect(L.S.src.importRecon.state).toBe('ok');
    const only = loaderWith([], [unrelated]);
    await only.load(ctx());
    expect(only.S.src.importRecon.state).toBe('na');
    expect(only.S.src.importRecon.note).toContain('销售.xlsx');
  });

  it('没核的原因只列最前 3 条，其余给条数；例子和个数都写出来', async () => {
    const L = loaderWith([], [run('PARTIAL', { foundCount: 0, notMeasured: nm(['TRUNCATED', 2, ['旧表.xlsx']],
      ['ONE_SIDED_DATE', 4, ['2026-10-14 a.xlsx']], ['ROW_BAD_DATE', 7, []], ['ROW_UNKNOWN_CODE', 9, ['x']], ['UNIT', 1, ['y']]) })]);
    await L.load(ctx());
    const note = L.S.src.importRecon.note;
    expect(note).toContain('issues.importRecon.measured');
    expect(note).toContain('兜底-TRUNCATED');
    expect(note).toContain('旧表.xlsx');
    expect(note).toContain('兜底-ROW_BAD_DATE');
    expect(note).not.toContain('ROW_UNKNOWN_CODE');
    expect(note).toContain('issues.importRecon.nmMore');
    expect(note).toMatch(/nmMore.*2/);
  });

  it('列表被截断时另读汇总，写出真正的总数', async () => {
    const many = Array.from({ length: 500 }, (_, i) => ({ ...diffRow, id: `d${i}` }));
    const L = loaderWith(many, [run('MEASURED')], { '/import-recon/summary': () => ok({ openCount: 812 }) });
    await L.load(ctx());
    expect(L.S.src.importRecon.note).toContain('issues.importRecon.listCapped');
    expect(L.S.src.importRecon.note).toContain('812');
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
