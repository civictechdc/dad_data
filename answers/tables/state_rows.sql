-- Ordinary row swaps can still add up. A registration contradiction cannot.
-- Keep its ballots in the count. state_totals pairs offices for the turnout rate.
WITH eligible AS (
  SELECT * REPLACE (
    unless(registration_conflict, regist_tot) AS regist_tot,
    unless(registration_conflict, regist_actv) AS regist_actv)
  FROM jurisdictions
)
SELECT * REPLACE ({each number in timeseries: unless($c < 0 OR regexp_like('$c', wrong_state), $c) AS $c}) FROM eligible
