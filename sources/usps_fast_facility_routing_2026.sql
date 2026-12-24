WITH places AS (
  SELECT f.*, z.latitude, z.longitude FROM usps_facilities f LEFT JOIN census_zip_points_2026 z ON z.zip5 = f.facility_zip5
), cities AS (
  SELECT facility_state, facility_city, avg(latitude) AS latitude, avg(longitude) AS longitude FROM places GROUP BY facility_state, facility_city
), areas AS (
  SELECT left(zip5, 3) AS zip3, avg(latitude) AS latitude, avg(longitude) AS longitude FROM census_zip_points_2026 GROUP BY left(zip5, 3)
), buildings AS (
  SELECT p.locale_key, p.facility_name AS name, p.facility_state AS state, coalesce(p.facility_subtype, '') AS kind,
         coalesce(p.latitude, c.latitude, a.latitude) AS latitude, coalesce(p.longitude, c.longitude, a.longitude) AS longitude
  FROM places p
  -- Three plants give the name of a neighborhood, where no other post office is.
  LEFT JOIN cities c ON c.facility_state = p.facility_state
    AND c.facility_city = CASE p.facility_city WHEN 'NORTH HOUSTON' THEN 'HOUSTON' WHEN 'FOX VALLEY' THEN 'AURORA' WHEN 'MERRIFIELD' THEN 'FAIRFAX' ELSE p.facility_city END
  LEFT JOIN areas a ON a.zip3 = left(p.facility_zip5, 3)
), offices AS (
  SELECT r.zip AS zip5, b.state, b.latitude, b.longitude, bool_or(coalesce(b.kind LIKE '%(SDC)%', false)) OVER (PARTITION BY r.zip) AS is_sdc,
         row_number() OVER (PARTITION BY r.zip ORDER BY b.locale_key IS NULL, r.carrier_routes DESC, r.locale_key) AS place
  FROM usps_letter_routes r
  LEFT JOIN buildings b ON b.locale_key = r.locale_key
  WHERE r.discount = 'D'
), zips AS (
  SELECT coalesce(z.zip5, o.zip5) AS zip5, o.state, coalesce(o.is_sdc, false) AS is_sdc,
         coalesce(z.latitude, o.latitude) AS latitude, coalesce(z.longitude, o.longitude) AS longitude
  FROM census_zip_points_2026 z
  FULL JOIN (SELECT * FROM offices WHERE place = 1) o ON o.zip5 = z.zip5
), routes AS (
  -- The straight line over a round Earth, whose radius is 3,958.7613 miles.
  SELECT z.zip5, z.state AS office_state, z.is_sdc, b.name, b.state, b.kind,
         round(2 * 3958.7613 * asin(sqrt(power(sin(radians(b.latitude - z.latitude) / 2), 2)
           + cos(radians(z.latitude)) * cos(radians(b.latitude)) * power(sin(radians(b.longitude - z.longitude) / 2), 2))), 3) AS miles
  FROM zips z
  JOIN usps_letter_routes r ON r.discount = 'S' AND r.zip = left(z.zip5, 3)
  JOIN buildings b ON b.locale_key = r.locale_key
)
SELECT zip5, name AS processing_facility_name, state AS processing_facility_state,
       CASE WHEN kind LIKE '%(RPDC)%' THEN 'RPDC' WHEN kind LIKE '%(LPC)%' THEN 'LPC' WHEN kind LIKE '%(PDC%' THEN 'PDC_PDF'
            WHEN kind LIKE '%(NDC%' THEN 'NDC' WHEN kind LIKE '%(ANX)%' THEN 'PROCESSING_ANNEX' ELSE 'OTHER_SCF' END AS processing_facility_tier,
       miles AS distance_to_processing_miles, miles > 50 AS is_rto_gt50mi_corridor,
       office_state <> state AS is_cross_state_processing, is_sdc AS is_sdc_delivery_unit
FROM routes
