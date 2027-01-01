-- Mail ballots from the states' own files: sent, returned, accepted, rejected and fixed by the
-- voter. Primaries are left out when the file also has the general election.
WITH north_carolina AS (
  SELECT "Year", county_fips_2022, ballots, upper(coalesce(status, '')) AS status
  FROM nc_mail
  WHERE upper(request) = 'MAIL'
), wisconsin AS (
  -- The file has a row per day. Keep the last.
  SELECT *, TRY_CAST(left(as_of_date, 4) AS BIGINT) AS year,
         row_number() OVER (PARTITION BY left(as_of_date, 4), county_fips_2022 ORDER BY as_of_date DESC NULLS LAST) AS choice
  FROM wi_mail
), files AS (
  SELECT 'ca_votecal' AS source, 'ca_votecal_vbm' AS channel, "Year", county_fips_2022, election, vbm_issued AS sent, vbm_returned AS returned,
         vbm_accepted AS accepted, vbm_rejected AS rejected, CAST(NULL AS DOUBLE) AS cured
  FROM california_mail_ballots
  UNION ALL
  -- Carry a missing sent count into hidden_status only for the affected election.
  SELECT 'pa_dos_mail', 'pa_dos_mail', "Year", county_fips_2022, election,
         CASE WHEN cancelled_ballots IS NULL OR cancelled_ballots BETWEEN 1 AND 10
                OR returned_ballots - recorded_ballots BETWEEN 1 AND 10 THEN NULL ELSE total_ballots END,
         returned_ballots, recorded_ballots, NULL, NULL
  FROM pennsylvania_mail_totals
  UNION ALL
  -- Pennsylvania's other file, for the years that its results file doesn't have. It counts requests
  -- and returned ballots, not ballots sent.
  SELECT 'pa_sure_mail', 'pa_sure_mail', r."Year", r.county_fips_2022, NULL, NULL, r.returned, NULL, NULL, NULL
  FROM pennsylvania_mail_requests r LEFT ANTI JOIN pennsylvania_mail_totals p ON p."Year" = r."Year"
  UNION ALL SELECT 'nv_vivid', 'nv_vivid_mail_cure', "Year", county_fips_2022, NULL, sent, returned, accepted, rejected, cured FROM nv_mail
  UNION ALL SELECT 'ut_master', 'counted_mail_dropbox', "Year", county_fips_2022, election, NULL, NULL, accepted,
         CASE WHEN coalesce(not_cured, not_curable) IS NOT NULL THEN coalesce(not_cured, 0.0) + coalesce(not_curable, 0.0) END,
         CASE WHEN challenged IS NOT NULL AND not_cured IS NOT NULL THEN greatest(challenged - not_cured, 0.0) END
  FROM ut_mail
  UNION ALL SELECT 'or_multnomah', 'or_multnomah_returns', "Year", county_fips_2022, NULL, NULL, returned, NULL, NULL, NULL FROM or_mail
  UNION ALL SELECT 'nc_absentee', 'mail_incl_uocava', "Year", county_fips_2022, NULL, ballots,
         CASE WHEN is_returned_flag THEN ballots ELSE 0.0 END, CASE WHEN is_accepted THEN ballots ELSE 0.0 END,
         CASE WHEN is_rejected THEN ballots ELSE 0.0 END,
         CASE WHEN is_accepted AND status LIKE '%CURED%' THEN ballots ELSE 0.0 END
  FROM (
    SELECT *, status LIKE 'ACCEPTED%' AS is_accepted,
           -- Exclude pending/cure-pending/review rows rather than treating every non-accepted return as rejected.
           is_returned_flag AND NOT (status LIKE 'ACCEPTED%')
             AND NOT regexp_like(status, 'PENDING|UNDER REVIEW|SPOILED-EV|SPOILED - EV|^(BALLOT )?RECEIVED(\s*-\s*(PENDING|UNDER REVIEW))?$')
             AND regexp_like(status, 'REJECTED|DISAPPROVED|NOT ACCEPTED|AFTER DEADLINE|LATE|SIGNATURE|WITNESS|ASSISTANT|ENVELOPE|PHOTO ID|NO ID|ID NOT PROVIDED|ID EXCEPTION|NOTARIZ|NOTARY|AFFIDAVIT|NO TIME FOR CURE|NOT CURED|UNCURED|CURE REJECTED|NONCOMPLIANT|E-TRANSMISSION|CONFLICT|WRONG VOTER|DECEASED|FELON|MOVED|INELIGIBLE|FAILED VERIFICATION|NOT REGISTERED') AS is_rejected
    FROM (
      SELECT *, status LIKE 'ACCEPTED%' OR NOT (status IN ('', 'UNKNOWN', 'PENDING', 'NOT RETURNED')
               OR regexp_like(status, 'UNDELIVERABLE|SPOILED|CANCELLED|CANCELED|NOT VOTED|DUPLICATE|APPLICATION REJECTED')) AS is_returned_flag
      FROM north_carolina
    ) nc_flags
  ) n
  UNION ALL SELECT 'ga_absentee', 'ga_absentee_summary', "Year", county_fips_2022, NULL,
         CASE WHEN NOT (upper(coalesce(ballot_status, '')) = ''
                        AND regexp_like(upper(coalesce(status_reason, '')), 'APPLICATION REJECTED|CURE PENDING'))
              THEN coalesce(voter_count, 0.0) ELSE 0.0 END, NULL,
         CASE WHEN regexp_like(upper(ballot_status), 'ACCEPT|^A$') THEN coalesce(voter_count, 0.0) ELSE 0.0 END,
         CASE WHEN regexp_like(upper(ballot_status), 'REJECT|^R$') THEN coalesce(voter_count, 0.0) ELSE 0.0 END, NULL
  FROM georgia_mail_ballots
  WHERE county_fips_2022 IS NOT NULL
    AND upper(ballot_style) IN ('ABSENTEE BY MAIL', 'ELECTRONIC BALLOT DELIVERY')
  UNION ALL SELECT 'oh_absentee', 'oh_absentee_summary', "Year", county_fips_2022, NULL,
         CAST(is_sent AS INT) * ballots, CAST(is_returned AS INT) * ballots, NULL, NULL, NULL
  FROM oh_mail
  UNION ALL SELECT 'wi_absentee', 'wi_absentee_county', year, county_fips_2022, NULL, sent, returned, NULL, NULL, NULL
  FROM wisconsin WHERE choice = 1
  UNION ALL SELECT 'me_absentee', 'me_absentee_summary', "Year", county_fips_2022, NULL,
         CASE WHEN upper(coalesce(rec_type, '')) IN ('MA', 'EL')
                   OR (upper(coalesce(issued_type, '')) = 'MV' AND upper(coalesce(rec_type, '')) = '')
              THEN coalesce(ballot_count, 0.0) ELSE 0.0 END,
         CASE WHEN upper(coalesce(rec_type, '')) IN ('MA', 'EL')
                   AND (regexp_like(upper(ballot_status), '^(ACT|ACU|ACH|RNC)$|ACC')
                        OR (upper(coalesce(ballot_status, '')) = 'REJ'
                            AND upper(coalesce(rejection_reason, '')) NOT IN ('BRU', 'VIP', 'SBR', 'LDB')))
              THEN coalesce(ballot_count, 0.0) ELSE 0.0 END,
         CASE WHEN upper(coalesce(rec_type, '')) IN ('MA', 'EL')
                   AND regexp_like(upper(ballot_status), '^(ACT|ACU|ACH)$|ACC')
              THEN coalesce(ballot_count, 0.0) ELSE 0.0 END,
         CASE WHEN upper(coalesce(rec_type, '')) IN ('MA', 'EL')
                   AND upper(coalesce(ballot_status, '')) = 'REJ'
                   AND upper(coalesce(rejection_reason, '')) NOT IN ('BRU', 'VIP', 'SBR', 'LDB')
              THEN coalesce(ballot_count, 0.0) ELSE 0.0 END, NULL
  FROM maine_ballots_by_county
  WHERE county_fips_2022 IS NOT NULL
    AND (upper(coalesce(rec_type, '')) IN ('MA', 'EL')
         OR (upper(coalesce(issued_type, '')) = 'MV' AND upper(coalesce(rec_type, '')) = ''))
  UNION ALL SELECT 'wa_sos', 'wa_sos_all_mail_reconciliation', "Year", county_fips_2022, election, NULL, returned, accepted, rejected, NULL
  FROM wa_mail
  -- These counties still had polling places, and the state's file adds their ballots to those by mail.
  WHERE NOT ("Year" = 2008 AND county_fips_2022 IN ('53033', '53053') OR "Year" = 2010 AND county_fips_2022 = '53053')
  -- New Jersey says how many votes came by mail, not how many ballots it sent or rejected.
  UNION ALL SELECT 'nj_vote_by_mail', 'vbm_historical_chart', "Year", county_fips_2022, election, NULL, NULL, accepted, NULL, NULL
  FROM nj_mail WHERE accepted IS NOT NULL
), sensitive_counties AS (
  SELECT DISTINCT "Year", county_fips_2022, 'ga_absentee' AS source
  FROM georgia_mail_ballots
  WHERE upper(ballot_style) IN ('ABSENTEE BY MAIL', 'ELECTRONIC BALLOT DELIVERY')
    AND (voter_count IS NULL OR voter_count BETWEEN 1 AND 10)
  UNION ALL
  SELECT DISTINCT "Year", county_fips_2022, 'me_absentee'
  FROM maine_ballots_by_county
  WHERE ballot_count IS NULL OR ballot_count BETWEEN 1 AND 10
), ranked AS (
  SELECT *, election_kind(election) AS kind, min(election_kind(election)) OVER (PARTITION BY source, "Year") AS best FROM files
), totals AS (
  SELECT r."Year", r.county_fips_2022, r.source, r.channel, s.source IS NOT NULL AS hidden_county,
         bool_or(r.sent IS NULL) AS hidden_status,
         sum(sent) AS sent, sum(returned) AS returned, sum(accepted) AS accepted,
         sum(rejected) AS rejected, sum(cured) AS cured
  FROM ranked r
  LEFT JOIN sensitive_counties s ON s."Year" = r."Year" AND s.county_fips_2022 = r.county_fips_2022 AND s.source = r.source
  WHERE kind = best
  GROUP BY r."Year", r.county_fips_2022, r.source, r.channel, s.source
), funnel AS (
  -- North Carolina's other table. It splits the same general-election ballots into domestic and overseas.
  SELECT "Year", county_fips_2022, 'nc_absentee' AS source,
         bool_or(requested IS NULL) AS hides_requested,
         bool_or(mailed IS NULL) AS hides_sent,
         bool_or(returned IS NULL OR counted IS NULL OR rejected IS NULL) AS hides_outcome,
         bool_or(cured IS NULL) AS hides_cured,
         CASE WHEN NOT bool_or(requested IS NULL) THEN sum(requested) END AS requested,
         CASE WHEN NOT bool_or(mailed IS NULL) THEN sum(mailed) END AS sent,
         CASE WHEN NOT bool_or(returned IS NULL) THEN sum(returned) END AS returned,
         CASE WHEN NOT bool_or(counted IS NULL) THEN sum(counted) END AS accepted,
         CASE WHEN NOT bool_or(rejected IS NULL) THEN sum(rejected) END AS rejected,
         CASE WHEN NOT bool_or(cured IS NULL) THEN sum(cured) END AS cured,
         sum(requested) FILTER (WHERE lower(coalesce(mail_channel, '')) = 'domestic_mail') AS dom_requested,
         sum(mailed) FILTER (WHERE lower(coalesce(mail_channel, '')) = 'domestic_mail') AS dom_sent,
         sum(returned) FILTER (WHERE lower(coalesce(mail_channel, '')) = 'domestic_mail') AS dom_returned,
         sum(counted) FILTER (WHERE lower(coalesce(mail_channel, '')) = 'domestic_mail') AS dom_accepted,
         sum(rejected) FILTER (WHERE lower(coalesce(mail_channel, '')) = 'domestic_mail') AS dom_rejected,
         sum(cured) FILTER (WHERE lower(coalesce(mail_channel, '')) = 'domestic_mail') AS dom_cured
  FROM mail_ballot_totals
  WHERE "State_Abbr" = 'NC' AND ends_with(lower(coalesce(election_id, '')), '_general')
  GROUP BY "Year", county_fips_2022
), sent_checked AS (
  SELECT t.*,
         f.requested AS funnel_requested, f.sent AS funnel_sent,
         f.returned AS funnel_returned, f.accepted AS funnel_accepted,
         f.rejected AS funnel_rejected, f.cured AS funnel_cured,
         f.dom_requested, f.dom_sent, f.dom_returned, f.dom_accepted, f.dom_rejected, f.dom_cured,
         coalesce(f.hides_outcome, false) AS hides_outcome,
         coalesce(f.hides_cured, false) AS hides_cured,
         hidden_county
           OR (t.source = 'pa_dos_mail' AND (hidden_status OR (t.sent BETWEEN 1 AND 10) IS TRUE))
           OR (t.source = 'nc_absentee' AND (
                hidden_status OR (t.sent BETWEEN 1 AND 10) IS TRUE
                OR coalesce(f.hides_sent, false) OR coalesce(f.hides_requested, false)
                OR (abs(t.sent - f.sent) BETWEEN 1 AND 10) IS TRUE
                OR (abs(t.sent - f.requested) BETWEEN 1 AND 10) IS TRUE
                OR (abs(t.sent - f.returned) BETWEEN 1 AND 10) IS TRUE
                OR (abs(t.sent - f.accepted) BETWEEN 1 AND 10) IS TRUE
                OR (abs(t.sent - f.dom_sent) BETWEEN 1 AND 10) IS TRUE
                OR (abs(t.sent - f.dom_requested) BETWEEN 1 AND 10) IS TRUE
                OR (abs(t.sent - f.dom_returned) BETWEEN 1 AND 10) IS TRUE
                OR (abs(t.sent - f.dom_accepted) BETWEEN 1 AND 10) IS TRUE
              )) AS hide_sent
  FROM totals t
  LEFT JOIN funnel f ON f."Year" = t."Year" AND f.county_fips_2022 = t.county_fips_2022 AND f.source = t.source
), outcome_checked AS (
  -- A small status is no reason to hide the total that it is part of, because no table gives the statuses. Hide a
  -- number that is a group of 1 to 10 ballots, that would show one next to another number here or in the funnel, or
  -- that the funnel hides. Sent, outcomes, and cured ballots stay independent where hiding one protects the small group.
  SELECT *,
         hidden_county
           OR (source = 'pa_dos_mail' AND (hidden_status OR (sent BETWEEN 1 AND 10) IS TRUE))
           OR (source = 'nc_absentee' AND (
                hidden_status OR (sent BETWEEN 1 AND 10) IS TRUE
                OR hides_outcome
                OR (returned BETWEEN 1 AND 10) IS TRUE
                OR (accepted BETWEEN 1 AND 10) IS TRUE
                OR (rejected BETWEEN 1 AND 10) IS TRUE
                OR (NOT hide_sent AND (
                     (abs(sent - returned) BETWEEN 1 AND 10) IS TRUE
                     OR (abs(sent - accepted) BETWEEN 1 AND 10) IS TRUE
                   ))
                OR (abs(returned - accepted) BETWEEN 1 AND 10) IS TRUE
                OR (abs(returned - rejected) BETWEEN 1 AND 10) IS TRUE
                OR (abs(returned - accepted - rejected) BETWEEN 1 AND 10) IS TRUE
                OR (abs(returned - funnel_returned) BETWEEN 1 AND 10) IS TRUE
                OR (abs(accepted - funnel_accepted) BETWEEN 1 AND 10) IS TRUE
                OR (abs(rejected - funnel_rejected) BETWEEN 1 AND 10) IS TRUE
                OR (abs(funnel_sent - returned) BETWEEN 1 AND 10) IS TRUE
                OR (abs(funnel_requested - returned) BETWEEN 1 AND 10) IS TRUE
                OR (abs(funnel_sent - accepted) BETWEEN 1 AND 10) IS TRUE
                OR (abs(funnel_requested - accepted) BETWEEN 1 AND 10) IS TRUE
                OR (abs(funnel_returned - accepted) BETWEEN 1 AND 10) IS TRUE
                OR (abs(returned - funnel_accepted) BETWEEN 1 AND 10) IS TRUE
                OR (abs(funnel_returned - accepted - rejected) BETWEEN 1 AND 10) IS TRUE
                OR (abs(returned - funnel_accepted - funnel_rejected) BETWEEN 1 AND 10) IS TRUE
                OR (abs(returned - dom_returned) BETWEEN 1 AND 10) IS TRUE
                OR (abs(accepted - dom_accepted) BETWEEN 1 AND 10) IS TRUE
                OR (abs(rejected - dom_rejected) BETWEEN 1 AND 10) IS TRUE
                OR (abs(dom_sent - returned) BETWEEN 1 AND 10) IS TRUE
                OR (abs(dom_requested - returned) BETWEEN 1 AND 10) IS TRUE
                OR (abs(dom_returned - accepted) BETWEEN 1 AND 10) IS TRUE
                OR (abs(returned - dom_accepted) BETWEEN 1 AND 10) IS TRUE
              )) AS hide_outcome
  FROM sent_checked
), sensitive AS (
  SELECT *,
         hide_outcome
           OR (source = 'nc_absentee' AND (
                hides_cured
                OR (cured BETWEEN 1 AND 10) IS TRUE
                OR (NOT hide_sent AND (abs(sent - cured) BETWEEN 1 AND 10) IS TRUE)
                OR (abs(accepted - cured) BETWEEN 1 AND 10) IS TRUE
                OR (abs(returned - cured) BETWEEN 1 AND 10) IS TRUE
                OR (abs(cured - funnel_cured) BETWEEN 1 AND 10) IS TRUE
                OR (abs(cured - dom_cured) BETWEEN 1 AND 10) IS TRUE
                OR (abs(funnel_accepted - cured) BETWEEN 1 AND 10) IS TRUE
                OR (abs(dom_accepted - cured) BETWEEN 1 AND 10) IS TRUE
              )) AS hide_cured
  FROM outcome_checked
)
-- An alternate county total can undo suppression in the status funnel.
SELECT "Year", county_fips_2022, source AS state_admin_mail_source, channel AS state_admin_mail_channel,
       CASE WHEN NOT hide_sent THEN sent END AS state_admin_mail_sent,
       CASE WHEN NOT hide_outcome THEN returned END AS state_admin_mail_returned,
       CASE WHEN NOT hide_outcome THEN accepted END AS state_admin_mail_accepted,
       CASE WHEN NOT hide_outcome THEN rejected END AS state_admin_mail_rejected,
       CASE WHEN NOT hide_cured THEN cured END AS state_admin_mail_cured
FROM sensitive
