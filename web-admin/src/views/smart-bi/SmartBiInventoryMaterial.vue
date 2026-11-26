<script setup lang="ts">
import { defineAsyncComponent, nextTick, watch } from 'vue';
import { useRoute } from 'vue-router';
import FixedBiSourcePage from './FixedBiSourcePage.vue';
import { useSmartBiSections } from './useSmartBiSections';

const Supply = defineAsyncComponent(() => import('@/views/analytics/SupplyChainOverview.vue'));
const Price = defineAsyncComponent(() => import('@/views/warehouse/MaterialPriceTrendView.vue'));
const route = useRoute();
const canSee = useSmartBiSections();
watch(() => route.query.section, async (section) => {
  if (section !== 'inventory' && section !== 'material-price') return;
  await nextTick();
  document.getElementById(section)?.scrollIntoView({ block: 'start' });
}, { immediate: true, flush: 'post' });
</script>

<template>
  <div>
    <h1>进销存与物料</h1>
    <section v-if="canSee('inventory')" id="inventory">
      <FixedBiSourcePage page="supply"><Supply /></FixedBiSourcePage>
    </section>
    <section v-if="canSee('material-price')" id="material-price">
      <FixedBiSourcePage page="price"><Price /></FixedBiSourcePage>
    </section>
  </div>
</template>
