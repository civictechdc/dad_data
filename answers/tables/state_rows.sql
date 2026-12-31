-- Ordinary row swaps can still add up. A registration contradiction cannot.
-- Exclude that office from both sides of the statewide turnout calculation.
WITH eligible AS (
  SELECT * REPLACE (
    unless(registration_conflict, regist_tot) AS regist_tot,
    unless(registration_conflict, regist_actv) AS regist_actv,
    unless(registration_conflict, turnout_tot) AS turnout_tot)
  FROM jurisdictions
)
SELECT * REPLACE ({each number in timeseries: unless(regexp_like('$c', wrong_state), $c) AS $c}) FROM eligible
