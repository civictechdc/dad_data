-- Voting equipment, poll workers, audits and certification by state and year.
WITH equipment AS (
  SELECT "Year", "State_Abbr", count(*) AS jurisdictions,
         count(*) FILTER (WHERE verifier_has_paperless_dre) AS paperless,
         count(*) FILTER (WHERE verifier_has_standalone_paperless_dre) AS standalone,
         count(*) FILTER (WHERE verifier_has_hybrid_paperless_dre) AS hybrid,
         count(*) FILTER (WHERE verifier_all_mail_ballot) AS all_mail
  FROM verified_voting_equipment
  GROUP BY "Year", "State_Abbr"
), marking AS (
  -- The annual file carries marking methods even when the panel supplies the other equipment counts.
  SELECT "Year", "State_Abbr",
         CASE WHEN count(verifier_ed_marking_method) > 0 THEN count(*) FILTER (WHERE verifier_ed_marking_method IN (
           'Hand marked paper ballots and BMDs',
           'Hand marked paper ballots and DREs with VVPAT',
           'Hand marked paper ballots and DREs without VVPAT',
           'Hand marked paper ballots, BMDs and DREs with VVPAT',
           'Hand marked paper ballots, No accessible equipment',
           'Hand marked paper ballots; Direct recording assistive interface without VVPAT for accessibility'
         )) END AS hand_marked,
         CASE WHEN count(verifier_ed_marking_method) > 0 THEN count(*) FILTER (
           WHERE verifier_ed_marking_method = 'Ballot Marking Devices for all voters'
         ) END AS universal_bmd
  FROM verified_voting_marking
  GROUP BY "Year", "State_Abbr"
), general_places AS (
  -- Count a repeated inventory entry once. Different places can have identical counts.
  SELECT DISTINCT "Year", "State_Abbr", geo_code, official_audit_pdf_count,
         official_canvass_pdf_count, has_official_cvr
  FROM silver_election_data_coverage
  WHERE election_type = 'general'
), archives AS (
  SELECT "Year", "State_Abbr",
         sum(official_audit_pdf_count) AS audit_pdfs,
         sum(official_canvass_pdf_count) AS canvass_pdfs,
         count(*) FILTER (WHERE has_official_cvr) AS official_cvr_places,
         bool_or(has_official_cvr) AS has_official_cvr
  FROM general_places
  GROUP BY "Year", "State_Abbr"
  -- If a place still appears twice, the inventory disagrees. Leave the totals blank.
  HAVING count(*) = count(DISTINCT geo_code)
)
SELECT s."Year", s."State_Abbr",
       s.jurisdictions AS eavs_jurisdiction_count,
       s.turnout_tot AS eavs_turnout_tot,
       w.in_person_turnout AS eavs_in_person_turnout,
       w.pworker_tot AS eavs_pworker_tot,
       w.pworker_new AS eavs_pworker_new,
       unless(e.pollworker_floor OR w.in_person_turnout IS NULL, q.in_person_voters_per_pollworker) AS eavs_in_person_voters_per_pollworker,
       e.pollworker_floor IS TRUE AS eavs_pworker_statutory_floor_flag,
       q.new_pollworker_share AS eavs_new_pollworker_share,
       s.paperless_dre AS eavs_paperless_dre_jurisdictions,
       q.paperless_dre_voter_share AS eavs_paperless_dre_voter_share,
       s.electronic_poll_books AS eavs_epb_jurisdictions,
       q.epb_voter_share AS eavs_epb_voter_share,
       q.pworker_recruit_difficult_jurisdiction_share AS eavs_pworker_recruit_difficult_jurisdiction_share,
       q.pworker_recruit_difficult_voter_share AS eavs_pworker_recruit_difficult_voter_share,
       q.pworker_recruit_response_share AS eavs_pworker_recruit_response_share,
       v.jurisdictions AS vv_jurisdiction_count,
       v.paperless AS vv_paperless_dre_count,
       v.standalone AS vv_standalone_paperless_dre_count,
       v.hybrid AS vv_hybrid_paperless_dre_count,
       v.all_mail AS vv_all_mail_count,
       a.has_audit_law AS vv_has_audit_law,
       a.has_rla AS vv_has_rla,
       a.is_binding AS vv_audit_is_binding,
       a.all_ballots_audited AS vv_all_ballots_audited,
       a.audit_main_text AS vv_audit_main_text,
       c.systems AS eac_certified_systems_total,
       c.vvsg_2 AS eac_vvsg_2_0_systems_total,
       l.total AS eac_accredited_vstls_total,
       l.in_state AS eac_state_vstls_count,
       c.notices AS fedreg_eac_notice_count,
       r.contests AS state_rla_contests_audited,
       r.batches AS state_rla_batches_or_precincts_audited,
       r.variance AS state_rla_total_abs_variance,
       r.source AS state_rla_source,
       r."Year" IS NOT NULL AS has_state_rla_audit_data,
       s.has_state_rates,
       g.audit_pdfs AS silver_official_audit_pdf_count,
       g.canvass_pdfs AS silver_official_canvass_pdf_count,
       g.official_cvr_places AS silver_official_cvr_jurisdiction_count,
       g.has_official_cvr AS has_silver_official_cvr,
       m.hand_marked AS vv_hmpb_jurisdiction_count,
       m.universal_bmd AS vv_universal_bmd_jurisdiction_count,
       a.audit_main_code AS vv_audit_main_code,
       r.manifest_abs_variance AS state_rla_manifest_abs_variance,
       r.tally_abs_variance AS state_rla_tally_abs_variance,
       r.margin_abs_variance AS state_rla_margin_abs_variance,
       a.audit_binding_text AS vv_audit_binding_text
FROM state_totals s
LEFT JOIN equipment v ON v."Year" = s."Year" AND v."State_Abbr" = s."State_Abbr"
LEFT JOIN marking m ON m."Year" = s."Year" AND m."State_Abbr" = s."State_Abbr"
LEFT JOIN verified_voting_audit_laws a ON a."Year" = s."Year" AND a."State_Abbr" = s."State_Abbr"
LEFT JOIN certified_equipment c ON c."Year" = s."Year"
LEFT JOIN test_labs l ON l."Year" = s."Year" AND l."State_Abbr" = s."State_Abbr"
LEFT JOIN state_recount_audits r ON r."Year" = s."Year" AND r."State_Abbr" = s."State_Abbr"
LEFT JOIN state_survey_ratios q ON q."Year" = s."Year" AND q."State_Abbr" = s."State_Abbr"
LEFT JOIN state_survey_counts w ON w."Year" = s."Year" AND w."State_Abbr" = s."State_Abbr"
LEFT JOIN state_errors e ON e."Year" = s."Year" AND e."State_Abbr" = s."State_Abbr"
LEFT JOIN archives g ON g."Year" = s."Year" AND g."State_Abbr" = s."State_Abbr"
