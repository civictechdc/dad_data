-- Federal trial-court voting-rights lawsuits alongside Article III judicial bench composition
-- by year, federal judicial circuit, and state (US Government Public Domain only; zero SCDB rows).
WITH fjc_raw_cases AS (
  SELECT CAST(left(date_filed, 4) AS BIGINT) AS "Year",
         CASE
           WHEN upper(trim(coalesce("CIRCUIT", ''))) IN ('0', '00', 'DC', 'D.C.') THEN 'DC'
           WHEN ltrim(upper(trim(coalesce("CIRCUIT", ''))), '0')
                IN ('1', '2', '3', '4', '5', '6', '7', '8', '9', '10', '11')
             THEN ltrim(upper(trim("CIRCUIT")), '0')
           ELSE 'UNKNOWN'
         END AS federal_circuit,
         "State_Abbr",
         count(*) AS fjc_voting_cases_filed_count,
         count(*) FILTER (WHERE date_decided IS NOT NULL) AS fjc_voting_cases_terminated_count
  FROM federal_voting_cases
  WHERE date_filed IS NOT NULL AND "State_Abbr" IS NOT NULL
  GROUP BY 1, 2, 3
),
purcell_fjc_cases AS (
  SELECT "Year",
         coalesce(nullif(trim(federal_circuit), ''), 'UNKNOWN') AS federal_circuit,
         "State_Abbr",
         count(*) AS purcell_fjc_case_count,
         count(*) FILTER (WHERE purcell_mentioned_flag) AS purcell_fjc_mentioned_count,
         count(*) FILTER (WHERE emergency_relief_flag) AS purcell_fjc_emergency_relief_count
  FROM purcell_litigation_cases
  WHERE source_feed = 'fjc_idb_nos_441' AND "Year" IS NOT NULL AND "State_Abbr" IS NOT NULL
  GROUP BY 1, 2, 3
),
district_bench AS (
  SELECT "Year",
         federal_circuit,
         "State_Abbr",
         active_judge_count AS district_active_judge_count,
         senior_judge_count AS district_senior_judge_count,
         total_serving_judge_count AS district_total_serving_judge_count,
         active_dem_appointed_share AS district_active_dem_appointed_share,
         active_rep_appointed_share AS district_active_rep_appointed_share,
         senior_status_transitions_in_year AS district_senior_status_transitions_in_year,
         vacancy_events_in_year AS district_vacancy_events_in_year
  FROM federated_fjc_judges
  WHERE court_level = 'federal_district'
),
circuit_bench AS (
  SELECT "Year",
         federal_circuit,
         active_judge_count AS circuit_active_judge_count,
         senior_judge_count AS circuit_senior_judge_count,
         active_dem_appointed_share AS circuit_active_dem_appointed_share,
         active_rep_appointed_share AS circuit_active_rep_appointed_share
  FROM federated_fjc_judges
  WHERE court_level = 'federal_appellate'
),
keys AS (
  SELECT "Year", federal_circuit, "State_Abbr" FROM district_bench
  UNION
  SELECT "Year", federal_circuit, "State_Abbr" FROM fjc_raw_cases
  UNION
  SELECT "Year", federal_circuit, "State_Abbr" FROM purcell_fjc_cases
)
SELECT k."Year",
       k.federal_circuit,
       k."State_Abbr",
       coalesce(f.fjc_voting_cases_filed_count, 0) AS fjc_voting_cases_filed_count,
       coalesce(f.fjc_voting_cases_terminated_count, 0) AS fjc_voting_cases_terminated_count,
       coalesce(p.purcell_fjc_case_count, 0) AS purcell_fjc_case_count,
       coalesce(p.purcell_fjc_mentioned_count, 0) AS purcell_fjc_mentioned_count,
       coalesce(p.purcell_fjc_emergency_relief_count, 0) AS purcell_fjc_emergency_relief_count,
       d."Year" IS NOT NULL AS has_fjc_district_bench_row,
       d.district_active_judge_count,
       d.district_senior_judge_count,
       d.district_total_serving_judge_count,
       d.district_active_dem_appointed_share,
       d.district_active_rep_appointed_share,
       d.district_senior_status_transitions_in_year,
       d.district_vacancy_events_in_year,
       c.circuit_active_judge_count,
       c.circuit_senior_judge_count,
       c.circuit_active_dem_appointed_share,
       c.circuit_active_rep_appointed_share,
       'Public domain, as a U.S. government work' AS data_license
FROM keys k
LEFT JOIN fjc_raw_cases f
  ON f."Year" = k."Year" AND f.federal_circuit = k.federal_circuit AND f."State_Abbr" = k."State_Abbr"
LEFT JOIN purcell_fjc_cases p
  ON p."Year" = k."Year" AND p.federal_circuit = k.federal_circuit AND p."State_Abbr" = k."State_Abbr"
LEFT JOIN district_bench d
  ON d."Year" = k."Year" AND d.federal_circuit = k.federal_circuit AND d."State_Abbr" = k."State_Abbr"
LEFT JOIN circuit_bench c
  ON c."Year" = k."Year" AND c.federal_circuit = k.federal_circuit
ORDER BY k."Year", k.federal_circuit, k."State_Abbr"
