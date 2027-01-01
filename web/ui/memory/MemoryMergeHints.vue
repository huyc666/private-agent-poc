<script setup lang="ts">
import { mergeSummary } from "./format.js";
import type { MergePair } from "./types.js";

const props = defineProps<{
  pairs: MergePair[];
}>();

const emit = defineEmits<{
  (event: "merge", keepId: number, dropIds: number[]): void;
}>();
</script>

<template>
  <div id="mergeHints">
    <template v-if="props.pairs.length">
      <h3>💡 合并建议（{{ props.pairs.length }} 对）</h3>
      <div v-for="pair in props.pairs" :key="pair.keep.id + '-' + pair.drop.id" class="merge-hint">
        <strong>建议合并：</strong>{{ mergeSummary(pair.keep.content) }} <span class="merge-drop">（替换 {{ mergeSummary(pair.drop.content) }}）</span>
        <button type="button" class="btn sm primary" @click="emit('merge', pair.keep.id, [pair.drop.id])">合并</button>
      </div>
    </template>
  </div>
</template>
