<script setup lang="ts">
import type { Component } from 'vue';
import { provide, toRef } from 'vue';
import { breadcrumbSeparator } from './breadcrumbContext';
const props = defineProps<{ separator?: string; separatorIcon?: string | Component }>();
provide(breadcrumbSeparator, { text: toRef(props, 'separator', '/'), icon: toRef(props, 'separatorIcon') });
</script>
<template><nav aria-label="面包屑"><ol class="compat-breadcrumb flex flex-wrap items-center gap-2 text-sm"><slot /></ol></nav></template>
<style>
.compat-breadcrumb > li:last-child > .compat-crumb-separator { display: none; }
</style>
