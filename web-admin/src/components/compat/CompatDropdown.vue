<script setup lang="ts" generic="Command = unknown">
import { ref, type VNode } from 'vue';
import { CompatDropdownMenu, CompatDropdownItem, CompatSlot } from './declarations';
import { slotNodes } from './vnode';
import { floatingPosition } from './nuxtValues';
const props = defineProps<{ trigger?: 'hover' | 'click' | 'contextmenu'; placement?: string; teleported?: boolean; disabled?: boolean }>();
const emit = defineEmits<{ command: [value: Command]; 'visible-change': [open: boolean] }>();
const slots = defineSlots<{ default?: () => VNode[]; dropdown?: () => VNode[] }>();
const open = ref(false);
function update(next: boolean) {
  if (props.disabled || next === open.value) return;
  open.value = next;
  emit('visible-change', next);
}
function items() {
  const menu = slotNodes(slots.dropdown?.() ?? []).find(node => node.type === CompatDropdownMenu);
  const children = menu?.children;
  const content = children && typeof children === 'object' && !Array.isArray(children) ? children.default : undefined;
  const groups: { node: ReturnType<typeof slotNodes>[number]; disabled: boolean; onSelect: () => void }[][] = [];
  for (const node of slotNodes(typeof content === 'function' ? content() : []).filter(node => node.type === CompatDropdownItem)) {
    const item = {
      node, disabled: !!(node.props?.disabled || node.props?.disabled === ''),
      onSelect: () => emit('command', node.props?.command as Command),
    };
    if (!groups.length || node.props?.divided || node.props?.divided === '') groups.push([]);
    groups.at(-1)?.push(item);
  }
  return groups;
}
</script>

<template>
  <UDropdownMenu :items="items()" :open="open && !disabled" :disabled="disabled" :portal="teleported ?? true"
    :content="floatingPosition(placement ?? 'bottom')" @update:open="update">
    <span class="inline-flex" @mouseenter="(trigger ?? 'hover') === 'hover' && update(true)"
      @contextmenu="trigger === 'contextmenu' && ($event.preventDefault(), update(true))"><slot /></span>
    <template #item-label="{ item }"><CompatSlot :node="item.node" /></template>
  </UDropdownMenu>
</template>
