-- Weekly Postal Service delivery scores by county. A three-digit ZIP area counts by how many of the
-- county's people live there.
WITH scores AS (
  SELECT s.*, z.county_fips_2022, z.people AS weight
  FROM usps_spm_zcta3 s
  JOIN zip3_counties z ON z.zip3 = s.zcta3
), counties AS (
  SELECT "Year", week, rptg_start_date, rptg_end_date, county_fips_2022, mail_class, count(DISTINCT zcta3) AS zcta3_count,
         sum(CASE WHEN geo_widened_flag THEN 0.0 ELSE weight END) / sum(weight) AS native,
         share(sum(CASE WHEN low_volume_ind THEN weight ELSE 0.0 END) FILTER (WHERE low_volume_ind IS NOT NULL), sum(weight) FILTER (WHERE low_volume_ind IS NOT NULL)) AS low_volume,
         share(sum(weight * on_time_pct), sum(weight) FILTER (WHERE on_time_pct IS NOT NULL)) AS on_time,
         share(sum(weight * on_time_plus1_pct), sum(weight) FILTER (WHERE on_time_plus1_pct IS NOT NULL)) AS on_time_plus1,
         share(sum(weight * avg_days_to_deliver), sum(weight) FILTER (WHERE avg_days_to_deliver IS NOT NULL)) AS days
  FROM scores
  GROUP BY "Year", week, rptg_start_date, rptg_end_date, county_fips_2022, mail_class
), buildings AS (
  SELECT zip5, 'closed' AS kind FROM suspended_post_offices
  UNION ALL
  SELECT facility_zip5, CASE WHEN facility_subtype LIKE '%(SDC)%' THEN 'delivery' WHEN facility_subtype LIKE '%(LPC)%' THEN 'local' END FROM usps_facilities
  UNION ALL
  -- The plants that sort letters for a three-digit ZIP area.
  SELECT facility_zip5, 'plant' FROM usps_facilities
  WHERE locale_key IN (SELECT locale_key FROM usps_letter_routes WHERE discount = 'S')
), sites AS (
  SELECT z.county_fips_2022, count(*) FILTER (WHERE b.kind = 'closed') AS suspended, count(*) FILTER (WHERE b.kind = 'delivery') AS sorting,
         count(*) FILTER (WHERE b.kind = 'plant') AS plants, count(*) FILTER (WHERE b.kind = 'local') AS downsized
  FROM buildings b
  JOIN zip_counties z ON z.zip5 = b.zip5 AND z.is_main_county
  GROUP BY z.county_fips_2022
)
SELECT c."Year", c.week, c.rptg_start_date, c.rptg_end_date, c.county_fips_2022, c.mail_class, c.zcta3_count,
       round(c.native, 6) AS native_zcta3_weight_share, round(c.low_volume, 6) AS low_volume_weight_share,
       round(c.on_time, 6) AS weighted_on_time_pct, round(c.on_time_plus1, 6) AS weighted_on_time_plus1_pct,
       round(c.days, 6) AS weighted_avg_days_to_deliver,
       coalesce(s.suspended, 0) AS usps_mod_suspended_po_count, coalesce(s.sorting, 0) AS usps_mod_active_sdc_count,
       coalesce(s.plants, 0) AS usps_mod_active_scf_count, coalesce(s.downsized, 0) AS usps_mod_mpfr_lpc_count,
       coalesce(s.sorting + s.downsized > 0, false) AS usps_mod_has_sdc_or_mpfr
FROM counties c
LEFT JOIN sites s ON s.county_fips_2022 = c.county_fips_2022
