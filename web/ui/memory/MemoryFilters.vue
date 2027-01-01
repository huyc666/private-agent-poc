<script setup lang="ts">
import { CATEGORY_OPTIONS, ENABLED_OPTIONS } from "./format.js";

const props = defineProps<{
  enabled: string;
  category: string;
}>();

const emit = defineEmits<{
  (event: "update:enabled", value: string): void;
  (event: "update:category", value: string): void;
  (event: "query"): void;
  (event: "create"): void;
}>();

function onEnabled(event: Event): void {
  emit("update:enabled", (event.target as HTMLSelectElement).value);
}

function onCategory(event: Event): void {
  emit("update:category", (event.target as HTMLSelectElement).value);
}
</script>

<template>
  <div class="audit-filters">
    <div class="af">
      <label>启用状态</label>
      <select id="memFilterEnabled" :value="props.enabled" @change="onEnabled">
        <option v-for="option in ENABLED_OPTIONS" :key="option.value" :value="option.value">{{ option.label }}</option>
      </select>
    </div>
    <div class="af">
      <label>类别</label>
      <select id="memFilterCategory" :value="props.category" @change="onCategory">
        <option v-for="option in CATEGORY_OPTIONS" :key="option.value" :value="option.value">{{ option.label }}</option>
      </select>
    </div>
    <button type="button" class="btn" @click="emit('query')">查询</button>
    <button type="button" class="btn primary" @click="emit('create')">新建记忆</button>
  </div>
</template>
