export interface FilterOption {
  value: string;
  label: string;
}

export const ENABLED_OPTIONS: FilterOption[] = [
  { value: "", label: "全部" },
  { value: "1", label: "启用" },
  { value: "0", label: "禁用" },
];

export const CATEGORY_OPTIONS: FilterOption[] = [
  { value: "", label: "全部" },
  { value: "preference", label: "偏好" },
  { value: "fact", label: "事实" },
  { value: "project", label: "项目" },
  { value: "context", label: "上下文" },
];

export function truncateContent(content: string): string {
  return content.length > 50 ? `${content.substring(0, 50)}…` : content;
}

export function mergeSummary(content: string): string {
  return `${content.substring(0, 40)}…`;
}

export function statusLabel(enabled: boolean | number | undefined): string {
  return enabled ? "启用" : "禁用";
}

export function statusClass(enabled: boolean | number | undefined): string {
  return enabled ? "pill ok" : "pill";
}

export function formatTime(value: number | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value * 1000);
  const pad = (part: number) => String(part).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}
