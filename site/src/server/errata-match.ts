// Matches upstream_errata.csv rows to a place, year, and measure without cross-flagging unrelated metrics.
// Pure browser-safe module (zero Node, I/O, or network imports) shared by server and static build engines.

export const MEASURE_ERRATA_PATTERNS: Readonly<Record<string, RegExp>> = {
  mail_rejection_rate: /\b(?:mail_(?:ret\b|rej(?:_|\b)|cure_|\*)|turnout_mail\b)/i,
  mail_return_rate: /\b(?:mail_(?:trans_tot\b|trans_\*|ret\b|\*)|turnout_mail\b)/i,
  purge_rate: /\b(?:regist_(?:tot\b|\*)|remov_)/i,
  nonvoting_removal_rate: /\b(?:regist_(?:tot\b|\*)|remov_(?:novote\b|tot\b|\*))/i,
  provisional_rejection_per_1k: /\b(?:prov_|turnout_(?:tot\b|\*))/i,
  provisional_share_rejected: /\bprov_/i,
  uocava_rejection_rate: /\b(?:uocava\b|retrn_|count_(?:tot\b|\*)|rej_|fwab_(?:rej_|rec_|count_))/i,
  uocava_return_rate: /\b(?:uocava\b|trans_|retrn_|fwab_(?:rec_|count_))/i,
  turnout_rate: /\b(?:(?:eavs_)?turnout_(?:tot\b|\*)|(?:eavs_)?cvap(?:_est)?\b|uf_vep|uf_total_ballots_counted\b)/i,
  turnout_of_registered: /\b(?:turnout_(?:tot\b|\*)|regist_(?:tot\b|\*))/i,
  voters_per_pollworker: /\b(?:turnout_(?:tot\b|ed\b|ev\b|\*)|pollworker\b|pworker_|pollplace_(?:ed_|tot\b|\*))/i,
  voters_per_polling_place: /\b(?:turnout_(?:ed\b|tot\b|\*)|pollplace_(?:ed_|tot\b|\*))/i,
  dropboxes_per_100k: /\b(?:dropbox_|regist_(?:actv\b|\*))/i,
  no_president_vote_rate:
    /\b(?:medsl_pres_residual_vote(?:s\b|_rate\b)|residual_vote_|medsl_pres_total_votes\b|total_pres_votes\b|other_votes\b)/i,
  wait_minutes: /\bspae_/i,
  spending_per_voter: /\b(?:cycle4_total_spend|alfin_|regist_(?:actv\b|\*))/i,
  disability_turnout_gap: /\b(?:cps_raked|disability_turnout)/i,
  reporting_score:
    /\b(?:regist_|reg_|regtot_|regnew_|regdup_|regrej_|regupd_|sdr_|confnotc_|confrsn_|remov_|turnout_|mail_|prov_|provrsn_|pollplace_|precinct_|pworker_|dropbox_|trans_|retrn_|count_|rej_|fpca_|fwab_|uocv_|drenovvpat_|drevvpat_|bmd_|scanner_|epb_|vrs_|punchcard_|eavs)/i,
};

/** Whether an entry in a list of columns means this one. An entry is one column, or the start of several with a star after it. */
export const covers = (pattern: string, column: string): boolean => (pattern.endsWith('*') ? column.startsWith(pattern.slice(0, -1)) : pattern === column);

/**
 * Whether an `upstream_errata.csv` row represents a reporting error or data issue rather than
 * a non-error form pre-fill (`marks` containing `filled_in`, where the survey's own form filled
 * in "not available" because another office reports those numbers).
 */
export function isDataError(erratum: { readonly marks?: string | null }): boolean {
  const marks = (erratum.marks ?? '').split(';').map((m) => m.trim().toLowerCase());
  return !marks.includes('filled_in');
}

function yearMatches(yearsStr: string, targetYear: number): boolean {
  const normalized = yearsStr.replace(/(\d{4})\s*[-–—]\s*(\d{4})/g, '$1-$2');
  const tokens = normalized.split(/[;,\s]+/).filter(Boolean);
  if (tokens.length === 0) return true;
  const targetStr = String(targetYear);
  return tokens.some((token) => {
    const range = /^(\d{4})-(\d{4})$/.exec(token);
    if (range) {
      const start = Number(range[1]);
      const end = Number(range[2]);
      return targetYear >= Math.min(start, end) && targetYear <= Math.max(start, end);
    }
    return token === targetStr;
  });
}

/**
 * Municipal election boards whose 10-digit EAVS FIPSCode uses a Census place code
 * rather than a 5-digit county FIPS prefix, mapped to their containing county FIPS.
 */
const NON_COUNTY_PREFIX_BOARD_COUNTY: Readonly<Record<string, string>> = {
  '1765000000': '17201', // Rockford City -> Winnebago County, IL
  '1728326000': '17095', // Galesburg City -> Knox County, IL
  '1714000000': '17031', // Chicago City -> Cook County, IL
  '1706613000': '17113', // Bloomington City -> McLean County, IL
  '1718563000': '17183', // Danville City -> Vermilion County, IL
  '1722255000': '17163', // East St. Louis City -> St. Clair County, IL
  '1759000000': '17143', // Peoria City -> Peoria County, IL
  '1703012000': '17089', // Aurora City -> Kane County, IL
  '2938000000': '29095', // Kansas City -> Jackson County, MO
};

/**
 * Determines whether an upstream errata row applies to a specific state/county, year,
 * and optional measure without over-flagging unrelated counties or unrelated measures.
 */
export function erratumMatchesPlace(
  erratum: Readonly<Record<string, string>>,
  target: { stateAbbr: string; fips?: string | null; year?: number; measureKey?: string },
): boolean {
  const errState = (erratum.state_abbr ?? '').trim().toUpperCase();
  if (!errState || errState !== target.stateAbbr.trim().toUpperCase()) return false;

  if (target.year !== undefined) {
    const yearsStr = (erratum.years ?? '').trim();
    if (yearsStr && !yearMatches(yearsStr, target.year)) return false;
  }

  if (target.measureKey) {
    if (!Object.hasOwn(MEASURE_ERRATA_PATTERNS, target.measureKey)) {
      throw new Error(`Unknown measureKey for errata matching: "${target.measureKey}"`);
    }
    const pattern = MEASURE_ERRATA_PATTERNS[target.measureKey]!;
    const cols = (erratum.affected_columns ?? '').trim();
    const summary = (erratum.evidence_summary ?? '').trim();
    // Prefer structured affected_columns when present so passing mentions of healthy
    // comparison columns in evidence_summary do not cross-flag unrelated measures.
    const haystack = cols || summary;
    // UOCAVA errata may carry "uocava" in erratum_id (underscore-delimited) or summary
    // without touching domestic mail_ret/mail_rej/mail_*; keep whole-row mail_* copies
    // and non-UOCAVA mail_trans_tot rows (e.g. TX_2012_HARDIN_MAIL_BALLOTS_AS_OVERSEAS) matched.
    const isUocavaErratum =
      /\buocava\b/i.test(summary) || /(?:^|_)uocava(?:_|$)/i.test(erratum.erratum_id ?? '');
    if (
      (target.measureKey === 'mail_rejection_rate' || target.measureKey === 'mail_return_rate') &&
      isUocavaErratum &&
      !/\bmail_(?:ret\b|rej(?:_|\b)|\*)/i.test(haystack)
    ) {
      return false;
    }
    const isUocavaTurnoutOnly =
      (target.measureKey === 'uocava_rejection_rate' || target.measureKey === 'uocava_return_rate') &&
      /\bturnout_uocava\b/i.test(haystack) &&
      !/\bturnout_(?!uocava\b)(?:[a-z0-9_]+|\*)/i.test(haystack);
    if (!pattern.test(haystack) && !isUocavaTurnoutOnly) return false;
  }

  // Scope-aware county matching: only `statewide` (or empty scope with empty places) applies to
  // every county in the state. Unnamed `multi_jurisdiction` or `jurisdiction` errata never
  // over-flag individual counties, and non-county-prefix IL city boards bridge to their county.
  const rawFips = (target.fips ?? '').trim();
  const scope = (erratum.scope ?? '').trim().toLowerCase();
  if (rawFips && scope !== 'statewide') {
    const places = (erratum.places ?? '').trim();
    if (!places) {
      return scope === '';
    }
    const county = rawFips.padStart(5, '0');
    return places.split(';').some((office) => {
      const o = office.trim();
      if (!o) return false;
      const normOffice = /^\d{4}$/.test(o)
        ? o.padStart(5, '0')
        : /^\d{9}$/.test(o)
          ? o.padStart(10, '0')
          : o;
      const bridgedCounty = NON_COUNTY_PREFIX_BOARD_COUNTY[normOffice];
      if (bridgedCounty) return bridgedCounty === county;
      return normOffice.startsWith(county);
    });
  }

  return true;
}
