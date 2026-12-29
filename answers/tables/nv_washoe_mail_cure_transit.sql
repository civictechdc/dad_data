-- Washoe County, Nevada disclosure-controlled (k >= 11) mail cure status, transit-day buckets,
-- and UOCAVA counts. Suppressed cells stay NULL so totals never sum hidden counts.
SELECT "Year", "State_Abbr", county_fips_2022, election AS election_id,
       'cure_status' AS metric_kind, cure_status AS metric_value,
       CASE WHEN NOT coalesce(k_suppressed, false) THEN CAST(ballot_records AS BIGINT) END AS ballot_records,
       CASE WHEN NOT coalesce(k_suppressed, false) THEN CAST(distinct_voters AS BIGINT) END AS distinct_voters,
       coalesce(k_suppressed, false) AS k_suppressed,
       suppression_kind
FROM nv_washoe_mail_cure_k11_rollup
UNION ALL
SELECT "Year", "State_Abbr", county_fips_2022, election AS election_id,
       'transit_bucket' AS metric_kind, transit_day_bucket AS metric_value,
       CASE WHEN NOT coalesce(k_suppressed, false) THEN CAST(ballot_records AS BIGINT) END AS ballot_records,
       CASE WHEN NOT coalesce(k_suppressed, false) THEN CAST(distinct_voters AS BIGINT) END AS distinct_voters,
       coalesce(k_suppressed, false) AS k_suppressed,
       suppression_kind
FROM nv_washoe_mail_transit_k11_rollup
UNION ALL
SELECT "Year", "State_Abbr", county_fips_2022, election AS election_id,
       'uocava_flag' AS metric_kind, uocava_flag AS metric_value,
       CASE WHEN NOT coalesce(k_suppressed, false) THEN CAST(ballot_records AS BIGINT) END AS ballot_records,
       CASE WHEN NOT coalesce(k_suppressed, false) THEN CAST(distinct_voters AS BIGINT) END AS distinct_voters,
       coalesce(k_suppressed, false) AS k_suppressed,
       suppression_kind
FROM nv_washoe_mail_uocava_k11_rollup
