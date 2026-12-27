-- How often mail arrived on time in each county in the four weeks around the election. Election
-- mail comes first, then first-class mail. Counties without their own scores get the average of
-- the postal areas they overlap. Also counts the post offices that closed before the election and
-- are still closed.
WITH weeks AS (
  SELECT *, bool_or(near_election) OVER (PARTITION BY "Year") AS year_has_election_weeks
  FROM (
    SELECT *, coalesce(regexp_like(upper(week), 'W4[1-4]$'), false) AS near_election, code(mail_class) = 'election_mail' AS is_election_mail
    FROM usps_spm_county_rollup
  ) u
), scores AS (
  SELECT "Year", county_fips_2022, max(zcta3_count) AS areas,
         avg(weighted_on_time_pct) FILTER (WHERE is_election_mail) AS election_on_time,
         avg(weighted_on_time_plus1_pct) FILTER (WHERE is_election_mail) AS election_on_time_plus1,
         avg(weighted_avg_days_to_deliver) FILTER (WHERE is_election_mail) AS election_days,
         avg(weighted_on_time_pct) FILTER (WHERE is_election_mail IS NOT TRUE) AS other_on_time,
         avg(weighted_on_time_plus1_pct) FILTER (WHERE is_election_mail IS NOT TRUE) AS other_on_time_plus1,
         avg(weighted_avg_days_to_deliver) FILTER (WHERE is_election_mail IS NOT TRUE) AS other_days
  FROM weeks
  WHERE near_election OR NOT year_has_election_weeks
  GROUP BY "Year", county_fips_2022
), area_scores AS (
  SELECT "Year", zcta3,
         avg(on_time_pct) FILTER (WHERE is_election_mail) AS election_on_time,
         avg(on_time_plus1_pct) FILTER (WHERE is_election_mail) AS election_on_time_plus1,
         avg(avg_days_to_deliver) FILTER (WHERE is_election_mail) AS election_days,
         avg(on_time_pct) FILTER (WHERE is_election_mail IS NOT TRUE) AS other_on_time,
         avg(on_time_plus1_pct) FILTER (WHERE is_election_mail IS NOT TRUE) AS other_on_time_plus1,
         avg(avg_days_to_deliver) FILTER (WHERE is_election_mail IS NOT TRUE) AS other_days
  FROM (
    SELECT *,
           coalesce(regexp_like(upper(week), 'W4[1-4]$'), false) AS near_election,
           bool_or(coalesce(regexp_like(upper(week), 'W4[1-4]$'), false)) OVER (PARTITION BY "Year") AS year_has_election_weeks,
           code(mail_class) = 'election_mail' AS is_election_mail,
           bool_or(code(mail_class) = 'election_mail') OVER (PARTITION BY "Year") AS year_has_election_mail
    FROM usps_spm_zcta3
  ) u
  WHERE (near_election OR NOT year_has_election_weeks)
    AND (is_election_mail OR year_has_election_mail IS NOT TRUE)
  GROUP BY "Year", zcta3
), averaged AS (
  SELECT s."Year", a.county_fips_2022, count(DISTINCT s.zcta3) AS areas,
         sum(s.election_on_time * a.people) / sum(a.people) FILTER (WHERE s.election_on_time IS NOT NULL) AS election_on_time,
         sum(s.election_on_time_plus1 * a.people) / sum(a.people) FILTER (WHERE s.election_on_time_plus1 IS NOT NULL) AS election_on_time_plus1,
         sum(s.election_days * a.people) / sum(a.people) FILTER (WHERE s.election_days IS NOT NULL) AS election_days,
         sum(s.other_on_time * a.people) / sum(a.people) FILTER (WHERE s.other_on_time IS NOT NULL) AS other_on_time,
         sum(s.other_on_time_plus1 * a.people) / sum(a.people) FILTER (WHERE s.other_on_time_plus1 IS NOT NULL) AS other_on_time_plus1,
         sum(s.other_days * a.people) / sum(a.people) FILTER (WHERE s.other_days IS NOT NULL) AS other_days
  FROM area_scores s
  JOIN zip3_counties a ON a.zip3 = s.zcta3
  LEFT ANTI JOIN scores c ON c."Year" = s."Year" AND c.county_fips_2022 = a.county_fips_2022
  GROUP BY s."Year", a.county_fips_2022
), places AS (
  SELECT "Year", county_fips_2022, areas AS usps_spm_zcta3_count,
         election_on_time AS usps_spm_election_mail_ontime_pct, election_days AS usps_spm_election_mail_days_mean,
         coalesce(election_on_time, other_on_time) AS usps_spm_on_time_pct,
         coalesce(election_on_time_plus1, other_on_time_plus1) AS usps_spm_on_time_plus1_pct,
         coalesce(election_days, other_days) AS usps_spm_avg_days_to_deliver
  FROM scores
  UNION ALL
  SELECT "Year", county_fips_2022, areas, election_on_time, election_days,
         coalesce(election_on_time, other_on_time),
         coalesce(election_on_time_plus1, other_on_time_plus1),
         coalesce(election_days, other_days)
  FROM averaged
), closed AS (
  SELECT y."Year", z.county_fips_2022, count(*) AS offices
  FROM suspended_post_offices s
  JOIN zip_counties z ON z.zip5 = s.zip5 AND z.is_main_county
  JOIN (SELECT DISTINCT "Year" FROM scores) y ON s.closed_on <= election_day(y."Year")
  GROUP BY y."Year", z.county_fips_2022
)
SELECT p.*, coalesce(c.offices, 0) AS usps_suspended_po_count
FROM places p
LEFT JOIN closed c ON c."Year" = p."Year" AND c.county_fips_2022 = p.county_fips_2022
