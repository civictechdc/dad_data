WITH old_counties AS (
  SELECT w."Year", w."State_Abbr", s.state_fips || w.county_code AS county,
         avg(w.high_c) FILTER (WHERE w.days_before = 0) AS high_c,
         avg(w.low_c) FILTER (WHERE w.days_before = 0) AS low_c,
         avg(w.rain_mm) FILTER (WHERE w.days_before = 0) AS rain_mm,
         avg(w.rain_mm) FILTER (WHERE w.days_before > 0) AS early_rain_mm,
         avg(CASE WHEN w.rain_mm >= 0.25 THEN 1.0 ELSE 0.0 END) FILTER (WHERE w.days_before > 0) AS early_rainy_share
  FROM weather_by_day w
  JOIN states s ON s."State_Abbr" = w."State_Abbr"
  GROUP BY w."Year", w."State_Abbr", s.state_fips, w.county_code
), places AS (
  SELECT county_fips_2022 AS county, county_fips_2022 FROM counties WHERE "State_Abbr" <> 'CT'
  UNION ALL
  SELECT county_fips_2020, county_fips_2022 FROM ct_towns
), averages AS (
  SELECT o."Year", p.county_fips_2022, o."State_Abbr", avg(o.high_c) AS high_c, avg(o.low_c) AS low_c,
         avg(o.rain_mm) AS rain_mm, avg(o.early_rain_mm) AS early_rain_mm, avg(o.early_rainy_share) AS early_rainy_share
  FROM old_counties o
  JOIN places p ON p.county = o.county
  GROUP BY o."Year", p.county_fips_2022, o."State_Abbr"
)
SELECT *, rain_mm >= 0.25 AS rainy, rain_mm >= 10 AS heavy_rain, low_c <= 0 AS freezing FROM averages
