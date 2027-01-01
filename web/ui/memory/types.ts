export interface MemoryRow {
  id: number;
  user_id: string;
  content: string;
  category: string;
  created?: number;
  updated?: number;
  expires_at?: number | null;
  enabled?: boolean | number;
}

export interface MergePair {
  keep: MemoryRow;
  drop: MemoryRow;
}

export interface ApiInit {
  method?: string;
  body?: string;
  headers?: Record<string, string>;
}

export interface ApiResult<T> {
  ok: boolean;
  status: number;
  data: T | null;
}

export interface MemoryHost {
  api<T = unknown>(path: string, init?: ApiInit): Promise<ApiResult<T>>;
  toast(message: string): void;
  onUnauthorized(): void;
}

export interface MemoryFilters {
  enabled: string;
  category: string;
}
