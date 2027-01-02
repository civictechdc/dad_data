/**
 * How common voting machines with no paper record are, and who uses them. Pure functions, shared by the finding and the
 * pages so that they agree. Entry points: paperlessSeries, isPaperlessForAll, paperlessAuditCsv.
 */
import { cleanNumeric, str, toCsv } from './analytics.js';
import type { CoreStore, DreAuditRow } from './core-store.js';
import type { TimeSeriesPoint } from './types.js';

/**
 * Whether everyone who votes in person there uses a machine with no paper record, by Verified Voting's way of marking
 * ballots. An office can also have such a machine for voters with a disability only, next to paper ballots or machines
 * that print one.
 */
export const isPaperlessForAll = (office: Record<string, unknown>): boolean =>
  /^DREs\s+without\s+VVPAT\s+for\s+all\s+voters$/i.test(str(office.verifier_ed_marking_method));

const AUDIT_CSV_HEADERS = [
  'state_abbr',
  'state_name',
  'comparable_jurisdictions',
  'eavs_paperless_dre_count',
  'verifier_standalone_paperless_dre_count',
  'verifier_hybrid_paperless_dre_count',
  'agree_paperless_dre',
  'eavs_only_paperless_dre',
  'verifier_only_paperless_dre',
  'eavs_missing',
  'discrepancy_count',
  'overall_agreement_pct',
  'verifier_paperless_for_all_voters',
];

/** Exports the state-level paperless DRE audit reconciliation table as CSV, sorted by discrepancy_count descending. */
export function paperlessAuditCsv(dre: { allRows: readonly DreAuditRow[] }): string {
  const rows = dre.allRows
    .map((r) => [
      r.stateAbbr,
      r.stateName,
      r.comparableJurisdictions,
      r.eavsPaperless,
      r.verifiedStandalone,
      r.verifiedHybrid,
      r.agreePaperless,
      r.eavsOnly,
      r.verifierOnly,
      r.eavsMissing,
      r.discrepancyCount,
      r.agreementPct,
      r.forAllVoters,
    ])
    .sort((a, b) => Number(b[10] ?? 0) - Number(a[10] ?? 0));
  return toCsv(AUDIT_CSV_HEADERS, rows);
}

/** The share of election offices that reported such machines each year, in the 50 states and D.C. A state that left the question blank is in neither count. */
export function paperlessSeries(store: Pick<CoreStore, 'statesByAbbr' | 'mart5ByStateYear'>, years: readonly number[]): TimeSeriesPoint[] {
  return years.map((year) => {
    let using = 0;
    let all = 0;
    for (const st of store.statesByAbbr.values()) {
      if (st.isTerritory) continue;
      const row = store.mart5ByStateYear.get(`${year}:${st.abbr}`);
      const p = cleanNumeric(row?.eavs_paperless_dre_jurisdictions);
      const t = cleanNumeric(row?.eavs_jurisdiction_count);
      if (p !== null && t !== null && t > 0) {
        using += p;
        all += t;
      }
    }
    return { year, value: all > 0 ? using / all : null, peerMedian: null, peerP25: null, peerP75: null, numerator: using, denominator: all };
  });
}
