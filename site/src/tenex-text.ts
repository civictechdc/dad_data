// Extract plain dashboard labels in linear time using only Web-compatible string operations.
function decodeHtmlEntities(raw: string): string {
  return raw
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/&#(\d+);/g, (_m, dec: string) => {
      const code = Number.parseInt(dec, 10);
      return Number.isFinite(code) && code >= 32 && code <= 0x10ffff
        ? String.fromCodePoint(code)
        : " ";
    })
    .replace(/&#x([0-9a-f]+);/gi, (_m, hex: string) => {
      const code = Number.parseInt(hex, 16);
      return Number.isFinite(code) && code >= 32 && code <= 0x10ffff
        ? String.fromCodePoint(code)
        : " ";
    });
}

// A '>' inside a quoted attribute does not end the tag. Discard an unfinished tag's tail.
function afterTag(input: string, offset: number): number {
  let quote = "";
  for (let i = offset; i < input.length; i++) {
    const ch = input[i]!;
    if (quote) {
      if (ch === quote) quote = "";
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === ">") {
      return i + 1;
    }
  }
  return input.length;
}

function stripHtmlTagsLinear(input: string): string {
  const parts: string[] = [];
  const blockStart = /<(script|style)(?=[\s/>]|$)/iy;
  let cursor = 0;
  while (cursor < input.length) {
    const start = input.indexOf("<", cursor);
    if (start === -1) {
      parts.push(input.slice(cursor));
      break;
    }
    parts.push(input.slice(cursor, start));
    if (!/[a-z!/?]/i.test(input[start + 1] ?? "")) {
      // Literal wait comparisons such as "<5", "< 15" and "<= 10".
      parts.push("<");
      cursor = start + 1;
      continue;
    }
    parts.push(" ");
    if (input.startsWith("<!--", start)) {
      const end = input.indexOf("-->", start + 4);
      if (end === -1) break;
      cursor = end + 3;
      continue;
    }
    cursor = afterTag(input, start + 1);
    blockStart.lastIndex = start;
    const block = blockStart.exec(input);
    if (block) {
      const close =
        block[1]!.toLowerCase() === "script" ? /<\/script(?=[\s/>])/gi : /<\/style(?=[\s/>])/gi;
      close.lastIndex = cursor;
      if (!close.test(input)) break;
      cursor = afterTag(input, close.lastIndex);
    }
  }
  return parts.join("");
}

// Match only the last local-part character before @. We drop the whole token, so
// searching for a variable-length prefix would just rescan long non-email strings.
function stripFullContacts(text: string): string {
  return text
    .replace(/\S+/g, (token) =>
      /mailto:|https?:\/\/|[^\s@]@[^\s@]+\.[a-z]{2,}/i.test(token) ? " " : token,
    )
    .replace(
      /(?<!\d)(?:\+?1[-.\s]\s*)?(?:\(\d{3}\)[-.]?|\d{3}[-.\s])\s*\d{3}[-.\s]\s*\d{4}\b/g,
      " ",
    );
}

// A seven-digit local number in a label can be a legitimate site code in an ID.
export function isPublicSiteId(value: string): boolean {
  return stripFullContacts(value) === value;
}

export function stripContactDetails(text: string): string {
  return stripFullContacts(text).replace(/\b\d{3}[-.]\d{4}\b/g, " ");
}

export function sanitizeTelemetryText(text: string, maxLen: number): string | null {
  const scrubbed = stripContactDetails(text).replace(/\s+/g, " ").trim();
  return scrubbed.slice(0, maxLen) || null;
}

export function sanitizeTenexText(raw: string, maxLen: number): string | null {
  // Keep encoded quotes and angle brackets inert inside attributes, then strip encoded markup.
  const text = stripHtmlTagsLinear(decodeHtmlEntities(stripHtmlTagsLinear(raw)));
  return sanitizeTelemetryText(text, maxLen);
}
