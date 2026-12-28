// Matches upstream_errata.csv rows to a place, year, and measure without cross-flagging unrelated metrics.
// Pure browser-safe module (zero Node, I/O, or network imports) shared by server and static build engines.

export const MEASURE_ERRATA_PATTERNS: Readonly<Record<string, RegExp>> = {
  mail_rejection_rate: /\bmail_(?:trans|ret|rej|cure|\*)|\bturnout_mail\b/i,
  mail_return_rate: /\bmail_(?:trans|ret|rej|\*)|\bturnout_mail\b/i,
  purge_rate: /\b(?:regist_(?:tot\b|actv\b|\*)|remov_|reg_(?:tot\b|valid\b|rej\b|\*))/i,
  nonvoting_removal_rate: /\b(?:regist_(?:tot\b|actv\b|\*)|remov_(?:novote\b|tot\b|\*))/i,
  provisional_rejection_per_1k: /\b(?:prov_|turnout_(?:tot\b|\*))/i,
  provisional_share_rejected: /\bprov_/i,
  uocava_rejection_rate: /\b(?:uocava\b|trans_(?:tot\b|\*)|retrn_|count_(?:tot\b|\*)|rej_)/i,
  uocava_return_rate: /\b(?:uocava\b|trans_|retrn_)/i,
  turnout_rate: /\b(?:turnout_(?:tot\b|\*)|regist_(?:tot\b|\*)|cvap\b)/i,
  turnout_of_registered: /\b(?:turnout_(?:tot\b|\*)|regist_(?:tot\b|\*))/i,
  voters_per_pollworker: /\b(?:turnout_(?:tot\b|ed\b|ev\b|\*)|pollworker\b|pworker_|pollplace_)/i,
  voters_per_polling_place: /\b(?:turnout_(?:ed\b|tot\b|\*)|pollplace_)/i,
  dropboxes_per_100k: /\b(?:dropbox_|regist_(?:actv\b|\*))/i,
  no_president_vote_rate: /\b(?:residual_vote_|total_pres_votes\b|other_votes\b)/i,
  wait_minutes: /\bspae_/i,
  spending_per_voter: /\b(?:cycle4_total_spend|alfin_|regist_(?:actv\b|\*))/i,
  disability_turnout_gap: /\b(?:cps_raked|disability_turnout)/i,
  reporting_score:
    /\b(?:regist_|reg_|regtot_|regnew_|regdup_|regrej_|regupd_|sdr_|confnotc_|confrsn_|remov_|turnout_|mail_|prov_|provrsn_|pollplace_|precinct_|pworker_|dropbox_|trans_|retrn_|count_|rej_|fpca_|fwab_|uocv_|drenovvpat_|drevvpat_|bmd_|scanner_|epb_|vrs_|punchcard_|eavs)/i,
};

function yearMatches(yearsStr: string, targetYear: number): boolean {
  const tokens = yearsStr.split(/[;,\s]+/).filter(Boolean);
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
 * Determines whether an upstream errata row applies to a specific state/county, year,
 * and optional measure without over-flagging unrelated counties or unrelated measures.
 */
export function erratumMatchesPlace(
  erratum: Record<string, string>,
  target: { stateAbbr: string; fips?: string | null; year?: number; measureKey?: string },
): boolean {
  const errState = (erratum.state_abbr ?? '').trim().toUpperCase();
  if (!errState || errState !== target.stateAbbr.trim().toUpperCase()) return false;

  if (target.year !== undefined) {
    const yearsStr = (erratum.years ?? '').trim();
    if (yearsStr && !yearMatches(yearsStr, target.year)) return false;
  }

  if (target.measureKey) {
    const pattern = MEASURE_ERRATA_PATTERNS[target.measureKey];
    if (pattern) {
      const cols = (erratum.affected_columns ?? '').trim();
      const summary = (erratum.evidence_summary ?? '').trim();
      // Prefer structured affected_columns when present so passing mentions of healthy
      // comparison columns in evidence_summary do not cross-flag unrelated measures.
      const haystack = cols || summary;
      // UOCAVA errata that mention mail_trans_tot/retrn_tot/rej_tot without mail_ret/mail_rej/mail_*
      // should not match domestic mail measures; whole-row mail_* copies stay matched.
      if (
        (target.measureKey === 'mail_rejection_rate' || target.measureKey === 'mail_return_rate') &&
        /\buocava\b/i.test(summary) &&
        !/\bmail_(?:ret|rej|\*)/i.test(haystack)
      ) {
        return false;
      }
      if (!pattern.test(haystack)) return false;
    }
  }

  // An error at named offices is only about their counties. One without any is about the whole state.
  if (target.fips && erratum.scope !== 'statewide' && erratum.places?.trim()) {
    const county = target.fips.padStart(5, '0');
    return erratum.places.split(';').some((office) => office.trim().startsWith(county));
  }

  return true;
}
