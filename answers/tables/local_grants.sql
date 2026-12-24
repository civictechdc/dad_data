-- Private grants to county and city election offices, from the tax returns of the two groups that
-- gave them. An odd year counts toward the next election. New York City's board covers five
-- counties, so it is left out. The county comes from the grant's name. A ZIP code decides only where
-- the name can't, since some returns have the wrong one.
WITH named AS (
  -- Names often end with the office or the state, as in CITY OF CHELSEA MA - ELECTIONS.
  SELECT *, regexp_replace(upper(recipient_name), '([\s,/-]+(\([^)]*\)|(DEPARTMENT|DEPT\.?) OF (ELECTIONS?|(TOWN|CITY) CLERK|FINANCE|VOTER REGISTRATION)|(BOARD|COMMISSION) OF (ELECTION COMMISSIONERS|ELECTIONS|REGISTRARS)|(TOWN AND CITY|CITY|TOWN|TOWNSHIP|VILLAGE|MUNICIPAL) CLERK(''?S)?|CLERK(''?S)?|REGISTRARS?''?S?( OF VOTERS)?|VOTER REGISTRATION|ELECTIONS?|OFFICE(ELECTIONS)?|ADMINISTRATION|COMMISSION|DEPARTMENT|DEPT\.?|BOARD|DIVISION|DEVSION|AUTHORITY|ACCOUNTING (&|AND) FINANCE|FINANCE|STATE DISBURSEMENT ACCOUNT|GENERAL FUND|TREASURER(''?S)?|CT|CONN\.?|CONNECTICUT|MA|MASS\.?|MASSACHUSETTS|ME|MAINE|NH|N\.H\.|NEW HAMPSHIRE|RI|R\.I\.|RHODE ISLAND|VT|VERMONT|WI|WIS\.?|WISCONSIN|IL|ILL\.?|ILLINOIS|MO|MISSOURI))+$', '') AS short_name
  FROM election_grants_990
), grants AS (
  SELECT row_number() OVER (ORDER BY funder, "Year", grant_number) AS id, "Year" + "Year" % 2 AS "Year", "State_Abbr",
         upper(recipient_name) AS recipient_name,
         CASE WHEN regexp_like(short_name, '^$| OF$') THEN upper(recipient_name)
              WHEN regexp_like(short_name, '^(CITY|TOWN)( CLERK.*)?$') THEN upper(recipient_city) ELSE short_name END AS town_name,
         -- The last word keeps COUNTY in the key.
         ' ' || replace(county_key(recipient_name || ' OFFICE'), 'SAINT ', 'ST ') AS words, recipient_zip5, grant_usd
  FROM named
  WHERE (recipient_type IN ('COUNTY GOVERNMENT', 'LOCAL GOVERNMENT')
         OR (recipient_type LIKE '501%' IS NOT TRUE AND regexp_like(recipient_name, '\b(COUNTY|CITY OF|TOWN OF|DC BOARD OF ELECTIONS)\b', 'i')))
    AND regexp_like(recipient_name, '\b(BOARD OF ELECTIONS IN THE CITY OF NEW YORK|NEW YORK CITY BOARD OF ELECTIONS)\b', 'i') IS NOT TRUE
), counties AS (
  SELECT "State_Abbr", county_fips_2022, name, regexp_replace(name, ' CITY$', '') AS city
  FROM (SELECT "State_Abbr", county_fips_2022, replace(county_key(county_name), 'SAINT ', 'ST ') AS name FROM dim_county_2022) c
), county_names AS (
  SELECT g.id, c.county_fips_2022, row_number() OVER (PARTITION BY g.id ORDER BY length(c.name) DESC) AS place
  FROM grants g
  JOIN counties c ON c."State_Abbr" = g."State_Abbr"
  WHERE regexp_like(g.words, ' ' || c.name || ' (COUNTY|PARISH|BOROUGH|CO) | COUNTY OF ' || c.name || ' ')
     OR (c.name <> c.city AND strpos(g.words, ' CITY OF ' || c.city || ' ') > 0)
), towns_listed AS (
  SELECT "State_Abbr", town_key("Jurisdiction_Name") AS town, town_kind("Jurisdiction_Name") AS kind, county_fips_2022 FROM jurisdictions
  UNION
  SELECT 'MI', town_key(place_name), town_kind(place_name), county_fips_2022 FROM mi_spending
), kinds AS (
  SELECT "State_Abbr", town, kind, min(county_fips_2022) AS county_fips_2022
  FROM towns_listed GROUP BY "State_Abbr", town, kind HAVING count(DISTINCT county_fips_2022) = 1
), towns AS (
  SELECT "State_Abbr", town, min(county_fips_2022) AS county_fips_2022
  FROM towns_listed GROUP BY "State_Abbr", town HAVING count(DISTINCT county_fips_2022) = 1
)
SELECT g."Year", g."State_Abbr", coalesce(c.county_fips_2022, k.county_fips_2022, t.county_fips_2022, z.county_fips_2022) AS county_fips_2022,
       g.recipient_name, g.town_name, g.grant_usd AS total_grant_usd
FROM grants g
LEFT JOIN county_names c ON c.id = g.id AND c.place = 1
LEFT JOIN kinds k ON k."State_Abbr" = g."State_Abbr" AND k.town = town_key(g.town_name) AND k.kind = town_kind(g.town_name)
LEFT JOIN towns t ON t."State_Abbr" = g."State_Abbr" AND t.town = town_key(g.town_name)
LEFT JOIN zip_county_people z ON z.zip5 = g.recipient_zip5 AND z.share_of_zip >= 0.9 AND z."State_Abbr" = g."State_Abbr"
