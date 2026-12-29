// Browser-safe evidence shared by the county drawer, Markdown and CSV downloads.
import { INCONSISTENT, quoteOf, UNUSUAL } from '../inconsistent.js';
import type { ChangedNumbers, InconsistentNumbers, UnusualNumbers } from './types.js';

export const ERRATA_PATH = '/how-we-know#errata';
export const INTEGRITY_HEADING = 'Data integrity notices';
export const NO_NOTICES = 'No notices are recorded for this county and year.';

export interface CountyFiling {
  readonly inconsistent?: InconsistentNumbers | null;
  readonly unusual?: UnusualNumbers | null;
  readonly changed?: ChangedNumbers | null;
}

export interface IntegrityNotice {
  readonly label: string;
  readonly details: string[];
  readonly path: string;
}

/** Keep the publisher and evidence. Internal file references belong in the public error log. */
export function publicEvidence(text: string): string {
  return text
    .replace(/\b(?:[\w.-]+\/)*[\w.-]+\.py\b|\b(?:eavs_clc|eavs|companions|medsl)(?:\.\w+)+\b/gi, 'our data checks')
    .replace(/\beavs_clc\b/g, 'the survey tables')
    .replace(/\b(?:answers\/assets\/|sources\/)?(?:upstream_errata|corrections|table_corrections|survey_lists)\.csv\b/gi, 'the reporting error log')
    .replace(/\bwording\.json\b/gi, 'the data notes');
}

export function integrityNotices(filing: CountyFiling): IntegrityNotice[] {
  const notices: IntegrityNotice[] = [];
  function add(label: string, data: InconsistentNumbers | UnusualNumbers | ChangedNumbers | null | undefined, path: string) {
    if (!data) return;
    const details = [
      data.note,
      ...data.numbers.map((n) => [
        `${n.label} as filed: ${n.filed}`,
        ...n.others.map((o) => `${o.label}: ${o.value}`),
        ...(n.years ?? []).map((y) => `${y.year}: ${y.value}`),
      ].join(' · ')),
      ...data.reasons,
      ...('answers' in data && data.answers ? [data.answers] : []),
      ...('comments' in data && data.comments ? data.comments.map(quoteOf) : []),
      ...('towns' in data && data.towns ? data.towns.map((t) => t.name) : []),
      ...('places' in data ? data.places.map((p) => 'numbers' in p ? `${p.name}: ${p.numbers}` : p.name) : []),
      ...data.files.map((f) => [f.name, f.url, ...f.rows].filter(Boolean).join(' · ')),
    ];
    notices.push({ label, details: details.filter(Boolean).map(publicEvidence), path });
  }
  add(INCONSISTENT, filing.inconsistent, '/data/survey-inconsistent-numbers');
  add(UNUSUAL, filing.unusual, '/data/survey-unusual-numbers');
  add('Changed', filing.changed, ERRATA_PATH);
  return notices;
}
