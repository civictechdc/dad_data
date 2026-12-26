/**
 * The list of known reporting errors is written for the people who fix the tables, with column names
 * and row codes. This says the same in words, for the pages. The list itself stays as it is.
 */

/** What each survey column holds, as it reads in "registered voters: 8,995". */
const COLUMN_WORDS: Record<string, string> = {
  confnotc_tot: 'address checks mailed',
  count_tot: 'overseas and military ballots counted',
  eavs_regist_tot: 'registered voters',
  eavs_turnout_tot: 'ballots cast',
  mail_count: 'mail ballots counted',
  mail_rej_nomatchsign: 'mail ballots rejected because the signature did not match',
  mail_rej_novotersign: 'mail ballots rejected without a signature',
  mail_rej_oth1: 'mail ballots rejected for another reason',
  mail_rej_tot: 'mail ballots rejected',
  mail_rejection_rate: 'share of mail ballots rejected',
  mail_ret: 'mail ballots sent back',
  mail_ret_dropbox_tot: 'mail ballots left in drop boxes',
  mail_spoil: 'mail ballots spoiled',
  mail_trans_tot: 'mail ballots sent out',
  mail_undel: 'mail ballots that could not be delivered',
  pollplace_ed_tot: 'Election Day polling places',
  pollplace_ev_tot: 'early voting places',
  pollplace_tot: 'polling places',
  precinct_tot: 'precincts',
  prov_countfull: 'provisional ballots counted in full',
  prov_countpart: 'provisional ballots counted in part',
  prov_oth: 'provisional ballots with another outcome',
  prov_rej: 'provisional ballots rejected',
  prov_tot: 'provisional ballots cast',
  pworker_ed: 'poll workers on Election Day',
  pworker_tot: 'poll workers',
  pworker_under18: 'poll workers under 18',
  reg_prereg: 'sign-ups of people under 18',
  reg_rej: 'registration forms rejected',
  reg_tot: 'registration forms received',
  reg_valid: 'new valid registrations',
  regist_actv: 'active registered voters',
  regist_inctv: 'inactive registered voters',
  regist_tot: 'registered voters',
  rej_late_tot: 'overseas and military ballots rejected as late',
  rej_tot: 'overseas and military ballots rejected',
  remov_convic: 'voters removed after a conviction',
  remov_death: 'voters removed because they died',
  remov_moved: 'voters removed because they moved',
  remov_novote: 'voters removed for not voting',
  remov_oth1: 'voters removed for another reason',
  remov_tot: 'voters taken off the list',
  remov_voterreq: 'voters removed at their own request',
  retrn_tot: 'overseas and military ballots sent back',
  sdr_ed: 'people who registered on Election Day',
  sdr_tot: 'people who registered and voted the same day',
  total_pres_votes: 'votes for president',
  trans_tot: 'overseas and military ballots sent out',
  turnout_allmail: 'voters in an election by mail',
  turnout_ed: 'voters on Election Day',
  turnout_ev: 'early voters in person',
  turnout_mail: 'voters by mail',
  turnout_oth: 'voters who voted in another way',
  turnout_prov: 'voters with a provisional ballot',
  turnout_tot: 'ballots cast',
  turnout_uocava: 'military and overseas voters',
};

const COLUMN = new RegExp(`\\b(${Object.keys(COLUMN_WORDS).sort((a, b) => b.length - a.length).join('|')})\\b`, 'g');

/** Says so where a mark rests on our judgment and not on a contradiction. The list's column `basis` has which. */
export function withBasis(text: string, erratum: Record<string, string>): string {
  return text && erratum.basis === 'judgment' ? `${text} This is our judgment call: we can't prove that this number is the wrong one.` : text;
}

export function plainErratum(text: string): string {
  return text
    // "(2022|TX|4802700000: ..." and "Bexar 2012|TX|4802900000: ..." carry the row's code. The words around it name the place.
    .replace(/ \(\d{4}\|[A-Z]{2}\|\w+\)/g, '')
    .replace(/\(\d{4}\|[A-Z]{2}\|\w+: */g, '(')
    .replace(/ \d{4}\|[A-Z]{2}\|\w+/g, '')
    .replace(/,? (?:yielding|which would yield) [^.;]*(?:unguarded|fillna\(0\))/g, '')
    .replace(/ if unguarded/g, '')
    .replace(/, violating strict-binomial subset containment/g, '')
    .replace(/, leaving statewide regist_tot[^;]*(?=\.)/g, '')
    .replace(/, reducing turnout_rate_cvap_coverage_share[^;]*(?=\.)/g, ', so the state turnout rate would come out too low')
    .replace(/, producing matched statewide [^;]*(?=\.$)/g, '')
    .replace(/, producing statewide [^;]*(?=\.$)/g, '')
    .replace(/, (?:causing|inflating) total_pres_votes[^;]*(?=\.$)/g, '')
    .replace(/[;,] eavs_vs_uf_ballots_ratio[^)]*(?=\))/g, '')
    .replace(/ \((?:turn|reg)_zero[^)]*\)/g, '')
    .replace(/ \(IL_2016_\w+\)/g, '')
    .replace(/Upstream MIT MEDSL countypres_[\w-]+\.tab folds/g, "MIT's file of votes for president puts")
    .replace(/ \(zero raw BLANK[^)]*\)/g, '')
    .replace(/into OTHER\/OTHER/g, 'under other candidates')
    .replace(/\bEAC EAVS Time Series v2\.0 encodes (both )?missing (\d{4}) (.+?) as literal 0 rather than NULL/g, 'The federal file shows 0 where $1$2 $3 was missing')
    .replace(/ (\d+)\/\1 /g, ' $1 ')
    .replace(/^(\d+)\/\1 /, 'All $1 ')
    .replace(/\bnon-null /g, '')
    .replace(/\bliteral(?:-| )(0|zero)\b/g, '$1')
    .replace(/\bare NULL\b/g, 'are blank')
    .replace(/\bRaw (\d{4}) EAC workbook\b/g, 'The $1 federal file')
    .replace(/\bUOCAVA /g, '')
    .replace(/(\w+)=(pollplace_e[dv]_tot)=/g, '$1 and $2 both ')
    .replace(/reg_prereg=/g, 'reg_prereg: ')
    .replace(/ == 4 \* precinct_tot/g, ' as exactly 4 for each precinct')
    .replace(/ \(Election-Day-only statutory minimum floor[^)]*\), inflating[^;]*(?=\.$)/g, ', so the number seems to be worked out, not counted')
    .replace(/, remov_oth1=[\d,]+/g, '')
    // The list was written when wrong counts were not shown. Now they are, with a mark.
    .replace(/\bcounts left out\b/g, 'inconsistent counts')
    .replace(/\b(The one) left out\b/g, '$1 marked inconsistent')
    .replace(/\bleft out: /g, 'inconsistent: ')
    .replace(/\b(is|are) left out\b/g, '$1 marked inconsistent')
    .replace(COLUMN, (name) => COLUMN_WORDS[name]!)
    // The survey's codes for no answer.
    .replace(/ ?= ?-99\b(?: \(Data not available\))?/g, ': not available')
    .replace(/ ?= ?-88\b/g, ': does not apply')
    .replace(/\bis -99\b(?: \(Data not available\))?/g, 'is not available')
    .replace(/ ?= ?blank\b/g, ': blank')
    .replace(/([a-z)])=(?=\d)/g, '$1: ');
}
