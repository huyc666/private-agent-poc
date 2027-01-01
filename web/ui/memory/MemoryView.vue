<script setup lang="ts">
import MemoryFilters from "./MemoryFilters.vue";
import MemoryMergeHints from "./MemoryMergeHints.vue";
import MemoryTable from "./MemoryTable.vue";
import type { MemoryStore } from "./state.js";

const props = defineProps<{
  store: MemoryStore;
}>();

function onQuery(): void {
  void props.store.load();
}

function onCreate(): void {
  void props.store.create();
}

function onEdit(id: number): void {
  void props.store.update(id);
}

function onRemove(id: number): void {
  void props.store.remove(id);
}

function onMerge(keepId: number, dropIds: number[]): void {
  void props.store.merge(keepId, dropIds);
}
</script>

<template>
  <MemoryFilters
    :enabled="props.store.filters.enabled"
    :category="props.store.filters.category"
    @update:enabled="props.store.filters.enabled = $event"
    @update:category="props.store.filters.category = $event"
    @query="onQuery"
    @create="onCreate"
  />
  <MemoryTable
    :rows="props.store.rows"
    @edit="onEdit"
    @remove="onRemove"
  />
  <MemoryMergeHints :pairs="props.store.mergePairs" @merge="onMerge" />
  <div class="foot-note">记忆按用户隔离：普通用户仅见本人；管理员见全量。对话中可说「记住…」显式写入。</div>
</template>
