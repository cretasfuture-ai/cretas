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
});
