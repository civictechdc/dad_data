-- Places on the 2026 lists of voting places and drop boxes, one row per county. A place that is on two
-- lists of one kind counts once. A county whose lists don't cover a kind of place has no count for it.
WITH places AS (
  SELECT county_fips_2022, kind, place, is_accessible FROM voting_places_2026
  UNION ALL SELECT county_fips_2022, 'election_day', place, NULL FROM nc_polling_places WHERE "Year" = 2026
  UNION ALL SELECT county_fips_2022, 'drop_box', place, NULL FROM md_dropbox_pdf WHERE "Year" = 2026
), city_lists AS (
  SELECT column1 AS county_fips_2022, column2 AS city
  FROM (VALUES ('25017', 'Cambridge'), ('26163', 'Detroit'), ('55079', 'Milwaukee')) v
)
SELECT p.county_fips_2022,
       nullif(count(DISTINCT CASE WHEN kind IN ('election_day', 'vote_center') THEN place END), 0) AS registry_polling_site_count,
       nullif(count(DISTINCT CASE WHEN kind = 'drop_box' THEN place END), 0) AS registry_dropbox_count,
       nullif(count(DISTINCT CASE WHEN kind IN ('early_voting', 'vote_center') THEN place END), 0) AS registry_early_vote_site_count,
       avg(CASE WHEN is_accessible THEN 1.0 WHEN NOT is_accessible THEN 0.0 END) AS registry_ada_accessible_share,
       CASE WHEN count(*) FILTER (WHERE kind IN ('election_day', 'vote_center')) > 0 THEN max(c.city) IS NOT NULL END AS registry_is_partial_county_feed,
       max(c.city) AS registry_covered_jurisdiction_name
FROM places p
LEFT JOIN city_lists c ON c.county_fips_2022 = p.county_fips_2022
GROUP BY p.county_fips_2022
