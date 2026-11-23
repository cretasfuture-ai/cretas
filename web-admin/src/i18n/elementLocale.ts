import { computed } from 'vue';
import type { Language } from 'element-plus/es/locale';
import { effectiveLocale } from './preferences';
import { localeChain } from './localeRegistry';

const packs = import.meta.glob<Language>('../../node_modules/element-plus/es/locale/lang/*.mjs', {
  eager: true, import: 'default',
});
export const elementLocale = computed(() => localeChain(effectiveLocale.value)
  .map(entry => packs[`../../node_modules/element-plus/es/locale/lang/${entry.element}.mjs`])
  .find(pack => pack !== undefined));
