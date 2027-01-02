// Reads the settings in an address. Used for every address under /api, on the server and in the browser.

export const text = (q: URLSearchParams, key: string): string | undefined => q.get(key)?.trim() || undefined;

export const flag = (q: URLSearchParams, key: string): boolean => ['1', 'true', 'yes'].includes(q.get(key) ?? '');

export function int(q: URLSearchParams, key: string): number | undefined {
  const n = Number.parseInt(q.get(key) ?? '', 10);
  return Number.isFinite(n) ? n : undefined;
}
