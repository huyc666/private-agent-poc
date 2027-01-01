import type {
  ApiResult,
  MemoryFilters,
  MemoryHost,
  MemoryRow,
  MergePair,
} from "./types.js";

export function memoriesPath(filters: MemoryFilters): string {
  const params: string[] = [];
  if (filters.enabled) params.push(`enabled=${encodeURIComponent(filters.enabled)}`);
  if (filters.category) params.push(`category=${encodeURIComponent(filters.category)}`);
  return params.length ? `/api/memories?${params.join("&")}` : "/api/memories";
}

export function listMemories(
  host: MemoryHost,
  filters: MemoryFilters,
): Promise<ApiResult<MemoryRow[]>> {
  return host.api<MemoryRow[]>(memoriesPath(filters));
}

export function createMemory(
  host: MemoryHost,
  content: string,
  category: string,
): Promise<ApiResult<unknown>> {
  return host.api("/api/memories", {
    method: "POST",
    body: JSON.stringify({ content, category }),
  });
}

export function updateMemory(
  host: MemoryHost,
  id: number | string,
  content: string,
): Promise<ApiResult<unknown>> {
  return host.api(`/api/memories/${encodeURIComponent(String(id))}`, {
    method: "PATCH",
    body: JSON.stringify({ content }),
  });
}

export function deleteMemory(
  host: MemoryHost,
  id: number | string,
): Promise<ApiResult<unknown>> {
  return host.api(`/api/memories/${encodeURIComponent(String(id))}`, {
    method: "DELETE",
  });
}

export function similarMemories(host: MemoryHost): Promise<ApiResult<MergePair[]>> {
  return host.api<MergePair[]>("/api/memories/similar");
}

export function mergeMemories(
  host: MemoryHost,
  keepId: number | string,
  dropIds: Array<number | string>,
): Promise<ApiResult<unknown>> {
  return host.api("/api/memories/merge", {
    method: "POST",
    body: JSON.stringify({ keep_id: keepId, merge_from_ids: dropIds }),
  });
}
