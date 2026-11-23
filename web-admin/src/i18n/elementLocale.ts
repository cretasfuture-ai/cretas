import { computed } from 'vue';
import type zhCn from 'element-plus/es/locale/lang/zh-cn';
import { effectiveLocale } from './preferences';
import { localeChain } from './localeRegistry';

const packs = import.meta.glob<typeof zhCn>('../../node_modules/element-plus/es/locale/lang/*.mjs', {
  eager: true, import: 'default',
});
export const elementLocale = computed(() => localeChain(effectiveLocale.value)
  .map(entry => packs[`../../node_modules/element-plus/es/locale/lang/${entry.element}.mjs`])
  .find(pack => pack !== undefined));
