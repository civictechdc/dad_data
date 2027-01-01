-- Mail ballots in the four states that list each ballot, or count ballots by status, in one shape.
-- Every row says what happened to its ballots. An empty answer means the state doesn't say.
WITH nevada AS (
  -- Read Washoe County from the zero-PII k >= 11 mirror instead of unshared voter-level rows.
  -- Suppressed cells (k_suppressed = true or ALL_SUPPRESSED) stay NULL so totals never sum hidden counts.
  SELECT coalesce(n.ballot_status, '') AS status,
         coalesce(n.voting_method, '') AS method,
         n.election,
         -- An unknown method can include any channel. Mark the election before
         -- removing unclassified methods. A known method only masks its own channel.
         coalesce(n.ballot_status, '') = 'ALL_SUPPRESSED'
           OR bool_or(coalesce(n.voting_method, '') = 'ALL_SUPPRESSED')
                OVER (PARTITION BY n.election, n.county_fips_2022) AS is_all_suppressed,
         coalesce(n.county_fips_2022, '32031') AS county_fips_2022,
         CASE WHEN NOT coalesce(n.k_suppressed, false)
                   AND n.distinct_voters NOT BETWEEN 1 AND 10
                   AND coalesce(n.voting_method, '') <> 'ALL_SUPPRESSED'
                   AND coalesce(n.ballot_status, '') <> 'ALL_SUPPRESSED'
              THEN CAST(n.distinct_voters AS DOUBLE) END AS ballots,
         coalesce(n.ballot_status, '') NOT IN ('', 'Voted In Person', 'Canceled', 'Created but not yet Mailed', 'Queued') AS was_mailed,
         coalesce(n.ballot_status, '') IN ('Signature Cure Needed', 'Contact County Clerk', 'Rejected') AS was_flagged,
         -- An election whose file gives no number of rejected ballots, or hides a small or rolled-up one, doesn't say that there were none.
         min(CASE WHEN n.ballot_status = 'Rejected' THEN CASE WHEN n.k_suppressed THEN 0 ELSE 1 END
                  WHEN n.ballot_status = 'ALL_SUPPRESSED' AND n.k_suppressed THEN 0 END) OVER (PARTITION BY n.election) = 1 AS gives_rejected
  FROM nv_washoe_mail_k11_rollup n
), nevada_channels AS (
  SELECT n.*, coalesce(e."Year", TRY_CAST(left(n.election, 4) AS BIGINT)) AS "Year", e.election_date,
         method = 'Surrendered_In_Person' OR status = 'Surrendered and Voted in Person' AS voted_in_person,
         CASE WHEN method = 'Drop Box' THEN 'drop box'
              WHEN method IN ('Mail_UOCAVA', 'EASE Military Domestic', 'EASE Military Overseas', 'EASE Overseas Citizen') THEN 'uocava_mail'
              WHEN method IN ('Mail', 'Surrendered_In_Person') THEN 'domestic_mail'
              WHEN method IN ('EASE ADA', 'EASE Tribal Member', 'Email') THEN 'electronic_accessible_other' END AS channel
  FROM nevada n
  LEFT JOIN mail_elections e ON e."State_Abbr" = 'NV' AND e.label = n.election
), nevada_ballots AS (
  SELECT 'NV' AS "State_Abbr", "Year", election AS election_id, CAST(election_date AS VARCHAR) AS election_date, county_fips_2022, 'WASHOE' AS county_name,
         is_all_suppressed, channel AS mail_channel, 'universal_mail' AS issuance_regime, 'county_k11_aggregate' AS source_granularity,
         concat('nv_washoe_mail_k11_', election) AS source_dataset_id, ballots, true AS is_requested, true AS is_issued, was_mailed AS is_mailed,
         NOT voted_in_person AND status IN ('Accepted', 'Rejected', 'Signature Cure Needed', 'Contact County Clerk', 'Returned', 'Received', 'Under Review') AS is_returned,
         NOT voted_in_person AND was_flagged AS is_flagged,
         NOT voted_in_person AND status IN ('Signature Cure Needed', 'Contact County Clerk') AS is_cure_pending,
         CAST(NULL AS BOOLEAN) AS is_cured,
         voted_in_person AS is_substituted, NOT voted_in_person AND status = 'Accepted' AS is_counted,
         CASE WHEN gives_rejected THEN NOT voted_in_person AND status = 'Rejected' END AS is_rejected,
         NOT voted_in_person AND status = 'Returned Undeliverable' AS is_undeliverable, NOT voted_in_person AND status = 'Canceled' AS is_spoiled,
         CAST(NULL AS BOOLEAN) AS is_cancelled_other,
         CAST(NULL AS BOOLEAN) AS is_outstanding, false AS is_excluded_dropbox, false AS is_excluded_uocava, CAST(NULL AS VARCHAR) AS defect,
         CAST(NULL AS BIGINT) AS days, CAST(NULL AS BIGINT) AS days_out
  FROM nevada_channels
  WHERE channel IS NOT NULL
), maine AS (
  SELECT "Year", coalesce(county_fips_2022, '23000') AS county_fips_2022, ballot_count AS ballots,
         upper(coalesce(rec_type, '')) AS returned_by, upper(coalesce(issued_type, '')) AS issued_by, upper(coalesce(ballot_status, '')) AS status,
         upper(coalesce(rejection_reason, '')) AS reason,
         upper(coalesce(rec_type, '')) = 'EL' OR upper(coalesce(issued_type, '')) IN ('EL', 'FWAB') OR upper(coalesce(req_type, '')) = 'FPCA'
           OR upper(coalesce(ballot_type, '')) = 'FW' AS is_uocava
  FROM maine_ballots_by_county
), maine_ballots AS (
  SELECT m.*, regexp_replace(c.county_name, '(?i) County$', '') AS county_name, returned_by IN ('MA', 'EL') AS came_back,
         returned_by IN ('MA', 'EL') AND status = 'REJ' AND reason NOT IN ('BRU', 'VIP', 'SBR', 'LDB') AS was_rejected
  FROM maine m
  LEFT JOIN dim_county_2022 c ON c.county_fips_2022 = m.county_fips_2022
), georgia AS (
  SELECT "Year", coalesce(county_fips_2022, '13000') AS county_fips_2022, county_name, voter_count AS ballots,
         upper(ballot_style) = 'ELECTRONIC BALLOT DELIVERY' AS is_uocava, upper(coalesce(ballot_status, '')) AS status, upper(coalesce(status_reason, '')) AS reason
  FROM georgia_mail_ballots
  WHERE upper(ballot_style) IN ('ABSENTEE BY MAIL', 'ELECTRONIC BALLOT DELIVERY')
), pennsylvania AS (
  SELECT "Year", county_fips_2022, county_name, ballots, upper(application) LIKE 'DECL%' AS was_declined, upper(status) AS status,
         CASE WHEN upper(status) <> 'CANCELLED' THEN 'none'
              WHEN regexp_like(upper(reason), 'UNDELIVERABLE|UND BATCH') THEN 'undeliverable'
              WHEN regexp_like(upper(reason), 'REPLACED|LABEL CANCELLED|VOTER CANCELLED') THEN 'spoiled'
              WHEN regexp_like(upper(reason), 'AFTER DEADLINE|NO SIGNATURE|NO SECRECY ENVELOPE|INCORRECT DATE|NO DATE|NO ID|VOTE CHALLENGED') THEN 'rejected'
              ELSE 'cancelled_other' END AS cancellation, reason
  FROM pa_mail_ballots_by_status
), state_ballots AS (
  SELECT 'ME' AS "State_Abbr", "Year", county_fips_2022, county_name, CASE WHEN is_uocava THEN 'uocava_mail' ELSE 'domestic_mail' END AS mail_channel,
         concat('me_absentee_summary_', "Year", 'g') AS source_dataset_id, ballots, true AS is_requested, true AS is_issued,
         came_back AND status IN ('ACT', 'ACU', 'ACH', 'RNC') OR was_rejected AS is_returned,
         came_back AND status IN ('ACU', 'ACH', 'RNC') OR was_rejected AS is_flagged,
         CAST(NULL AS BOOLEAN) AS is_cure_pending,
         came_back AND status = 'ACU' AS is_cured, reason = 'VIP' AS is_substituted,
         came_back AND status IN ('ACT', 'ACU', 'ACH') AS is_counted, was_rejected AS is_rejected, reason = 'BRU' AS is_undeliverable, reason IN ('SBR', 'LDB') AS is_spoiled,
         CAST(NULL AS BOOLEAN) AS is_cancelled_other,
         NOT came_back AND reason IN ('BND', 'VDR', '') AS is_outstanding, false AS is_excluded_dropbox, false AS is_excluded_uocava,
         CASE WHEN reason IN ('RAD', 'BND') THEN 'late' WHEN reason = 'SNR' THEN 'signature' WHEN reason = 'ENS' THEN 'unsigned'
              WHEN reason IN ('CBI', 'CNC') THEN 'envelope' ELSE 'other' END AS defect
  FROM maine_ballots
  WHERE is_uocava OR returned_by = 'MA' OR (issued_by = 'MV' AND returned_by = '')
  UNION ALL
  -- Drop box and overseas ballots, which are counted next to domestic mail but not in it.
  SELECT 'ME', "Year", county_fips_2022, county_name, 'domestic_mail', concat('me_absentee_summary_', "Year", 'g'), ballots,
         NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, returned_by = 'DB', is_uocava AND returned_by <> '', NULL
  FROM maine_ballots
  WHERE returned_by = 'DB' OR (is_uocava AND returned_by IN ('MA', 'EL', 'DV', 'IF', 'TP'))
  UNION ALL
  SELECT 'GA', "Year", county_fips_2022, county_name, CASE WHEN is_uocava THEN 'uocava_mail' ELSE 'domestic_mail' END, concat('ga_absentee_', "Year", 'g_county_summary'),
         ballots, true, NOT (status = '' AND regexp_like(reason, 'APPLICATION REJECTED|CURE PENDING')), status IN ('A', 'R'), status = 'R',
         status = '' AND regexp_like(reason, 'CURE PENDING'), NULL,
         status = 'C' AND reason LIKE '%SURRENDER%', status = 'A', status = 'R', status = 'C' AND reason LIKE '%UNDELIVERED%',
         status = 'S' OR (status = 'C' AND NOT regexp_like(reason, 'UNDELIVERED|SURRENDER')), CAST(NULL AS BOOLEAN), status = 'I', NULL, false, mail_defect(reason)
  FROM georgia
  UNION ALL
  -- PA SURE records cancelled reasons; only explicit rejection tokens count as rejected, not CANC - OTHER.
  SELECT 'PA', "Year", county_fips_2022, county_name, 'mail_combined_unsplit', concat('pa_sure_mail_status_reasons_', "Year", 'g'),
         ballots, true, NOT was_declined, status = 'VOTE RECORDED' OR cancellation = 'rejected', cancellation = 'rejected', CAST(NULL AS BOOLEAN), NULL, NULL,
         status = 'VOTE RECORDED', cancellation = 'rejected', cancellation = 'undeliverable', cancellation = 'spoiled', cancellation = 'cancelled_other', status = 'PENDING', NULL, NULL, mail_defect(reason)
  FROM pennsylvania
), disclosure AS (
  -- The three files count individual ballots, even where the source grouped
  -- them first. A zero cannot protect a positive cell. Hide ties together.
  SELECT *, min(CASE WHEN ballots > 0 THEN ballots END) OVER channel AS smallest,
         min(CASE WHEN ballots >= 11 THEN ballots END) OVER channel AS companion,
         count(*) OVER channel - count(ballots) OVER channel AS already_hidden,
         -- Per-county raw sums before hiding, so an inconsistent hidden county cannot pass as consistent.
         sum(CASE WHEN is_issued THEN ballots ELSE 0.0 END) OVER channel AS county_mailed,
         sum(CASE WHEN is_returned THEN ballots ELSE 0.0 END) OVER channel AS county_returned,
         sum(CASE WHEN is_counted THEN ballots ELSE 0.0 END) OVER channel AS county_counted,
         sum(CASE WHEN is_rejected THEN ballots ELSE 0.0 END) OVER channel AS county_rejected,
         -- The whole state, added up before we hide any county. A file that hides some itself gives no such total.
         count(*) OVER whole_state = count(ballots) OVER whole_state AS is_whole,
         sum(CASE WHEN is_issued THEN ballots ELSE 0.0 END) OVER whole_state AS all_mailed,
         sum(CASE WHEN is_returned THEN ballots ELSE 0.0 END) OVER whole_state AS all_returned,
         sum(CASE WHEN is_counted THEN ballots ELSE 0.0 END) OVER whole_state AS all_counted,
         sum(CASE WHEN is_rejected THEN ballots ELSE 0.0 END) OVER whole_state AS all_rejected
  FROM state_ballots
  WINDOW channel AS (PARTITION BY "State_Abbr", "Year", county_fips_2022, mail_channel),
         whole_state AS (PARTITION BY "State_Abbr", "Year", mail_channel)
), protected AS (
  SELECT *, (ballots IS NULL OR (ballots > 0 AND ballots < 11)
          OR ((smallest < 11 OR already_hidden > 0) AND ballots = companion)) IS TRUE AS hide,
         CASE WHEN is_whole THEN bool_and(
           (county_returned > county_mailed
            OR county_counted > county_returned
            OR county_rejected > county_returned
            OR county_counted + county_rejected > county_returned
            OR county_mailed < 0 OR county_returned < 0 OR county_counted < 0 OR county_rejected < 0) IS NOT TRUE
         ) OVER (PARTITION BY "State_Abbr", "Year", mail_channel) END AS state_counts_fit
  FROM disclosure
), classified AS (
SELECT "State_Abbr", "Year", election_id, election_date, county_fips_2022, county_name, CASE WHEN mail_channel = 'drop box' THEN 'domestic_mail' ELSE mail_channel END AS mail_channel,
       issuance_regime, source_granularity, source_dataset_id, ballots, is_requested, is_issued, is_mailed, is_returned, is_flagged, is_cure_pending, is_cured, is_substituted, is_counted,
       is_rejected, is_undeliverable, is_spoiled, is_cancelled_other, is_outstanding, is_excluded_dropbox, is_excluded_uocava, defect, CASE WHEN is_returned THEN days END AS days, CASE WHEN is_returned AND days IS NOT NULL THEN days_out END AS days_out, is_all_suppressed,
       CAST(NULL AS DOUBLE) AS state_mailed, CAST(NULL AS DOUBLE) AS state_returned, CAST(NULL AS DOUBLE) AS state_counted, CAST(NULL AS DOUBLE) AS state_rejected, CAST(NULL AS BOOLEAN) AS state_counts_fit
FROM nevada_ballots
WHERE mail_channel <> 'drop box'
UNION ALL
SELECT "State_Abbr", "Year", election_id, election_date, county_fips_2022, county_name, 'domestic_mail', issuance_regime, source_granularity, source_dataset_id, ballots,
       NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, mail_channel = 'drop box', mail_channel = 'uocava_mail', NULL, NULL, NULL, is_all_suppressed, NULL, NULL, NULL, NULL, NULL
FROM nevada_ballots
WHERE mail_channel = 'drop box' OR (mail_channel = 'uocava_mail' AND is_returned)
UNION ALL
SELECT "State_Abbr", "Year", concat("Year", '_general'), CAST(election_day("Year") AS VARCHAR), county_fips_2022, upper(coalesce(county_name, 'STATEWIDE_UNASSIGNED')), mail_channel,
       'no_excuse_absentee', 'ballot_level_panel', source_dataset_id,
       CASE WHEN NOT hide THEN ballots END,
       is_requested, is_issued, is_issued AS is_mailed, is_returned, is_flagged, is_cure_pending, is_cured, is_substituted,
       is_counted, is_rejected, is_undeliverable, is_spoiled, is_cancelled_other, is_outstanding, is_excluded_dropbox, is_excluded_uocava, defect, NULL, NULL, false AS is_all_suppressed,
       CASE WHEN is_whole THEN all_mailed END, CASE WHEN is_whole THEN all_returned END, CASE WHEN is_whole THEN all_counted END, CASE WHEN is_whole THEN all_rejected END, state_counts_fit
FROM protected
), channels AS (
  -- Domestic exclusions can repeat overseas returns. Either channel also
  -- reveals the other by subtraction when a combined count is available.
  SELECT *, bool_or(mail_channel = 'uocava_mail') OVER election
         AND bool_or(mail_channel = 'domestic_mail') OVER election
         AND bool_or(mail_channel IN ('domestic_mail', 'uocava_mail')
                     AND (ballots IS NULL OR is_all_suppressed)) OVER election AS hide_pair
  FROM classified
  WINDOW election AS (PARTITION BY "State_Abbr", "Year", election_id, county_fips_2022)
)
SELECT "State_Abbr", "Year", election_id, election_date, county_fips_2022, county_name, mail_channel,
       issuance_regime, source_granularity, source_dataset_id,
       CASE WHEN NOT hide_pair OR mail_channel NOT IN ('domestic_mail', 'uocava_mail') THEN ballots END AS ballots,
       is_requested, is_issued, is_mailed, is_returned, is_flagged, is_cure_pending, is_cured, is_substituted,
       is_counted, is_rejected, is_undeliverable, is_spoiled, is_cancelled_other, is_outstanding, is_excluded_dropbox,
       is_excluded_uocava, defect, days, days_out, is_all_suppressed,
       state_mailed, state_returned, state_counted, state_rejected, state_counts_fit
FROM channels
