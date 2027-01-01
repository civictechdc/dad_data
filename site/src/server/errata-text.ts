/**
 * The list of known reporting errors is written for the people who fix the tables, with column names
 * and row codes. This says the same in words, for the pages. The list itself stays as it is.
 */

import { JUDGMENT_NOTE } from '../inconsistent.js';

/** What each survey column holds, as it reads in "registered voters: 8,995". */
const COLUMN_WORDS: Record<string, string> = {
  scanner_count1: 'ballot scanners',
  scanner_count2: 'ballot scanners of a second model',
  bmd_count1: 'ballot marking devices',
  drenovvpat_count1: 'electronic voting machines without a paper record',
  drevvpat_count1: 'electronic voting machines with a paper record',
  punchcard_count1: 'punch card counters',
  epb_count1: 'electronic poll books',
  vrs_count: 'voter registration systems at polling places',
  confnotc_invalid: 'address checks that showed a move',
  confnotc_nochange: 'address checks that confirmed the address',
  confnotc_oth1: 'address checks with another result',
  confnotc_tot: 'address checks mailed',
  confnotc_udeliv: 'address checks that could not be delivered',
  confnotc_unret: 'address checks nobody answered',
  confrsn_convic: 'address checks mailed because of a conviction',
  confrsn_death: 'address checks mailed because of a death',
  confrsn_duplicate: 'address checks mailed because of a double registration',
  confrsn_moved: 'address checks mailed because of a move',
  confrsn_nocontct: 'address checks mailed because of no contact',
  confrsn_novote: 'address checks mailed because of not voting',
  confrsn_oth1: 'address checks mailed because of another reason',
  confrsn_oth2: 'address checks mailed because of another reason',
  confrsn_routine: 'address checks mailed because of a routine check',
  confrsn_undeliv: 'address checks mailed because of returned mail',
  confrsn_voterreq: 'address checks mailed because the voter asked',
  count_email_oc: 'ballots of voters abroad counted that came by email',
  count_email_tot: 'overseas and military ballots counted that came by email',
  count_email_us: 'military ballots counted that came by email',
  count_mail_oc: 'ballots of voters abroad counted that came by mail',
  count_mail_tot: 'overseas and military ballots counted that came by mail',
  count_mail_us: 'military ballots counted that came by mail',
  count_oc: 'ballots of voters abroad counted',
  count_oth: 'overseas and military ballots counted that came in another way',
  count_oth_oc: 'ballots of voters abroad counted that came in another way',
  count_oth_tot: 'overseas and military ballots counted that came in another way',
  count_oth_us: 'military ballots counted that came in another way',
  count_tot: 'overseas and military ballots counted',
  count_us: 'military ballots counted',
  dropbox_ed_eo: 'drop boxes at election offices on Election Day',
  dropbox_ed_noneo: 'drop boxes elsewhere on Election Day',
  dropbox_ed_tot: 'drop boxes on Election Day',
  dropbox_ev_eo: 'drop boxes at election offices in early voting',
  dropbox_ev_noneo: 'drop boxes elsewhere in early voting',
  dropbox_ev_tot: 'drop boxes in early voting',
  dropbox_tot: 'drop boxes',
  eavs_regist_tot: 'registered voters',
  eavs_turnout_tot: 'ballots cast',
  fpca_rej_late: 'overseas and military ballot requests rejected for arriving too late',
  fpca_rej_tot: 'rejected federal postcard applications',
  fpca_tot: 'federal postcard applications received',
  fwab_count_us: 'military write-in ballots counted',
  fwab_rec_oc: 'write-in ballots received from voters abroad',
  fwab_rec_tot: 'federal write-in ballots received from military and overseas voters',
  fwab_rec_us: 'military write-in ballots received',
  fwab_rej_abscnt_tot: 'write-in ballots rejected because the regular ballot came too',
  fwab_rej_tot_us: 'military write-in ballots rejected',
  mail_count: 'mail ballots counted',
  mail_rej_late: 'mail ballots rejected for arriving too late',
  mail_rej_nomatchsign: 'mail ballots rejected because the signature did not match',
  mail_rej_novotersign: 'mail ballots rejected without a signature',
  mail_rej_oth1: 'mail ballots rejected for another reason',
  mail_rej_tot: 'mail ballots rejected',
  mail_rej_unofenvel: 'mail ballots rejected for coming in an unofficial envelope',
  mail_rejection_rate: 'share of mail ballots rejected',
  mail_ret: 'mail ballots sent back',
  mail_ret_dropbox_tot: 'mail ballots left in drop boxes',
  mail_spoil: 'mail ballots spoiled',
  mail_trans_tot: 'mail ballots sent out',
  mail_undel: 'mail ballots that could not be delivered',
  mail_unret: 'mail ballots not sent back',
  pollplace_ed_eo: 'Election Day polling places in election offices',
  pollplace_ed_noneo: 'Election Day polling places outside election offices',
  pollplace_ed_tot: 'Election Day polling places',
  pollplace_ev_eo: 'early voting places in election offices',
  pollplace_ev_noneo: 'early voting places outside election offices',
  pollplace_ev_tot: 'early voting places',
  pollplace_tot: 'polling places',
  precinct_tot: 'precincts',
  prov_countfull: 'provisional ballots counted in full',
  prov_countpart: 'provisional ballots counted in part',
  prov_oth: 'provisional ballots with another outcome',
  prov_rej: 'provisional ballots rejected',
  prov_rej_alreadyvoted: 'provisional ballots rejected because the voter had already voted',
  prov_rej_id: 'provisional ballots rejected because of a missing or wrong ID',
  prov_rej_incomplete: 'provisional ballots rejected because the envelope or ballot was incomplete',
  prov_rej_missballot: 'provisional ballots rejected because the envelope held no ballot',
  prov_rej_nomatchsign: 'provisional ballots rejected because the signature did not match',
  prov_rej_nosign: 'provisional ballots rejected because the signature was missing',
  prov_rej_notreginstate: 'provisional ballots rejected because the voter was not registered in the state',
  prov_rej_oth1: 'provisional ballots rejected for another reason',
  prov_rej_oth2: 'provisional ballots rejected for another reason',
  prov_rej_oth3: 'provisional ballots rejected for another reason',
  prov_rej_oth4: 'provisional ballots rejected for another reason',
  prov_rej_wrongjuris: 'provisional ballots rejected because the voter lives elsewhere',
  prov_rej_wrongprecinct: 'provisional ballots rejected because of the wrong precinct',
  prov_rej_tot: 'provisional ballots in the list of reasons for rejecting them',
  prov_tot: 'provisional ballots cast',
  provrsn_challengedeo: 'provisional ballots cast because an election official questioned the voter',
  provrsn_challengedoth: 'provisional ballots cast because someone else questioned the voter',
  provrsn_mailnotsurrendered: 'provisional ballots cast because the voter had been sent a mail ballot',
  provrsn_noproperid: 'provisional ballots cast because the voter had no valid ID card',
  provrsn_notonlist: 'provisional ballots cast because the voter was not on the list',
  provrsn_notresprecinct: 'provisional ballots cast because the voter came to the wrong precinct',
  provrsn_oth1: 'provisional ballots cast for another reason',
  provrsn_oth2: 'provisional ballots cast for another reason',
  provrsn_oth3: 'provisional ballots cast for another reason',
  provrsn_outdatedreg: 'provisional ballots cast because the registration was out of date',
  provrsn_sdr: 'provisional ballots cast because the voter registered the same day',
  pworker_18to25: 'poll workers aged 18 to 25',
  pworker_26to40: 'poll workers aged 26 to 40',
  pworker_41to60: 'poll workers aged 41 to 60',
  pworker_61to70: 'poll workers aged 61 to 70',
  pworker_ed: 'poll workers on Election Day',
  pworker_ev: 'poll workers during early voting',
  pworker_over70: 'poll workers over 70',
  pworker_tot: 'poll workers',
  pworker_under18: 'poll workers under 18',
  reg_dup: 'duplicate registration forms',
  reg_injurischng: 'changes of address within the place',
  reg_oth1: 'other registration requests (first category)',
  reg_oth2: 'other registration requests (second category)',
  reg_outjurischng: 'changes of address from elsewhere',
  reg_prereg: 'sign-ups of people under 18',
  reg_rej: 'registration forms rejected',
  reg_tot: 'registration forms received',
  reg_updt: 'changes to registrations',
  reg_valid: 'new valid registrations',
  regdup_automatic: 'duplicate forms made automatically',
  regdup_dmv: 'duplicate forms from motor vehicle offices',
  regdup_drives: 'duplicate forms from registration drives',
  regdup_inpers: 'duplicate forms in person',
  regdup_mail: 'duplicate forms by mail',
  regdup_nonnvra: 'duplicate forms from offices that need not offer registration',
  regdup_nvra: 'duplicate forms from agencies that must offer registration',
  regdup_online: 'duplicate forms online',
  regdup_oth1: 'duplicate forms from another source',
  regdup_recruit: 'duplicate forms from armed forces recruiting offices',
  regdup_stagncy: 'duplicate forms from other state offices',
  regist_actv: 'active registered voters',
  regist_inctv: 'inactive registered voters',
  regist_tot: 'registered voters',
  regnew_automatic: 'new registrations made automatically',
  regnew_dmv: 'new registrations from motor vehicle offices',
  regnew_drives: 'new registrations from registration drives',
  regnew_inpers: 'new registrations in person',
  regnew_mail: 'new registrations by mail',
  regnew_nonnvra: 'new registrations from offices that need not offer registration',
  regnew_nvra: 'new registrations from agencies that must offer registration',
  regnew_online: 'new registrations online',
  regnew_oth1: 'new registrations from another source',
  regnew_polls: 'new registrations from polling places',
  regnew_recruit: 'new registrations from armed forces recruiting offices',
  regnew_stagncy: 'new registrations from other state offices',
  regrej_dmv: 'rejected forms from motor vehicle offices',
  regrej_drives: 'rejected forms from registration drives',
  regrej_inpers: 'rejected forms in person',
  regrej_mail: 'rejected forms by mail',
  regrej_nonnvra: 'rejected forms from offices that need not offer registration',
  regrej_nvra: 'rejected forms from agencies that must offer registration',
  regrej_online: 'rejected forms online',
  regrej_recruit: 'rejected forms from armed forces recruiting offices',
  regrej_stagncy: 'rejected forms from other state offices',
  regtot_automatic: 'registration forms made automatically',
  regtot_dmv: 'registration forms from motor vehicle offices',
  regtot_drives: 'registration forms from registration drives',
  regtot_inpers: 'registration forms in person',
  regtot_mail: 'registration forms by mail',
  regtot_nonnvra: 'registration forms from offices that need not offer registration',
  regtot_nvra: 'registration forms from agencies that must offer registration',
  regtot_online: 'registration forms online',
  regtot_oth1: 'registration forms from another source',
  regtot_oth2: 'registration forms from another source',
  regtot_polls: 'registration forms from polling places',
  regtot_recruit: 'registration forms from armed forces recruiting offices',
  regtot_stagncy: 'registration forms from other state offices',
  regupd_automatic: 'changes to registrations made automatically',
  regupd_dmv: 'changes to registrations from motor vehicle offices',
  regupd_inpers: 'changes to registrations in person',
  regupd_mail: 'changes to registrations by mail',
  regupd_nonnvra: 'changes to registrations from offices that need not offer registration',
  regupd_nvra: 'changes to registrations from agencies that must offer registration',
  regupd_online: 'changes to registrations online',
  regupd_oth1: 'changes to registrations from another source',
  regupd_polls: 'changes to registrations from polling places',
  regupd_stagncy: 'changes to registrations from other state offices',
  rej_late_tot: 'overseas and military ballots rejected as late',
  rej_oc: 'ballots of voters abroad rejected',
  rej_tot: 'overseas and military ballots rejected',
  rej_us: 'military ballots rejected',
  remov_convic: 'voters removed after a conviction',
  remov_death: 'voters removed because they died',
  remov_incomp: 'voters removed because they were declared incompetent to vote',
  remov_moved: 'voters removed because they moved',
  remov_novote: 'voters removed after no reply and no vote',
  remov_oth1: 'voters removed for another reason',
  remov_oth3: 'voters removed for another reason',
  remov_tot: 'voters taken off the list',
  remov_voterreq: 'voters removed at their own request',
  retrn_email_oc: 'ballots sent back by voters abroad by email',
  retrn_email_tot: 'overseas and military ballots sent back by email',
  retrn_email_us: 'military ballots sent back by email',
  retrn_mail_oc: 'ballots sent back by voters abroad by mail',
  retrn_mail_tot: 'overseas and military ballots sent back by mail',
  retrn_mail_us: 'military ballots sent back by mail',
  retrn_oc: 'ballots sent back by voters abroad',
  retrn_oth: 'overseas and military ballots sent back in another way',
  retrn_oth_oc: 'ballots sent back by voters abroad in another way',
  retrn_oth_tot: 'overseas and military ballots sent back in another way',
  retrn_oth_us: 'military ballots sent back in another way',
  retrn_tot: 'overseas and military ballots sent back',
  retrn_us: 'military ballots sent back',
  sdr_ed: 'people who registered on Election Day',
  sdr_noed: 'people who registered on the days when they could also vote, before Election Day',
  sdr_tot: 'people who registered and voted the same day',
  total_pres_votes: 'votes for president',
  trans_email_oc: 'ballots sent to voters abroad by email',
  trans_email_tot: 'overseas and military ballots sent out by email',
  trans_email_us: 'military ballots sent out by email',
  trans_mail_oc: 'ballots sent to voters abroad by mail',
  trans_mail_tot: 'overseas and military ballots sent out by mail',
  trans_mail_us: 'military ballots sent out by mail',
  trans_oc: 'ballots sent to voters abroad',
  trans_oth: 'overseas and military ballots sent out in another way',
  trans_tot: 'overseas and military ballots sent out',
  trans_unknown: 'overseas and military ballots sent out by unknown mode',
  trans_us: 'military ballots sent out',
  turnout_allmail: 'voters in an election by mail',
  turnout_ed: 'voters on Election Day',
  turnout_ev: 'early voters in person',
  turnout_mail: 'voters by mail',
  turnout_oth: 'voters who voted in another way',
  turnout_prov: 'voters with a provisional ballot',
  turnout_tot: 'ballots cast',
  turnout_uocava: 'military and overseas voters',
  uocv_regist_tot: 'registered overseas and military voters',
  uocv_regist_us: 'registered military voters',
};

export const surveyColumnWords = (column: string) => Object.hasOwn(COLUMN_WORDS, column) ? COLUMN_WORDS[column] : undefined;

const COLUMN = new RegExp(`\\b(${Object.keys(COLUMN_WORDS).sort((a, b) => b.length - a.length).join('|')})\\b`, 'g');

/** Says so where a mark rests on our judgment and not on a contradiction. The list's column `basis` has which. */
export function withBasis(text: string, erratum: Record<string, string>): string {
  return text && erratum.basis === 'judgment' ? `${text} ${JUDGMENT_NOTE}` : text;
}

const NAMES: ReadonlySet<string> = new Set(Object.values(COLUMN_WORDS));

/** The answers of a place, without those that stand there twice, such as two that have the same name on a page. */
function sayOnce(list: string): string {
  const items = list.slice(1, -1).split(', ');
  return `(${items.filter((item, i) => !NAMES.has(/^(.*): [\d,]+$/.exec(item)?.[1] ?? '') || items.indexOf(item) === i).join(', ')})`;
}

export function plainErratum(text: string): string {
  return text
    // "(2022|TX|4802700000: ..." and "Bexar 2012|TX|4802900000: ..." carry the row's code. The words around it name the place.
    .replace(/ \(\d{4}\|[A-Z]{2}\|\w+\)/g, '')
    .replace(/\(\d{4}\|[A-Z]{2}\|\w+: */g, '(')
    // A code that stands as a sentence of its own.
    .replace(/\. \d{4}\|[A-Z]{2}\|\w+(?=\.)/g, '')
    // An office that is named for two reasons has its code before each.
    .replace(/, \d{4}\|[A-Z]{2}\|\w+: */g, ', ')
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
    .replace(/\bThe table survey_changed_values lists\b/g, 'The list of changed survey numbers shows')
    .replace(/\bsurvey_changed_values\b/g, 'the list of changed survey numbers')
    .replace(/\bUOCAVA /g, '')
    .replace(/(\w+)=(pollplace_e[dv]_tot)=/g, '$1 and $2 both ')
    .replace(/reg_prereg=/g, 'reg_prereg: ')
    .replace(/ == 4 \* precinct_tot/g, ' as exactly 4 for each precinct')
    .replace(/ \(Election-Day-only statutory minimum floor[^)]*\), inflating[^;]*(?=\.$)/g, ', so the number seems to be worked out, not counted')
    .replace(/, remov_oth1=[\d,]+/g, '')
    // Sentences that many places share, said more simply.
    .replace(/looks like an extra digit/g, 'seems to have an extra digit')
    .replace(/The parts that make up exactly a wrong total can't all be right,/g, 'The parts add up to that total,')
    .replace(/, so (in some places )?they are marked too(?=[.,])/g, ', so $1we mark them too')
    .replace(/, so the ones far above the office's usual are marked too(?=\.)/g, ", so we mark the ones far above the office's usual too")
    .replace(/Some numbers can't be larger than others: ballots counted than .* Here one is\./g, 'Here a part is larger than its whole, such as more ballots counted than came back.')
    .replace(/That leaves no room for its other voters: those whose .* whom every office of 1,000 ballots has\./g, 'That leaves no room for its voters who used mail, overseas or provisional ballots.')
    // The list was written when wrong counts were not shown. Now they are, with a mark.
    .replace(/\bcounts left out\b/g, 'inconsistent counts')
    .replace(/\b(The one) left out\b/g, '$1 marked inconsistent')
    .replace(/\bleft out: /g, 'inconsistent: ')
    .replace(/\b(is|are) left out\b/g, '$1 marked inconsistent')
    .replace(COLUMN, (name) => COLUMN_WORDS[name]!)
    // The survey's codes for no answer, kept strictly separate (-88 does not apply vs -99 not available vs -77 valid skip).
    .replace(/ ?= ?-99\b(?: \((?:Data )?not available\))?/gi, ': not available')
    .replace(/ ?= ?-88\b(?: \((?:Not applicable|Does not apply)\))?/gi, ': does not apply')
    .replace(/ ?= ?-77\b(?: \(Valid skip\))?/gi, ': valid skip')
    .replace(/\bis -99\b(?: \((?:Data )?not available\))?/gi, 'is not available')
    .replace(/\bis -88\b(?: \((?:Not applicable|Does not apply)\))?/gi, 'does not apply')
    .replace(/\bis -77\b(?: \(Valid skip\))?/gi, 'is a valid skip')
    .replace(/ ?= ?blank\b/g, ': blank')
    .replace(/([\w)])=(?=-?\d)/g, '$1: ')
    .replace(/\([^()]*\)/g, sayOnce);
}
