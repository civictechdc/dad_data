-- Turnout with and without a disability, one row for each state and election. The county table `mart_7` repeats the
-- same numbers on every county's row. Alaska has none there, because it answers the election survey as one office.
SELECT "Year", "State_Abbr",
       raked_turnout_rate AS cps_raked_turnout_rate,
       raked_disability_turnout_rate AS cps_raked_disability_turnout_rate,
       raked_nondisability_turnout_rate AS cps_raked_nondisability_turnout_rate,
       raked_disability_turnout_gap AS cps_raked_disability_turnout_gap,
       raked_disability_turnout_gap_margin AS cps_raked_disability_turnout_gap_margin,
       disability_people AS cps_disability_people
FROM cps_disability_state
