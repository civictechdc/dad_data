-- 2024 votes by precinct, each state from its latest release.
SELECT p.*, coalesce(p.qa_status, CASE WHEN r.release <> 'combined' THEN r.status END) AS status
FROM precinct_releases r
JOIN (
  SELECT 'combined' AS release, * FROM precinct_crosswalk_2024
  UNION ALL SELECT 'second', * FROM precinct_2024_expansion
  UNION ALL SELECT 'first', * FROM precinct_canonical_crosswalk
) p ON r.release = p.release AND r."State_Abbr" = p."State_Abbr"
WHERE r.has_files
