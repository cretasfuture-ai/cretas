import { describe, expect, it } from 'vitest';
import { addedVisibleChinese, checksSource } from '../../../scripts/check-hardcoded-chinese.mjs';

describe('new Chinese UI copy gate', () => {
  it('blocks added template, script popup, accessibility and dynamic display text', () => {
    const source = [
      '<template><div><button>新增记录</button><input placeholder="填写名称" />',
      '<div :aria-label="valid ? \'通过\' : \'驳回\'">{{ statusText }}</div></div></template>',
      '<script setup lang="ts">',
      'const statusText = computed(() => `状态：${row.status}`);',
      'ElMessage.warning(`未找到：${row.name}`);',
      'ElMessageBox.confirm("是否继续", "确认操作");',
      '</script>',
    ].join('\n');
    const issues = addedVisibleChinese('', source, 'web-admin/src/views/test.vue');
    expect(issues.map(issue => issue.text)).toEqual([
      '新增记录', '填写名称', '通过', '驳回', '未找到：', '是否继续', '确认操作', '状态：',
    ]);
    expect(issues.every(issue => issue.line > 0)).toBe(true);
  });

  it('passes historical text, translated copy, runtime names, data comparisons and logs', () => {
    const baseline = '<template><span>历史文案</span></template>';
    const source = [
      '<template><div><span>历史文案</span><span>{{ row.productName }}</span>',
      '<span>{{ row.status === "已完成" ? t("status.done") : row.name }}</span>',
      '<input :placeholder="t(\'common.search\')" /></div></template>',
      '<script setup lang="ts">',
      'console.debug("内部记录");',
      'const filters = { productName: "蓝莓酸奶" };',
      '</script>',
    ].join('\n');
    expect(addedVisibleChinese(baseline, source, 'web-admin/src/views/test.vue')).toEqual([]);
    expect(checksSource('web-admin/src/locales/zh-CN/example.json')).toBe(false);
    expect(checksSource('web-admin/src/views/__tests__/fixture.spec.ts')).toBe(false);
    expect(addedVisibleChinese(baseline, baseline.replace('</template>', '<span>历史文案</span></template>'), 'view.vue'))
      .toHaveLength(1);
  });

  it('blocks new labels in a status map displayed through a template lookup', () => {
    const baseline = `
      <template><span>{{ statusLabels[comparison.status] }}</span></template>
      <script setup lang="ts">
      const statusLabels = { NOT_COMPARABLE: '不可比较', OK: '已核验' } as const;
      </script>`;
    const source = baseline.replace("'不可比较'", "'当前记录暂不可比较'");
    expect(addedVisibleChinese(baseline, source, 'status.vue').map(issue => issue.text))
      .toEqual(['当前记录暂不可比较']);
  });

  it('blocks visible Vue h children while preserving existing render copy and runtime data', () => {
    const baseline = `
      import { h, h as vnode } from 'vue';
      const attributes = { id: '内部属性' };
      export const render = () => h('div', [h('span', '历史提示')]);
    `;
    const source = baseline.replace("h('span', '历史提示')", `
      h('span', '历史提示'),
      h('span', '保存成功'),
      vnode('span', { id: '内部标记' }, ['已保存']),
      h('span', row.productName),
      h('span', attributes),
      h('span', { id: '内部编号' })
    `);
    expect(addedVisibleChinese(baseline, source, 'render.ts').map(issue => issue.text))
      .toEqual(['保存成功', '已保存']);
  });

  it('ignores selector keys, unused map entries, and runtime member lookups', () => {
    const source = `
      <template><div>{{ statusLabels['已审'] }} {{ row.productName }} {{ row['业务名'] }}</div></template>
      <script setup lang="ts">
      const statusLabels = { '已审': 'Reviewed', '待审': '未显示的标签' } satisfies Record<string, string>;
      const row = await loadProduct();
      </script>`;
    expect(addedVisibleChinese('', source, 'status.vue')).toEqual([]);
  });
});
