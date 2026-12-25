-- Verified Voting lists only today's audit and recount laws. `table_corrections.csv` holds the ones
-- that were different in 2024.
SELECT y.column1 AS "Year", a.*
FROM verified_voting_audit_recount_laws a
CROSS JOIN (VALUES (2024), (2026)) y
