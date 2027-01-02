# How we evaluate evidence in election data

Keep filed election numbers visible and explain every correction with a reason and a source.
Leave inconsistent values out of rates, totals, rankings, and findings, and use unusual numbers to decide what to check next.

## The four-tier evidence ladder

Use the ladder to decide what a finding can say and which record to check next.
Keep the original filing, the comparison, and the decision traceable under the [data guidelines](DATA_GUIDELINES.md).

### Tier 1 — Data quality, coverage, and linkage

Start with the recorded value and the question the office answered. Check that the parts add to the total, the
question means the same thing across years, and the comparison covers the same offices and election. Keep a
filed zero distinct from a blank, an unanswered item, and an item that did not apply.

Use the same reporting offices for the numerator and denominator. Report how many offices supplied both and
how much of the underlying total they cover. Match office boundaries and identifiers to the election year.
For voter lists, check for blank identifiers, duplicate records, and unequal match quality across groups.
Missing coverage or failed linkage can make a rate unusable even when each available number is plausible.

### Tier 2 — Real irregularities, policy, and voter experience

An unusual number can reflect a real change in how an election worked. Compare similar offices, election cycles,
and ways of voting. Check whether ballot design, counting schedules, opportunities to fix ballot problems, or a
backlog of voter-list updates could explain the difference. A change in the survey question belongs back in Tier 1.

For example, a rejected mail ballot may be followed by a counted in-person ballot. A late request can also
discourage a voter from returning a ballot at all. A count of rejected mail ballots answers a narrower question
than how many voters lost their chance to cast a counted ballot. Show the comparison and what remains uncertain.
[Meredith et al.](https://doi.org/10.1126/sciadv.adr2225)

### Tier 3 — Multi-stage manipulation triage

Escalate a gap for investigation when independent records from different stages disagree after reconciliation.
Match the contest, place, election date, ballot types, and counting stage. Trace where the two records came from.
A dashboard and a download copied from the same tally give one line of evidence.

Calibrate the comparison against elections with independent verification and against routine changes that
should produce no such gap. Check false alarms where small office sizes, counting order, and ballot mixes can
produce unusually large differences. Account for how many contests or places you searched before reporting a
lead. Then ask which tally sheets, physical ballots, or custody records could settle it.
[Cantú](https://doi.org/10.1017/s0003055419000285) · [Callen and Long](https://doi.org/10.1257/aer.20120427) · [Rozenas](https://doi.org/10.1017/pan.2016.9)

### Tier 4 — Actor attribution and the identifiability wall

The same totals can result from a software error, a procedural mistake, or deliberate interference. This is why
the numbers alone cannot identify the cause. An audit can help settle whether
the reported winner was correct. Attribution takes investigative evidence connecting an act to a person or
organization, such as custody records, access logs, sworn testimony, or an official finding. Claims about intent
need evidence that supports intent. Cite the investigator or authority and the scope of the finding.
[Rivest](https://doi.org/10.1098/rsta.2008.0149) · [Osterweil et al.](https://doi.org/10.1145/3041041)

```mermaid
flowchart TD
    A["An election number stands out"] --> B{"Do the filing, coverage, and joins support comparison?"}
    B -->|Error or gap found| T1["Tier 1 · Show the filing and record the error or gap"]
    B -->|Yes| C["Check policy, voter experience, and ordinary variation"]
    B -->|Still unknown| E["Show the missing evidence and stop escalation"]
    C --> D{"Do independent stages still disagree after calibrated checks?"}
    D -->|No or unresolved| T2["Tier 2 · Show the comparison and its limits"]
    D -->|Yes| T3["Tier 3 · Refer the discrepancy for record or ballot review"]
    T3 --> F{"Does investigative evidence establish an attributable act?"}
    F -->|Yes| T4["Tier 4 · Cite the verified investigative finding"]
    F -->|Insufficient evidence| G["Report the supported audit or reconciliation result"]
```

## How `dad_data` applies the ladder

### Tier 1 — Keep the evidence behind each exclusion

- The office table applies documented replacements and carries exclusions at office, county, and state scope.
  [Jurisdiction SQL](../answers/tables/jurisdictions.sql)
- The inconsistency table joins corrections to errata and exposes `filed_number`, any replacement, `basis`,
  and the evidence. Use `contradiction` for a documented conflict and `judgment` for a reviewed decision about
  what to use. Record the reason even when a correction leaves the analytic cell empty.
  [Inconsistency SQL](../answers/tables/survey_inconsistent_numbers.sql)
- For snapshot linkage, check how missing and duplicate identifiers affect who can be tracked. Release
  voter-derived counts only under the minimum group size of 11 and complementary suppression rules. Those
  rules hide additional values when visible totals could reveal a small count.
  [Partner exporter](../tools/voter_panel_partner_kit/export_partner_churn.py)

Statewide snapshot diagnostics in [Linkage diagnostics](../tools/voter_panel_partner_kit/linkage_diagnostics.py)
gate related counts together under the same `k >= 11` rule and suppress the full diagnostic payload whenever
any protected voters are present, blocking subtraction against public county transition tables. Use linkage
fields in downstream churn SQL only after a partner re-export supplies eligible diagnostics.

### Tier 2 — Show what was compared

The unusual-number table compares federal Election Administration and Voting Survey (EAVS) filings with other
cycles and offices, state mail files, or Census death estimates. It also records unresolved reviews and
excludes entries already marked inconsistent. Keep uncertain values as filed under **Unusual, not proven wrong**.
[Unusual-number SQL](../answers/tables/survey_unusual_numbers.sql) · [Site labels](../site/src/inconsistent.ts)

[Site evidence signals](../site/src/server/epistemic-signals.ts) recognizes eight comparison reasons. Its
`evidenceSignal` uses the reason when classification fields are absent or conflict with it, and returns
`null` when neither supplies a recognized comparison. For example, `far_from_deaths` retains its Census
comparison when paired with a conflicting state mail-file classification. The comparison describes the
evidence behind the flag. Explain the missing evidence and any plausible local mechanism under
“What don't we know?” [Current site rendering](../site/src/server/unusual-numbers.ts)

### Tier 3 — Give readers the context to assess an audit

The state and year table joins equipment inventories, audit laws, published checks, and counts of archived
records. [Site auditability](../site/src/server/auditability.ts) reads those inputs through `auditabilityFor`
and shows four separate facts. [Audit and certification SQL](../answers/tables/mart_5_tech_audits_certification.sql)

1. **How ballots were marked.** Show hand-marked paper, machine-marked paper, and paperless equipment where
   recorded, and say first whether every vote leaves paper that people can check. Keep a paperless machine
   that is there for voters with a disability (Oklahoma) apart from one that everyone uses. Offices can use
   several methods, even where all voters receive a ballot by mail. The method
   counts can overlap and describe offices in the inventory. Say whether machines are used for all voters
   or available as an option when the records establish that distinction.
2. **What the law calls for.** Describe the type and scope of check and whether the result is binding when
   recorded. `vv_audit_is_binding` is no for three different answers, one of them “No Guidance”, so only
   its yes says something; `vv_audit_binding_text` has the answer itself. A risk-limiting audit (RLA) uses a hand check of ballots and can expand the sample to limit the
   chance of leaving an incorrect outcome in place. Its evidence needs to be able to reveal a wrong outcome
   even if the voting software fails. A legal requirement describes what should happen.
3. **What the published check found.** Match the reported contests, batches, and units. A ballot manifest
   lists where ballots are stored and how many are in each batch. Check custody and ballot accounting
   before relying on a tabulation audit. Describe manifest, vote-tally, and winning-margin differences by
   their own units when available. Where the release only supplies the older aggregate, label it as
   combined differences.
4. **Which official records are available.** A cast vote record is a ballot-by-ballot record of how votes
   were interpreted. Archive coverage tells readers where they can find records. Check those records
   against official totals before claiming they reconcile. Match county evidence on year, state, and county.
   Say “Not in our tables” when the active release lacks the evidence. Never show that none is in our
   archive as a zero: it doesn't mean that nobody checked.

The ballot-records table admits official rollups that meet its reconciliation thresholds. The county
summary retains the benchmark and grade so readers can check the scope of agreement.
[Ballot-records SQL](../answers/tables/ballot_records.sql) · [County summary SQL](../answers/tables/cvr_county_forensics_summary.sql)

The site requests new SQL classification and split-variance columns as optional inputs so live and static
builds work cleanly against both older and newly published catalog releases. Run a full release rehearsal and
read-back check before treating newly published columns as required inputs on both Express and static builds.

### Tier 4 — Attribute only documented findings

Site copy describes what offices reported, the rules that applied, and what investigators or auditors found.
Name the source and distinguish the filed record, any documented correction, and the claim derived from it.
Keep those distinctions in catalog links and graph results too. A guarded link establishes which records
apply to the comparison. It inherits the limits of the records it connects.
[Editorial voice](../site/design/design-system/voice.md) · [Catalog link rules](../catalog_links.py)

Guarded catalog links check conditions on both source and target tables and preserve concept mappings when
aliases merge. Public identifier templates remain omitted until the catalog disclosure policy supports them.

## Permanently banned shortcuts

| Shortcut | Why it fails |
| --- | --- |
| Benford's Law as an election check | Vote-count digits vary with office size and voting patterns. The rule can flag ordinary elections and miss manipulation. |
| Uncalibrated `eforensics` model or coarse vote-share alarms | Small denominators produce round percentages. Geographic sorting, strategic voting, and counting rules can produce the same patterns as manipulation. |
| Composite “corruption” scores | An opaque score conflates reporting gaps, policy differences, and evidence of process failures. Show each measure with its denominator, coverage, and source. |
| A binary “has RLA” badge | A law, a completed audit, and proof about the outcome support different claims. Explain how ballots were marked, how custody and the manifest were checked, and which contests the audit covered. |
| Standalone subgroup linkage disclosures below 11 | Related totals, rates, or differences can expose small groups. Apply the suppression rules jointly across releases and preserve protected-voter safeguards. |
| Actor + Motive fraud framing | Aggregate counts cannot identify a culprit or establish intent. Describe the office, rule, and observed event with the evidence available. |

## Selected verified peer-reviewed references

### Data quality, coverage, and linkage

- Wang and Strong (1996). *Beyond Accuracy: What Data Quality Means to Data Consumers*. Journal of Management
  Information Systems. [DOI](https://doi.org/10.1080/07421222.1996.11518099)
- Batini et al. (2009). *Methodologies for Data Quality Assessment and Improvement*. ACM Computing Surveys.
  [DOI](https://doi.org/10.1145/1541880.1541883)
- Kim, Schneider, and Alvarez (2019). *Evaluating the Quality of Changes in Voter Registration Databases*.
  American Politics Research. [DOI](https://doi.org/10.1177/1532673x19870512)
- Meredith et al. (2024). *Measuring Lost Votes by Mail*. Science Advances. [DOI](https://doi.org/10.1126/sciadv.adr2225)

### Ballots, equipment, and voter experience

- Wand et al. (2001). *The Butterfly Did It: The Aberrant Vote for Buchanan in Palm Beach County, Florida*.
  American Political Science Review. [DOI](https://doi.org/10.1017/s000305540040002x)
- Stewart (2006). *Residual Vote in the 2004 Election*. Election Law Journal. [DOI](https://doi.org/10.1089/elj.2006.5.158)
- Baringer, Herron, and Smith (2020). *Voting by Mail and Ballot Rejection: Lessons from Florida for Elections in
  the Age of the Coronavirus*. Election Law Journal. [DOI](https://doi.org/10.1089/elj.2020.0658)
- Cottrell, Herron, and Smith (2021). *Vote-by-mail Ballot Rejection and Experience with Mail-in Voting*.
  American Politics Research. [DOI](https://doi.org/10.1177/1532673x211022626)
- Shino, Suttmann-Lea, and Smith (2022). *Determinants of Rejected Mail Ballots in Georgia’s 2018 General
  Election*. Political Research Quarterly. [DOI](https://doi.org/10.1177/1065912921993537)
- Pettigrew and Radley (2025, online). *Overvotes, Overranks, and Skips: Mismarked and Rejected Votes in Ranked
  Choice Voting*. Political Behavior. [DOI](https://doi.org/10.1007/s11109-025-10028-4)

### Forensic comparison, calibration, and independent evidence

- Deckert, Myagkov, and Ordeshook (2011). *Benford's Law and the Detection of Election Fraud*. Political
  Analysis. [DOI](https://doi.org/10.1093/pan/mpr014)
- Enikolopov et al. (2012). *Field Experiment Estimate of Electoral Fraud in Russian Parliamentary Elections*.
  Proceedings of the National Academy of Sciences. [DOI](https://doi.org/10.1073/pnas.1206770110)
- Callen and Long (2015). *Institutional Corruption and Election Fraud: Evidence from a Field Experiment in
  Afghanistan*. American Economic Review. [DOI](https://doi.org/10.1257/aer.20120427)
- Montgomery et al. (2015). *An Informed Forensics Approach to Detecting Vote Irregularities*. Political
  Analysis. [DOI](https://doi.org/10.1093/pan/mpv023)
- Rundlett and Svolik (2016). *Deliver the Vote! Micromotives and Macrobehavior in Electoral Fraud*.
  American Political Science Review. [DOI](https://doi.org/10.1017/s0003055415000635)
- Rozenas (2017). *Detecting Election Fraud from Irregularities in Vote-Share Distributions*. Political
  Analysis. [DOI](https://doi.org/10.1017/pan.2016.9)
- Cottrell, Herron, and Westwood (2018). *An Exploration of Donald Trump's Allegations of Massive Voter Fraud
  in the 2016 General Election*. Electoral Studies. [DOI](https://doi.org/10.1016/j.electstud.2017.09.002)
- Cantú (2019). *The Fingerprints of Fraud: Evidence from Mexico’s 1988 Presidential Election*. American
  Political Science Review. [DOI](https://doi.org/10.1017/s0003055419000285)
- Zhang, Alvarez, and Levin (2019). *Election Forensics: Using Machine Learning and Synthetic Data for Possible
  Election Anomaly Detection*. PLOS One. [DOI](https://doi.org/10.1371/journal.pone.0223950)

### Audit evidence, process, and public claims

- Rivest (2008). *On the Notion of ‘Software Independence’ in Voting Systems*. Philosophical Transactions of the
  Royal Society A. [DOI](https://doi.org/10.1098/rsta.2008.0149)
- Lindeman and Stark (2012). *A Gentle Introduction to Risk-Limiting Audits*. IEEE Security & Privacy.
  [DOI](https://doi.org/10.1109/msp.2012.56)
- Stark and Wagner (2012). *Evidence-Based Elections*. IEEE Security & Privacy. [DOI](https://doi.org/10.1109/msp.2012.62)
- Osterweil et al. (2017). *Iterative Analysis to Improve Key Properties of Critical Human-Intensive Processes:
  An Election Security Example*. ACM Transactions on Privacy and Security. [DOI](https://doi.org/10.1145/3041041)
- Ecker et al. (2022). *The Psychological Drivers of Misinformation Belief and Its Resistance to Correction*.
  Nature Reviews Psychology. [DOI](https://doi.org/10.1038/s44159-021-00006-y)
