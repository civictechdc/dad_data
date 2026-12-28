-- Mail ballots by county and election, with one column for each thing that can happen to a ballot.
-- Some states publish these totals. The others are added up from their ballots by status.
WITH counted AS (
  SELECT "Year", election_id, election_date, "State_Abbr", county_fips_2022, min(county_name) AS county_name, mail_channel, issuance_regime, source_granularity,
         source_dataset_id, sum(CASE WHEN is_requested THEN ballots WHEN NOT is_requested THEN 0.0 END) AS requested, sum(CASE WHEN is_issued THEN ballots WHEN NOT is_issued THEN 0.0 END) AS issued, sum(CASE WHEN is_mailed THEN ballots WHEN NOT is_mailed THEN 0.0 END) AS mailed, sum(CASE WHEN is_returned THEN ballots WHEN NOT is_returned THEN 0.0 END) AS returned,
         sum(CASE WHEN is_flagged THEN ballots WHEN NOT is_flagged THEN 0.0 END) AS flagged, sum(CASE WHEN is_cured THEN ballots WHEN NOT is_cured THEN 0.0 END) AS cured, sum(CASE WHEN is_substituted THEN ballots WHEN NOT is_substituted THEN 0.0 END) AS substituted, sum(CASE WHEN is_counted THEN ballots WHEN NOT is_counted THEN 0.0 END) AS counted, sum(CASE WHEN is_rejected THEN ballots WHEN NOT is_rejected THEN 0.0 END) AS rejected,
         sum(CASE WHEN is_undeliverable THEN ballots WHEN NOT is_undeliverable THEN 0.0 END) AS undeliverable, sum(CASE WHEN is_spoiled THEN ballots WHEN NOT is_spoiled THEN 0.0 END) AS spoiled, sum(CASE WHEN is_outstanding THEN ballots WHEN NOT is_outstanding THEN 0.0 END) AS outstanding,
         sum(CASE WHEN is_excluded_dropbox THEN ballots WHEN NOT is_excluded_dropbox THEN 0.0 END) AS excluded_dropbox, sum(CASE WHEN is_excluded_uocava THEN ballots WHEN NOT is_excluded_uocava THEN 0.0 END) AS excluded_uocava,
         CASE WHEN count(is_rejected) > 0 THEN sum(CASE WHEN is_rejected AND defect = 'late' THEN ballots ELSE 0.0 END) END AS late,
         CASE WHEN count(is_rejected) > 0 THEN sum(CASE WHEN is_rejected AND defect = 'signature' THEN ballots ELSE 0.0 END) END AS signature,
         CASE WHEN count(is_rejected) > 0 THEN sum(CASE WHEN is_rejected AND defect = 'unsigned' THEN ballots ELSE 0.0 END) END AS unsigned,
         CASE WHEN count(is_rejected) > 0 THEN sum(CASE WHEN is_rejected AND defect = 'envelope' THEN ballots ELSE 0.0 END) END AS envelope,
         CASE WHEN count(is_rejected) > 0 THEN 0.0 END AS other, CASE WHEN "State_Abbr" = 'NV' THEN count(days) END AS dated,
         round(share(count(*) FILTER (WHERE days <= -7), count(days)), 6) AS by_t7, round(share(count(*) FILTER (WHERE days <= -3), count(days)), 6) AS by_t3, round(share(count(*) FILTER (WHERE days <= -1), count(days)), 6) AS by_t1, round(share(count(*) FILTER (WHERE days <= 0), count(days)), 6) AS by_t0, round(share(count(*) FILTER (WHERE days > 0), count(days)), 6) AS after_t0,
         round(median(CAST(days_out AS DOUBLE)), 3) AS days_out,
         true AS is_primary_cycle_row
  FROM mail_ballots_by_status
  GROUP BY "Year", election_id, election_date, "State_Abbr", county_fips_2022, mail_channel, issuance_regime, source_granularity, source_dataset_id
  HAVING sum(CASE WHEN is_requested THEN ballots ELSE 0.0 END) > 0
), fl_flags AS (
  SELECT j."Year", coalesce(b.county_fips_2022, j.county_fips_2022) AS county_fips_2022,
         trim(replace(j."Jurisdiction_Name", ' COUNTY', '')) AS county_name,
         j.mail_trans_tot, j.mail_ret, j.mail_cure_tot, j.mail_cure_count, j.mail_inperprov, j.mail_count,
         j.mail_rej_tot, j.mail_undel, j.mail_spoil, j.mail_unret,
         j.mail_rej_late, j.mail_rej_postmark, j.mail_rej_nomatchsign, j.mail_rej_novotersign,
         j.mail_rej_nowitnsign, j.mail_rej_unofenvel, j.mail_rej_missballot, j.mail_rej_nosecrenvel,
         j.mail_rej_multballot, j.mail_rej_unsealenvel, j.mail_rej_noaddress, j.mail_rej_noreqdoc, j.mail_rej_noeosign,
         coalesce(regexp_like('mail_trans_tot', j.wrong_row), false) OR coalesce(regexp_like('mail_trans_tot', j.wrong_county), false) AS mail_trans_tot_off,
         coalesce(regexp_like('mail_ret', j.wrong_row), false) OR coalesce(regexp_like('mail_ret', j.wrong_county), false) AS mail_ret_off,
         coalesce(regexp_like('mail_cure_tot', j.wrong_row), false) OR coalesce(regexp_like('mail_cure_tot', j.wrong_county), false) AS mail_cure_tot_off,
         coalesce(regexp_like('mail_cure_count', j.wrong_row), false) OR coalesce(regexp_like('mail_cure_count', j.wrong_county), false) AS mail_cure_count_off,
         coalesce(regexp_like('mail_inperprov', j.wrong_row), false) OR coalesce(regexp_like('mail_inperprov', j.wrong_county), false) AS mail_inperprov_off,
         coalesce(regexp_like('mail_count', j.wrong_row), false) OR coalesce(regexp_like('mail_count', j.wrong_county), false) AS mail_count_off,
         coalesce(regexp_like('mail_rej_tot', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_tot', j.wrong_county), false) AS mail_rej_tot_off,
         coalesce(regexp_like('mail_undel', j.wrong_row), false) OR coalesce(regexp_like('mail_undel', j.wrong_county), false) AS mail_undel_off,
         coalesce(regexp_like('mail_spoil', j.wrong_row), false) OR coalesce(regexp_like('mail_spoil', j.wrong_county), false) AS mail_spoil_off,
         coalesce(regexp_like('mail_unret', j.wrong_row), false) OR coalesce(regexp_like('mail_unret', j.wrong_county), false) AS mail_unret_off,
         coalesce(regexp_like('mail_rej_late', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_late', j.wrong_county), false) AS mail_rej_late_off,
         coalesce(regexp_like('mail_rej_postmark', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_postmark', j.wrong_county), false) AS mail_rej_postmark_off,
         coalesce(regexp_like('mail_rej_nomatchsign', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_nomatchsign', j.wrong_county), false) AS mail_rej_nomatchsign_off,
         coalesce(regexp_like('mail_rej_novotersign', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_novotersign', j.wrong_county), false) AS mail_rej_novotersign_off,
         coalesce(regexp_like('mail_rej_nowitnsign', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_nowitnsign', j.wrong_county), false) AS mail_rej_nowitnsign_off,
         coalesce(regexp_like('mail_rej_unofenvel', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_unofenvel', j.wrong_county), false) AS mail_rej_unofenvel_off,
         coalesce(regexp_like('mail_rej_missballot', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_missballot', j.wrong_county), false) AS mail_rej_missballot_off,
         coalesce(regexp_like('mail_rej_nosecrenvel', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_nosecrenvel', j.wrong_county), false) AS mail_rej_nosecrenvel_off,
         coalesce(regexp_like('mail_rej_multballot', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_multballot', j.wrong_county), false) AS mail_rej_multballot_off,
         coalesce(regexp_like('mail_rej_unsealenvel', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_unsealenvel', j.wrong_county), false) AS mail_rej_unsealenvel_off,
         coalesce(regexp_like('mail_rej_noaddress', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_noaddress', j.wrong_county), false) AS mail_rej_noaddress_off,
         coalesce(regexp_like('mail_rej_noreqdoc', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_noreqdoc', j.wrong_county), false) AS mail_rej_noreqdoc_off,
         coalesce(regexp_like('mail_rej_noeosign', j.wrong_row), false) OR coalesce(regexp_like('mail_rej_noeosign', j.wrong_county), false) AS mail_rej_noeosign_off
  FROM jurisdictions j
  LEFT JOIN eavs_geo_bridge b ON b.eavs_row_id = j.eavs_row_id
  WHERE j."State_Abbr" = 'FL' AND j."Year" = 2024 AND coalesce(b.county_fips_2022, j.county_fips_2022) IS NOT NULL
), fl_clean AS (
  SELECT "Year", county_fips_2022, county_name,
         unless(mail_trans_tot_off, reported(mail_trans_tot)) AS mail_trans_tot,
         unless(mail_ret_off, reported(mail_ret)) AS mail_ret,
         unless(mail_cure_tot_off, reported(mail_cure_tot)) AS mail_cure_tot,
         unless(mail_cure_count_off, reported(mail_cure_count)) AS mail_cure_count,
         unless(mail_inperprov_off, reported(mail_inperprov)) AS mail_inperprov,
         unless(mail_count_off, reported(mail_count)) AS mail_count,
         unless(mail_rej_tot_off, reported(mail_rej_tot)) AS mail_rej_tot,
         unless(mail_undel_off, reported(mail_undel)) AS mail_undel,
         unless(mail_spoil_off, reported(mail_spoil)) AS mail_spoil,
         unless(mail_unret_off, reported(mail_unret)) AS mail_unret,
         unless(mail_rej_late_off, reported(mail_rej_late)) AS mail_rej_late,
         unless(mail_rej_postmark_off, reported(mail_rej_postmark)) AS mail_rej_postmark,
         unless(mail_rej_nomatchsign_off, reported(mail_rej_nomatchsign)) AS mail_rej_nomatchsign,
         unless(mail_rej_novotersign_off, reported(mail_rej_novotersign)) AS mail_rej_novotersign,
         unless(mail_rej_nowitnsign_off, reported(mail_rej_nowitnsign)) AS mail_rej_nowitnsign,
         unless(mail_rej_unofenvel_off, reported(mail_rej_unofenvel)) AS mail_rej_unofenvel,
         unless(mail_rej_missballot_off, reported(mail_rej_missballot)) AS mail_rej_missballot,
         unless(mail_rej_nosecrenvel_off, reported(mail_rej_nosecrenvel)) AS mail_rej_nosecrenvel,
         unless(mail_rej_multballot_off, reported(mail_rej_multballot)) AS mail_rej_multballot,
         unless(mail_rej_unsealenvel_off, reported(mail_rej_unsealenvel)) AS mail_rej_unsealenvel,
         unless(mail_rej_noaddress_off, reported(mail_rej_noaddress)) AS mail_rej_noaddress,
         unless(mail_rej_noreqdoc_off, reported(mail_rej_noreqdoc)) AS mail_rej_noreqdoc,
         unless(mail_rej_noeosign_off, reported(mail_rej_noeosign)) AS mail_rej_noeosign,
         mail_rej_late_off OR mail_rej_postmark_off AS late_blanked,
         mail_rej_nomatchsign_off AS signature_blanked,
         mail_rej_novotersign_off AS unsigned_blanked,
         mail_rej_nowitnsign_off OR mail_rej_unofenvel_off OR mail_rej_missballot_off OR mail_rej_nosecrenvel_off
           OR mail_rej_multballot_off OR mail_rej_unsealenvel_off OR mail_rej_noaddress_off
           OR mail_rej_noreqdoc_off OR mail_rej_noeosign_off AS envelope_blanked
  FROM fl_flags
), florida_eavs AS (
  SELECT "Year", concat("Year", '_general') AS election_id, CAST(election_day("Year") AS VARCHAR) AS election_date, 'FL' AS "State_Abbr",
         county_fips_2022, county_name,
         'mail_combined_unsplit' AS mail_channel, 'no_excuse_absentee' AS issuance_regime, 'eavs_section_c_county' AS source_granularity,
         concat('eavs_section_c_fl_', "Year", 'g') AS source_dataset_id,
         mail_trans_tot AS requested, mail_trans_tot AS issued, mail_trans_tot AS mailed,
         mail_ret AS returned, mail_cure_tot AS flagged, mail_cure_count AS cured,
         mail_inperprov AS substituted, mail_count AS counted, mail_rej_tot AS rejected,
         mail_undel AS undeliverable, mail_spoil AS spoiled, mail_unret AS outstanding,
         CAST(NULL AS DOUBLE) AS excluded_dropbox, CAST(NULL AS DOUBLE) AS excluded_uocava,
         CASE WHEN NOT late_blanked THEN coalesce(mail_rej_late, 0.0) + coalesce(mail_rej_postmark, 0.0) END AS late,
         CASE WHEN NOT signature_blanked THEN coalesce(mail_rej_nomatchsign, 0.0) END AS signature,
         CASE WHEN NOT unsigned_blanked THEN coalesce(mail_rej_novotersign, 0.0) END AS unsigned,
         CASE WHEN NOT envelope_blanked THEN coalesce(mail_rej_nowitnsign, 0.0) + coalesce(mail_rej_unofenvel, 0.0) + coalesce(mail_rej_missballot, 0.0) + coalesce(mail_rej_nosecrenvel, 0.0) + coalesce(mail_rej_multballot, 0.0) + coalesce(mail_rej_unsealenvel, 0.0) + coalesce(mail_rej_noaddress, 0.0) + coalesce(mail_rej_noreqdoc, 0.0) + coalesce(mail_rej_noeosign, 0.0) END AS envelope,
         0.0 AS other, CAST(NULL AS BIGINT) AS dated,
         CAST(NULL AS DOUBLE) AS by_t7, CAST(NULL AS DOUBLE) AS by_t3, CAST(NULL AS DOUBLE) AS by_t1, CAST(NULL AS DOUBLE) AS by_t0, CAST(NULL AS DOUBLE) AS after_t0, CAST(NULL AS DOUBLE) AS days_out,
         true AS is_primary_cycle_row
  FROM fl_clean
), florida AS (
  SELECT "Year", election_number, concat("Year", '_fl_daily_', election_number) AS election_id, county_fips_2022, min(county_name) AS county_name,
         min(regexp_replace(election_date, '^([0-9]{2})/([0-9]{2})/([0-9]{4}).*$', '$3-$1-$2')) AS election_date,
         coalesce(sum(grand_total) FILTER (WHERE upper(stat_type) LIKE '%VOTED VOTE-BY-MAIL%'), 0.0) AS voted,
         coalesce(sum(grand_total) FILTER (WHERE upper(stat_type) LIKE '%PROVIDED%'), 0.0) AS outstanding
  FROM florida_mail_ballots
  GROUP BY "Year", election_number, county_fips_2022
), pa_dos AS (
  SELECT *, concat("Year", '_', lower(coalesce(election_type, 'primary'))) AS election_id
  FROM pennsylvania_mail_totals
)
SELECT * FROM counted
UNION ALL
SELECT "Year", concat("Year", '_general'), election_date, 'NC', county_fips_2022, county_name, mail_channel, 'no_excuse_absentee', 'ballot_level_panel',
       concat('nc_absentee_', "Year", 'g_reingested'), ballots_requested, ballots_sent, ballots_sent AS mailed, ballots_returned, ballots_flagged_defect, ballots_cured,
       coalesce(ballots_substituted_in_person, 0.0), ballots_accepted, ballots_rejected_total, ballots_undeliverable, ballots_spoiled_or_cancelled, NULL, 0.0, 0.0,
       rej_postal_late, rej_signature_mismatch, rej_signature_missing, rej_envelope_objective, rej_other_admin, returned_with_dates,
       share_arrived_by_t7, share_arrived_by_t3, share_arrived_by_t1, share_arrived_by_t0, share_arrived_post_eday, median_send_to_return_days, true
FROM north_carolina_mail_ballots
UNION ALL
-- PA SURE (`counted`) takes precedence over PA DOS when both cover the same (Year, election_id).
SELECT d."Year", d.election_id, CASE WHEN d."Year" = 2026 AND lower(coalesce(d.election_type, 'primary')) = 'primary' THEN '2026-05-19' END,
       'PA', d.county_fips_2022, d.county_name, 'mail_combined_unsplit', 'no_excuse_absentee', 'county_admin_aggregate',
       concat('pa_dos_mail_summary_', d."Year", '_', lower(coalesce(d.election_type, 'primary'))), d.total_ballots, d.total_ballots AS issued, d.total_ballots AS mailed, d.returned_ballots, NULL, NULL, NULL,
       d.recorded_ballots, CAST(NULL AS DOUBLE), NULL, d.cancelled_ballots, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
       NULL, NULL, NULL, NULL, NULL, NULL, NULL, true
FROM pa_dos d
WHERE NOT EXISTS (SELECT 1 FROM counted c WHERE c."State_Abbr" = 'PA' AND c."Year" = d."Year" AND c.election_id = d.election_id)
UNION ALL
SELECT * FROM florida_eavs
UNION ALL
-- FL EAVS takes precedence over daily snapshots if (Year, election_id or election_date) collides; same-year specials stay secondary.
SELECT f."Year", f.election_id, f.election_date, 'FL', f.county_fips_2022, f.county_name, 'mail_combined_unsplit', 'no_excuse_absentee',
       'county_admin_aggregate', concat('fl_daily_vbm_ev_', f.election_number), f.voted + f.outstanding, f.voted + f.outstanding AS issued, f.voted + f.outstanding AS mailed, f.voted, NULL, NULL, NULL,
       NULL, NULL, NULL, NULL, f.outstanding, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
       NOT EXISTS (SELECT 1 FROM florida_eavs fe WHERE fe."Year" = f."Year")
FROM florida f
WHERE NOT EXISTS (SELECT 1 FROM florida_eavs e WHERE e."Year" = f."Year" AND (e.election_id = f.election_id OR e.election_date = f.election_date))
UNION ALL
-- CA VoteCal does not report flagged-for-cure ballots separately from final rejections.
SELECT c."Year", concat(c."Year", '_', c.election), CAST(e.election_date AS VARCHAR), 'CA', c.county_fips_2022, upper(c.county_name),
       'mail_combined_unsplit', 'universal_mail', 'county_admin_aggregate', concat('ca_votecal_15377_', e.label), reported(vbm_issued), reported(vbm_issued) AS issued,
       reported(vbm_issued) AS mailed, reported(vbm_returned), CAST(NULL AS DOUBLE), NULL, NULL, reported(vbm_accepted), reported(vbm_rejected) AS rejected, NULL, NULL,
       greatest(0.0, reported(vbm_issued) - reported(vbm_returned)), NULL, NULL, coalesce(reported(rej_not_received_on_time), 0.0), coalesce(reported(rej_non_matching_signature), 0.0), coalesce(reported(rej_no_voter_signature), 0.0),
       coalesce(reported(rej_ballot_missing_from_envelope), 0.0) + coalesce(reported(rej_multiple_ballots_in_envelope), 0.0) + coalesce(reported(rej_missing_or_incorrect_address), 0.0) + coalesce(reported(rej_no_id_provided), 0.0),
       coalesce(reported(rej_voter_already_voted), 0.0) + coalesce(reported(rej_contact_county_other), 0.0), NULL, NULL, NULL, NULL, NULL, NULL, NULL, true
FROM california_mail_ballots c
LEFT JOIN mail_elections e ON e."State_Abbr" = 'CA' AND e.election_id = concat(c."Year", '_', c.election)
