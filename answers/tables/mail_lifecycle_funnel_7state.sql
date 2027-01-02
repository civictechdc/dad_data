-- How many mail ballots reached each step, from request to count, by county and election in the
-- seven states that publish it.
WITH steps AS (
  -- Where a state doesn't count the ballots still out, they are what is left after every other outcome.
  -- Reasons that add up to more than the rejected ballots say nothing about any one of them.
  SELECT * REPLACE (
           coalesce(outstanding, CASE WHEN mailed IS NOT NULL AND returned IS NOT NULL
             AND source_granularity NOT IN ('eavs_section_c_county', 'ballot_level_panel')
             AND (source_granularity <> 'county_k11_aggregate' OR (mailed IS NOT NULL AND returned IS NOT NULL AND substituted IS NOT NULL)) THEN
             greatest(0.0, mailed - returned - coalesce(undeliverable, 0.0) - coalesce(spoiled, 0.0) - coalesce(substituted, 0.0)) END) AS outstanding),
         late + signature + unsigned + envelope AS explained,
         coalesce(late, 0.0) + coalesce(signature, 0.0) + coalesce(unsigned, 0.0) + coalesce(envelope, 0.0) + coalesce(other, 0.0) <= rejected AS parts_fit,
         -- Three-valued identity check: FALSE on any conflict (including arrival-share-only),
         -- TRUE when at least one checked stage or arrival share is present with no conflict,
         -- and NULL when all 13 checked columns are empty or suppressed.
         CASE
           WHEN (returned > mailed OR mailed > issued OR issued > requested OR cured > flagged
                 OR counted > returned OR rejected > returned OR counted + rejected > returned
                 OR least(by_t7, by_t3, by_t1, by_t0, after_t0) < 0
                 OR greatest(by_t7, by_t3, by_t1, by_t0, after_t0) > 1) IS TRUE THEN FALSE
           WHEN (requested IS NOT NULL OR issued IS NOT NULL OR mailed IS NOT NULL OR returned IS NOT NULL
                 OR flagged IS NOT NULL OR cured IS NOT NULL OR counted IS NOT NULL OR rejected IS NOT NULL
                 OR by_t7 IS NOT NULL OR by_t3 IS NOT NULL OR by_t1 IS NOT NULL OR by_t0 IS NOT NULL OR after_t0 IS NOT NULL) THEN TRUE
           ELSE CAST(NULL AS BOOLEAN)
         END AS funnel_identity_ok
  FROM mail_ballot_totals
), funnel AS (
  SELECT "Year", election_id, election_date, "State_Abbr", county_fips_2022, regexp_replace(county_name, ' COUNTY$', '') AS county_name,
         CASE WHEN county_fips_2022 LIKE '%000' THEN 'statewide_unassigned' ELSE 'county' END AS geo_scope, mail_channel, issuance_regime, source_granularity, source_dataset_id,
         requested AS stage_1_requested, issued AS stage_2_issued, mailed AS stage_3_mailed, returned AS stage_4_returned, flagged AS stage_5_flagged_defect,
         CASE WHEN coalesce(cured, substituted) IS NOT NULL THEN coalesce(cured, 0.0) + coalesce(substituted, 0.0) END AS stage_6_cured_or_substituted,
         cured AS stage_6a_cured_accepted, substituted AS stage_6b_substituted_in_person, counted AS stage_7_counted, rejected AS stage_8_rejected_total,
         undeliverable AS attrition_undeliverable, spoiled AS attrition_spoiled_or_cancelled, outstanding AS attrition_unreturned_outstanding,
         excluded_dropbox AS excluded_dropbox_returns, excluded_uocava AS excluded_uocava_returns,
         CASE WHEN parts_fit THEN late END AS rej_postal_late, CASE WHEN parts_fit THEN signature END AS rej_signature_mismatch,
         CASE WHEN parts_fit THEN unsigned END AS rej_signature_missing, CASE WHEN parts_fit THEN envelope END AS rej_envelope_objective,
         CASE WHEN parts_fit AND other IS NOT NULL THEN rejected - explained END AS rej_other_admin,
         dated AS arrival_curve_n, days_out AS median_send_to_return_days,
         funnel_identity_ok,
         CASE WHEN funnel_identity_ok THEN by_t7 END AS arrival_share_by_t7,
         CASE WHEN funnel_identity_ok THEN by_t3 END AS arrival_share_by_t3,
         CASE WHEN funnel_identity_ok THEN by_t1 END AS arrival_share_by_t1,
         CASE WHEN funnel_identity_ok THEN by_t0 END AS arrival_share_by_t0,
         CASE WHEN funnel_identity_ok THEN after_t0 END AS arrival_share_post_t0
  FROM steps
)
SELECT *,
       CASE WHEN funnel_identity_ok THEN round(share(stage_4_returned, stage_3_mailed), 6) END AS return_rate,
       CASE WHEN funnel_identity_ok THEN round(share(stage_7_counted, stage_4_returned), 6) END AS counted_rate_of_returned,
       CASE WHEN funnel_identity_ok THEN round(share(stage_8_rejected_total, stage_4_returned), 6) END AS rejection_rate_of_returned,
       CASE WHEN funnel_identity_ok THEN round(share(rej_postal_late, stage_4_returned), 6) END AS postal_late_share_of_returned,
       CASE WHEN funnel_identity_ok THEN round(share(rej_signature_mismatch, stage_4_returned), 6) END AS signature_mismatch_share_of_returned,
       CASE WHEN funnel_identity_ok THEN round(share(rej_envelope_objective, stage_4_returned), 6) END AS envelope_objective_share_of_returned,
       CASE WHEN funnel_identity_ok THEN round(share(stage_6a_cured_accepted, stage_5_flagged_defect), 6) END AS cure_resolution_rate,
       true AS lost_votes_understatement_flag,
       'Documented mail ballot rejections understate true lost votes by mail (Meredith et al. 2024 documented >=47% more lost votes than rejected envelopes in PA 2022 due to unreturned requested ballots, undeliverable mail, and uncounted late arrivals); median_send_to_return_days includes voter home holding time and is not pure USPS transit.' AS lost_votes_understatement_note
FROM funnel
