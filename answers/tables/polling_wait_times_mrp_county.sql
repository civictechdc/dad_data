-- How long people waited to vote in person in 2024: what the voters who took a survey said, for each
-- county and for its whole state.
SELECT s."Year", c."State_Abbr", c.county_fips_2022,
       coalesce(e.wait_valid_n, 0) AS spae_direct_wait_valid_n, e.wait_mean_minutes AS spae_direct_wait_mean_minutes,
       e.wait_over_30m_share AS spae_direct_wait_over_30m_share, s.wait_valid_n AS spae_state_wait_valid_n,
       s.wait_mean_minutes AS spae_state_wait_mean_minutes, s.wait_over_30m_share AS spae_state_wait_over_30m_share
FROM spae_state s
JOIN dim_county_2022 c ON c."State_Abbr" = s."State_Abbr"
LEFT JOIN spae_county e ON e."Year" = s."Year" AND e.county_fips_2022 = c.county_fips_2022
