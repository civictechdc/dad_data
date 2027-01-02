// Why provisional ballots were rejected: every reason the federal survey asks about, and those an office wrote in itself.
// The answer tables keep only the total, so this reads the survey table.

import { cleanNumeric } from './analytics.js';
import { blankedNumbers } from './blanked-numbers.js';
import { is50StateOrDc, str, usableIn, type CoreStore, type CountyYearRecord } from './core-store.js';
import { officeCode } from './held-back.js';
import { addReasons, loadMailReasonRows, loadReasonRows, validFips, type MailReason, type MailReasonKind, type ReasonQuestions, type Row } from './mail-reasons.js';
import { isOfficeStatewide, officeRow, whyUnusable, type Office } from './offices.js';
import { loadCorrections } from './sources.js';
import { matchCode } from './town-corrections.js';

/** The survey's own list. Wording follows the 2024 questionnaire, E3b to E3j. */
export const PROVISIONAL_REASONS: MailReasonKind[] = [
  { key: 'not-registered', column: 'prov_rej_notreginstate', item: 'E3b', clause: 'were from people not registered in the state', label: 'Not registered in the state' },
  { key: 'elsewhere', column: 'prov_rej_wrongjuris', item: 'E3c', clause: 'were from voters registered elsewhere in the state', label: 'Registered elsewhere in the state' },
  { key: 'wrong-precinct', column: 'prov_rej_wrongprecinct', item: 'E3d', clause: 'were cast in the wrong precinct', label: 'Cast in the wrong precinct' },
  { key: 'no-id', column: 'prov_rej_id', item: 'E3e', clause: 'were from voters without sufficient ID', label: 'ID missing or not sufficient' },
  { key: 'incomplete', column: 'prov_rej_incomplete', item: 'E3f', clause: 'had an incomplete or unreadable envelope or ballot', label: 'Envelope or ballot incomplete or unreadable' },
  { key: 'missing-ballot', column: 'prov_rej_missballot', item: 'E3g', clause: 'were missing from the envelope', label: 'No ballot in the envelope' },
  { key: 'unsigned', column: 'prov_rej_nosign', item: 'E3h', clause: 'had no voter signature', label: 'No voter signature' },
  { key: 'mismatch', column: 'prov_rej_nomatchsign', item: 'E3i', clause: "had a signature that didn't match", label: 'Signature did not match' },
  { key: 'already-voted', column: 'prov_rej_alreadyvoted', item: 'E3j', clause: 'were from people who had already voted', label: 'Voter had already voted' },
];

const QUESTIONS: ReasonQuestions = {
  kinds: PROVISIONAL_REASONS,
  writeIns: [1, 2, 3, 4].map((i) => ({ count: `prov_rej_oth${i}`, text: `prov_rej_oth${i}_str` })),
  writeInItems: 'E3k–E3m',
};
const REASON_COUNTS = [...PROVISIONAL_REASONS.map((r) => r.column), ...QUESTIONS.writeIns.map((w) => w.count)];
const COLUMNS = ['Year', 'State_Abbr', 'eavs_row_id', 'FIPSCode', 'Jurisdiction_Name', 'county_fips', 'prov_rej', 'prov_rej_tot', ...REASON_COUNTS, ...QUESTIONS.writeIns.map((w) => w.text)];

export const loadProvisionalReasonRows = (year: number): Promise<Row[]> => loadReasonRows(year, COLUMNS, REASON_COUNTS);

/** Loads both mail and provisional rejection-reason rows for the newest election year in parallel. */
export async function loadAllReasonRows(year: number): Promise<{ mailReasonRows: Row[]; provisionalReasonRows: Row[] }> {
  const [mailReasonRows, provisionalReasonRows] = await Promise.all([loadMailReasonRows(year), loadProvisionalReasonRows(year)]);
  return { mailReasonRows, provisionalReasonRows };
}

export interface RejectedFor { year: number; rejected: number; reasons: MailReason[] }

export interface ProvisionalPlaceLookup {
  offices?: ReadonlyArray<Pick<Office, 'surveyRow' | 'countyFips' | 'statewide'>>;
  townCounties?: ReadonlyMap<string, string>;
}

/**
 * Resolves a survey row to its 5-digit county FIPS (folding multi-county municipalities like Wisconsin cities
 * into their primary county via the same `offices`/`townCounties` mapping used by `readOffices`), or to its
 * 2-letter state abbreviation ONLY for genuinely statewide rows (such as Alaska).
 */
function resolveProvisionalPlace(
  r: Row,
  year: number,
  bySurveyRow: ReadonlyMap<string, Pick<Office, 'countyFips' | 'statewide'>>,
  townCounties?: ReadonlyMap<string, string>,
): string {
  const stateAbbr = str(r.State_Abbr).toUpperCase();
  if (!stateAbbr) return '';
  if (r.eavs_row_id != null) {
    const office = bySurveyRow.get(officeRow(r));
    if (office) return office.countyFips ?? (office.statewide ? stateAbbr : '');
  }
  const inCounty = validFips(r.county_fips) || null;
  const code = officeCode(r.FIPSCode, inCounty ?? '');
  const townCounty = townCounties?.get(`${year}:${stateAbbr}:${matchCode(stateAbbr, str(r.Jurisdiction_Name), code)}`);
  const countyFips = townCounty ?? inCounty;
  if (countyFips) return countyFips;
  return isOfficeStatewide(stateAbbr, code, inCounty, townCounty !== undefined) ? stateAbbr : '';
}

/**
 * Each county's reasons, largest first, by its 5-digit code. Alaska reports as one office, so it is here by its letters. A place
 * is left out where its reasons don't add up to its rejected ballots (`prov_rej` / E1d), where `prov_rej_tot` (E3a) contradicts
 * `prov_rej`, or where the list of corrections leaves out any of these numbers.
 */
export function provisionalReasonsByPlace(
  rows: Row[],
  corrections = rows.length ? loadCorrections() : [],
  lookup: ProvisionalPlaceLookup = {},
): Map<string, RejectedFor> {
  const blanked = blankedNumbers(corrections, ['prov_rej', 'prov_rej_tot', ...REASON_COUNTS]);
  const bySurveyRow = new Map((lookup.offices ?? []).map((o) => [o.surveyRow, o]));
  const places = new Map<string, { year: number; rejected: number; reasons: Map<string, MailReason>; whole: boolean }>();
  for (const r of rows) {
    const year = cleanNumeric(r.Year);
    if (year === null) continue;
    const place = resolveProvisionalPlace(r, year, bySurveyRow, lookup.townCounties);
    if (!place) continue;
    const own = places.get(place) ?? { year, rejected: 0, reasons: new Map<string, MailReason>(), whole: true };
    places.set(place, own);
    const rej = cleanNumeric(r.prov_rej) ?? 0;
    const rejTot = cleanNumeric(r.prov_rej_tot);
    own.rejected += rej;
    own.whole &&=
      own.year === year &&
      (rejTot === null || rejTot === rej) &&
      !blanked.onRow(r).size &&
      !blanked.inTotal(year, place).size;
    addReasons(own.reasons, r, QUESTIONS);
  }
  return new Map(
    [...places].flatMap(([place, { year, rejected, reasons, whole }]) => {
      const given = [...reasons.values()].filter((r) => r.count > 0).sort((a, b) => b.count - a.count);
      const addsUp = rejected > 0 && given.reduce((sum, r) => sum + r.count, 0) === rejected;
      return whole && addsUp ? [[place, { year, rejected, reasons: given }] as const] : [];
    }),
  );
}

/**
 * Rule-3 county eligibility for provisional rejection reasons: requires usable provisional outcomes
 * (`provisional_share_rejected.value != null`, which already excludes held-back/inconsistent provisional
 * counts and impossible `prov_rej > prov_tot` filings) and no contradictory `provisional_rejection_per_1k`.
 */
export function isEligibleProvisionalReasonCounty(c: Pick<CountyYearRecord, 'rates' | 'provRej' | 'heldBack'>): boolean {
  if (c.provRej == null || c.provRej <= 0) return false;
  if (c.heldBack?.counts.includes('provisional')) return false;
  if (c.rates.provisional_share_rejected?.value == null) return false;
  if (c.rates.provisional_rejection_per_1k?.missing === 'mismatch') return false;
  return true;
}

/** Rule-3 eligibility for genuinely statewide offices (such as Alaska). */
function isEligibleStatewideProvisionalOffice(o: Office): boolean {
  if (whyUnusable(o, 'provisional_share_rejected', o.heldInState, o.rejected, o) !== null) return false;
  if (whyUnusable(o, 'provisional_rejection_per_1k', o.heldInState, o.rejected, o) === 'mismatch') return false;
  return (o.provisionalRejected ?? 0) > 0;
}

/** The county's own reasons, each as a share of its rejected ballots. Empty if ineligible under Rule 3 or for another total. */
export function provisionalReasons(store: CoreStore, c: CountyYearRecord): Array<MailReason & { share: number }> {
  if (!isEligibleProvisionalReasonCounty(c)) return [];
  const own = store.provisionalReasons.get(c.fips);
  if (!own || own.year !== c.year || own.rejected !== c.provRej) return [];
  return own.reasons.map((r) => ({ ...r, share: r.count / own.rejected }));
}

/** Every place whose reasons we can use, with its state, and the states where those are for less than half of the rejected ballots. */
export function rejectedForReasons(store: CoreStore, year: number): { places: RejectedFor[]; rejected: number; leftOut: string[] } {
  const byState = new Map<string, { rejected: number; places: RejectedFor[] }>();
  const add = (abbr: string, rejected: number, own: RejectedFor | undefined) => {
    if (!is50StateOrDc(store, abbr) || usableIn(store, abbr, year, 'provisional_share_rejected') === null) return;
    const state = byState.get(abbr) ?? { rejected: 0, places: [] };
    byState.set(abbr, state);
    state.rejected += rejected;
    if (own) state.places.push(own);
  };
  for (const c of store.countiesByYear.get(year) ?? []) {
    if (!isEligibleProvisionalReasonCounty(c)) continue;
    add(c.stateAbbr, c.provRej!, provisionalReasons(store, c).length ? store.provisionalReasons.get(c.fips) : undefined);
  }
  for (const abbr of store.statesByAbbr.keys()) {
    const stateOffices = usableIn(store, abbr, year, 'provisional_share_rejected');
    if (!stateOffices) continue;
    const statewideOffices = stateOffices.filter((o) => o.statewide && o.countyFips === null && isEligibleStatewideProvisionalOffice(o));
    if (statewideOffices.length === 0) continue;
    const rejected = statewideOffices.reduce((sum, o) => sum + (o.provisionalRejected ?? 0), 0);
    const own = store.provisionalReasons.get(abbr);
    add(abbr, rejected, own?.year === year && own.rejected === rejected ? own : undefined);
  }
  const covered = (places: RejectedFor[]) => places.reduce((sum, p) => sum + p.rejected, 0);
  return {
    places: [...byState.values()].flatMap((s) => s.places),
    rejected: [...byState.values()].reduce((sum, s) => sum + s.rejected, 0),
    leftOut: [...byState].filter(([, s]) => covered(s.places) < s.rejected / 2).map(([abbr]) => store.statesByAbbr.get(abbr)!.name).sort(),
  };
}
