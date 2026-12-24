-- Counties in the national registry of polling places. Some feeds cover one city, not the whole county.
-- The feeds list different things (one row a building, a room, a precinct or a drop box), so their
-- rows aren't counted.
WITH partial_feeds AS (
  SELECT column1 AS feed, column2 AS place
  FROM (VALUES ('ma_cambridge_ed', 'Cambridge'), ('ma_boston_ed', 'Boston'),
               ('mi_detroit_ed', 'Detroit'), ('wi_milwaukee_ed', 'Milwaukee')) v
)
SELECT r.county_fips_2022,
       count(r.feed) > 0 AND count(r.feed) = count(p.place) AS registry_is_partial_county_feed,
       CASE WHEN count(r.feed) = count(p.place) THEN string_agg(DISTINCT p.place, '; ' ORDER BY p.place) END AS registry_covered_jurisdiction_name
FROM polling_registry r
LEFT JOIN partial_feeds p ON p.feed = code(r.feed)
GROUP BY r.county_fips_2022
