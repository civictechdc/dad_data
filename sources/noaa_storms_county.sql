WITH places AS (
  SELECT storm.*, states.state_fips || storm.zone_code AS county
  FROM noaa_storm_events AS storm
  JOIN states USING ("State_Abbr")
  WHERE storm.zone_type = 'C' AND storm.zone_code <> '000'
    AND storm."State_Abbr" NOT IN ('AS', 'GU', 'MP', 'PR', 'VI')
  UNION ALL
  -- Older records number Puerto Rico's counties in their own way, so match them by name.
  SELECT storm.*, counties.county_fips_2022 AS county
  FROM noaa_storm_events AS storm
  JOIN counties ON counties."State_Abbr" = 'PR' AND counties.county_key = county_key(storm.zone_name)
  WHERE storm.zone_type = 'C' AND storm."State_Abbr" = 'PR'
  UNION ALL
  SELECT storm.*, zones.county_fips_2020 AS county
  FROM noaa_storm_events AS storm
  JOIN nws_zone_counties AS zones ON zones.state_zone = storm."State_Abbr" || storm.zone_code
  WHERE storm.zone_type = 'Z'
)
SELECT
  places."Year",
  places.county AS county_fips_2020,
  min(states."State_Abbr") AS "State_Abbr",
  count(*) AS storm_event_count,
  count(*) FILTER (WHERE zone_type = 'Z') AS zone_resolved_event_count,
  count(*) FILTER (WHERE on_election_day) AS election_day_event_count,
  count(*) FILTER (WHERE upper(event_type) IN (
    'BLIZZARD', 'COASTAL FLOOD', 'FLASH FLOOD', 'FLOOD', 'HAIL', 'HEAVY RAIN', 'HEAVY SNOW',
    'HIGH WIND', 'HURRICANE', 'HURRICANE (TYPHOON)', 'ICE STORM', 'STORM SURGE/TIDE',
    'THUNDERSTORM WIND', 'TORNADO', 'TROPICAL DEPRESSION', 'TROPICAL STORM', 'WILDFIRE',
    'WINTER STORM'
  )) AS severe_storm_event_count,
  sum(injuries_direct) AS injuries_direct,
  sum(injuries_indirect) AS injuries_indirect,
  sum(deaths_direct) AS deaths_direct,
  sum(deaths_indirect) AS deaths_indirect,
  coalesce(sum(damage_property_usd), 0) AS damage_property_usd,
  coalesce(sum(damage_crops_usd), 0) AS damage_crops_usd,
  count(DISTINCT event_type) AS distinct_event_types,
  array_to_string(array_sort(array_agg(DISTINCT event_type)), '; ') AS event_types
FROM places
JOIN states ON states.state_fips = left(places.county, 2)
GROUP BY places."Year", places.county
