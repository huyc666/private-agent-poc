<script setup lang="ts">
import { formatTime, statusClass, statusLabel, truncateContent } from "./format.js";
import type { MemoryRow } from "./types.js";

const props = defineProps<{
  rows: MemoryRow[];
}>();

const emit = defineEmits<{
  (event: "edit", id: number): void;
  (event: "remove", id: number): void;
}>();
</script>

<template>
  <div class="table-wrap" tabindex="0" aria-label="记忆列表，可横向滚动">
    <table>
      <thead>
        <tr>
          <th>ID</th><th>用户</th><th>类别</th><th>内容</th><th>更新时间</th><th>状态</th><th>操作</th>
        </tr>
      </thead>
      <tbody id="memoryRows">
        <tr v-for="row in props.rows" :key="row.id">
          <td>{{ row.id }}</td>
          <td>{{ row.user_id }}</td>
          <td>{{ row.category }}</td>
          <td class="detail-cell" :title="row.content">{{ truncateContent(row.content) }}</td>
          <td class="nowrap">{{ formatTime(row.updated) }}</td>
          <td><span :class="statusClass(row.enabled)">{{ statusLabel(row.enabled) }}</span></td>
          <td>
            <div class="ops">
              <button type="button" class="btn sm" :data-mem-edit="row.id" @click="emit('edit', row.id)">编辑</button>
              <button type="button" class="btn sm danger-text" :data-mem-del="row.id" @click="emit('remove', row.id)">删除</button>
            </div>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
