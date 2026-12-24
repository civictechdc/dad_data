-- How many polling places each county closed, and how many precincts moved, between the elections
-- from 2012 to 2020 in the Center for Public Integrity's list.
WITH county_names AS (
  SELECT "State_Abbr", county_key(county_name) AS name, min(code) AS county_fips_2022
  FROM county_codes
  WHERE version = 2022 AND county_name IS NOT NULL
  GROUP BY "State_Abbr", county_key(county_name)
  HAVING count(*) = 1
), offices AS (
  SELECT "State_Abbr", county_key("Jurisdiction_Name") AS name, min(county_fips_2022) AS county_fips_2022
  FROM jurisdictions
  WHERE "Year" = 2024 AND county_fips_2020 IS NOT NULL AND county_fips_2022 IS NOT NULL
  GROUP BY "State_Abbr", county_key("Jurisdiction_Name")
  HAVING count(DISTINCT county_fips_2022) = 1
), listed AS (
  SELECT *, lpad(nullif(regexp_replace(regexp_replace(facility_zip, '\.0$', ''), '\D', '', 'g'), ''), CAST(greatest(5, length(regexp_replace(regexp_replace(facility_zip, '\.0$', ''), '\D', '', 'g'))) AS INTEGER), '0') AS digits,
         lower(coalesce(facility_name, '')) AS site, lower(coalesce(facility_street_address, '')) AS street, lower(precinct_id) AS precinct, lower(coalesce(jurisdiction_name, '')) AS office
  FROM publici_sites
  WHERE place_status <> 'no place'
), placed AS (
  -- The county's name decides, then the office's. In Maine, the town of Penobscot is in
  -- Hancock County, not Penobscot County. The ZIP code is only used where both are missing or shared.
  SELECT l."Year", l."State_Abbr", coalesce(c.county_fips_2022, o.county_fips_2022, z.county_fips_2022) AS county_fips_2022, l.precinct, l.office, l.zip5, l.place_status,
         concat(site, '|', street, '|', l.zip5) AS site_key, concat(CASE WHEN street <> '' THEN street ELSE site END, '|', l.zip5) AS address
  FROM (SELECT *, CASE WHEN length(digits) = 5 THEN digits END AS zip5 FROM listed) l
  LEFT JOIN county_names c ON c."State_Abbr" = l."State_Abbr" AND c.name = county_key(l.county_name)
  LEFT JOIN offices o ON o."State_Abbr" = l."State_Abbr" AND o.name = county_key(coalesce(l.county_name, l.jurisdiction_name))
  LEFT JOIN zip_counties z ON z.zip5 = l.zip5 AND z.is_main_county AND z."State_Abbr" = l."State_Abbr"
), known AS (
  -- A count needs a place in at least 80% of a county's rows, and a county in at least 80% of its
  -- state's. In many Indiana counties the list only says "any vote center", and in 2012 it gives over
  -- half of Arkansas' places neither a county nor a ZIP code.
  SELECT p.*
  FROM placed p
  JOIN (
    SELECT "Year", county_fips_2022
    FROM placed
    GROUP BY "Year", county_fips_2022
    HAVING count(*) FILTER (WHERE place_status = 'named') >= 0.8 * count(*)
  ) k ON k."Year" = p."Year" AND k.county_fips_2022 = p.county_fips_2022
  JOIN (
    SELECT "Year", "State_Abbr"
    FROM placed
    GROUP BY "Year", "State_Abbr"
    HAVING count(county_fips_2022) >= 0.8 * count(*)
  ) s ON s."Year" = p."Year" AND s."State_Abbr" = p."State_Abbr"
  WHERE p.place_status = 'named'
), counts AS (
  SELECT "Year", county_fips_2022, CAST(count(DISTINCT site_key) AS DOUBLE) AS sites,
         CASE WHEN count(precinct) >= 0.8 * count(*) THEN CAST(count(DISTINCT CASE WHEN precinct IS NOT NULL THEN concat(office, '|', precinct) END) AS DOUBLE) / count(DISTINCT site_key) END AS precincts_per_site
  FROM known
  GROUP BY "Year", county_fips_2022
), complete AS (
  -- No county closes over half its places and opens them again at the next election. Such a list is
  -- incomplete: for Lawrence County, Indiana, it has 2 places in 2014, and the federal survey 32.
  SELECT *
  FROM (SELECT *, lag(sites) OVER years AS earlier_sites, lead(sites) OVER years AS later_sites FROM counts WINDOW years AS (PARTITION BY county_fips_2022 ORDER BY "Year"))
  WHERE (2 * sites < earlier_sites AND 2 * sites < later_sites) IS NOT TRUE
), elections AS (
  SELECT *, lag("Year") OVER years AS year_before, lag(sites) OVER years AS sites_before, lag(precincts_per_site) OVER years AS per_site_before,
         row_number() OVER (PARTITION BY county_fips_2022 ORDER BY "Year" DESC) AS place
  FROM complete
  WINDOW years AS (PARTITION BY county_fips_2022 ORDER BY "Year")
), precincts AS (
  -- Some precincts have several addresses. One has moved only if none of them stayed.
  SELECT "Year", county_fips_2022, precinct, office, count(*) OVER (PARTITION BY "Year", county_fips_2022, precinct) = 1 AS is_only, array_agg(DISTINCT address) AS addresses, array_agg(DISTINCT zip5) FILTER (WHERE zip5 IS NOT NULL) AS zips
  FROM known
  WHERE precinct IS NOT NULL
  GROUP BY "Year", county_fips_2022, precinct, office
), moves AS (
  SELECT e."Year", e.county_fips_2022, CASE WHEN count(*) >= 3 THEN avg(CASE WHEN array_has_any(a.addresses, b.addresses) THEN 0.0 ELSE 1.0 END) END AS moved,
         CASE WHEN count(array_has_any(a.zips, b.zips)) >= 3 THEN avg(CASE WHEN array_has_any(a.zips, b.zips) THEN 0.0 WHEN NOT array_has_any(a.zips, b.zips) THEN 1.0 END) END AS zip_changed
  FROM elections e
  JOIN precincts a ON a.county_fips_2022 = e.county_fips_2022 AND a."Year" = e."Year"
  JOIN precincts b ON b.county_fips_2022 = e.county_fips_2022 AND b."Year" = e.year_before AND b.precinct = a.precinct
    -- Towns in one county number their precincts alike. Some states spell an office's name differently each year.
    AND (b.office = a.office OR a.is_only AND b.is_only)
  GROUP BY e."Year", e.county_fips_2022
)
SELECT e.county_fips_2022, count(*) AS elections, max(e.sites) FILTER (WHERE e.place = 1) AS latest_sites,
       max(greatest(0.0, 100.0 * (sites_before - sites) / sites_before)) FILTER (WHERE sites_before >= 2) AS sites_closed_pct,
       max(100.0 * (precincts_per_site - per_site_before) / per_site_before) FILTER (WHERE per_site_before > 0) AS precincts_per_site_jump_pct,
       max(100.0 * (sites_before / sites - 1.0)) FILTER (WHERE sites_before >= 2) AS load_jump_pct,
       max(sqrt(s.area_sqmi / (pi() * sites)) - sqrt(s.area_sqmi / (pi() * sites_before))) FILTER (WHERE sites_before >= 2 AND sites < sites_before AND s.area_sqmi > 0) AS radius_jump_miles,
       max(m.moved) AS precincts_moved_share, max(m.zip_changed) AS precincts_zip_changed_share
FROM elections e
LEFT JOIN cdc_svi s ON s.county_fips_2022 = e.county_fips_2022
LEFT JOIN moves m ON m.county_fips_2022 = e.county_fips_2022 AND m."Year" = e."Year"
GROUP BY e.county_fips_2022
