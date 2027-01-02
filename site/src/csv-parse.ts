/** Minimal RFC-4180 CSV parser handling quoted fields and escaped double quotes. */
export function parseCsv(content: string): Array<Record<string, string>> {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let inQuotes = false;

  for (let i = 0; i < content.length; i++) {
    const ch = content[i]!;
    if (inQuotes) {
      if (ch === '"') {
        if (content[i + 1] === '"') {
          field += '"';
          i += 1;
        } else {
          inQuotes = false;
        }
      } else {
        field += ch;
      }
      continue;
    }

    if (ch === '"') {
      inQuotes = true;
    } else if (ch === ",") {
      row.push(field);
      field = "";
    } else if (ch === "\n") {
      row.push(field);
      rows.push(row);
      row = [];
      field = "";
    } else if (ch === "\r") {
      // ignore CR in CRLF
    } else {
      field += ch;
    }
  }

  if (field.length > 0 || row.length > 0) {
    row.push(field);
    rows.push(row);
  }

  const nonEmpty = rows.filter((r) => r.some((cell) => cell.length > 0));
  if (nonEmpty.length === 0) {
    return [];
  }

  const headers = nonEmpty[0]!.map((h) => h.trim());
  return nonEmpty.slice(1).map((cells) => {
    const record: Record<string, string> = {};
    for (let i = 0; i < headers.length; i++) {
      const header = headers[i]!;
      record[header] = cells[i] ?? "";
    }
    return record;
  });
}

/** Reads a list once per key, for the lists of 5 MB that several pages' answers ask for. Nobody may change the lines. */
export function keep(
  read: () => Array<Record<string, string>>,
  key?: () => unknown,
): () => ReadonlyArray<Readonly<Record<string, string>>> {
  const byKey = new Map<unknown, ReadonlyArray<Readonly<Record<string, string>>>>();
  return () => {
    const k = key ? key() : undefined;
    if (byKey.has(k)) return byKey.get(k)!;
    const lines = Object.freeze(read());
    byKey.set(k, lines);
    return lines;
  };
}

/**
 * Adds the marks in `answers/assets/until_release/`. Their numbers are right in the tables that main builds,
 * but still wrong in the live ones. An error that is still partly there has one line in each list: the older one counts.
 */
export function withRetiredMarks(
  lines: Array<Record<string, string>>,
  retired: Array<Record<string, string>>,
): Array<Record<string, string>> {
  const errata = new Set(retired.filter((r) => "evidence_summary" in r).map((r) => r.erratum_id));
  return [...lines.filter((line) => !errata.has(line.erratum_id)), ...retired];
}
