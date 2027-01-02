/** Return an absolute, credential-free http(s) URL, or null when missing or unsafe. */
export function safeHttpUrl(raw: unknown): string | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!/^https?:\/\/[^/\\\s]/i.test(trimmed) || /[\\\s]/.test(trimmed)) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null;
    return parsed.username || parsed.password ? null : parsed.href;
  } catch {
    return null;
  }
}

export interface LawEventSource {
  name: string;
  url: string;
}

/** Normalize a rule change's source; omit when both name and validated http(s) URL are empty. */
export function lawEventSource(rawName: unknown, rawUrl: unknown): LawEventSource | undefined {
  const name = typeof rawName === 'string' ? rawName.trim() : '';
  const url = safeHttpUrl(rawUrl) ?? '';
  if (!name && !url) return undefined;
  return { name, url };
}
