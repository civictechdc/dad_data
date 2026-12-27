-- Direct weighted polling wait times in 2024 from the MIT Survey of the Performance of American
-- Elections (SPAE; no MRP model is fit). Exact county counts of 1..9 respondents are suppressed.
SELECT s."Year", c."State_Abbr", c.county_fips_2022,
       CASE WHEN coalesce(e.wait_valid_n, 0) BETWEEN 1 AND 9 THEN NULL ELSE coalesce(e.wait_valid_n, 0) END AS spae_direct_wait_valid_n,
       CASE WHEN coalesce(e.wait_valid_n, 0) = 0 THEN '0'
            WHEN e.wait_valid_n < 10 THEN '1_to_9'
            WHEN e.wait_valid_n < 30 THEN '10_to_29'
            ELSE '30_plus' END AS spae_direct_wait_n_band,
       CASE WHEN e.wait_valid_n >= 10 THEN e.wait_valid_n < 30 END AS spae_direct_wait_low_n_flag,
       CASE WHEN e.wait_valid_n >= 10 THEN e.wait_mean_minutes END AS spae_direct_wait_mean_minutes,
       CASE WHEN e.wait_valid_n >= 10 THEN e.wait_over_30m_share END AS spae_direct_wait_over_30m_share,
       CASE WHEN e.wait_valid_n >= 10 AND e.wait_over_30m_share BETWEEN 0 AND 1
            THEN sqrt(e.wait_over_30m_share * (1.0 - e.wait_over_30m_share)
                      / nullif(CASE WHEN e.effective_n > 0 THEN least(e.effective_n, e.wait_valid_n) ELSE e.wait_valid_n END, 0)) END AS spae_direct_wait_over_30m_se,
       CASE WHEN e.wait_valid_n >= 10 AND e.wait_over_30m_share BETWEEN 0 AND 1
            THEN 1.96 * sqrt(e.wait_over_30m_share * (1.0 - e.wait_over_30m_share)
                             / nullif(CASE WHEN e.effective_n > 0 THEN least(e.effective_n, e.wait_valid_n) ELSE e.wait_valid_n END, 0)) END AS spae_direct_wait_over_30m_moe95,
       s.wait_valid_n AS spae_state_wait_valid_n,
       CASE WHEN s.wait_valid_n >= 10 THEN s.wait_valid_n < 30 END AS spae_state_wait_low_n_flag,
       CASE WHEN s.wait_valid_n >= 10 THEN s.wait_mean_minutes END AS spae_state_wait_mean_minutes,
       CASE WHEN s.wait_valid_n >= 10 THEN s.wait_over_30m_share END AS spae_state_wait_over_30m_share,
       CASE WHEN s.wait_valid_n >= 10 AND s.wait_over_30m_share BETWEEN 0 AND 1
            THEN sqrt(s.wait_over_30m_share * (1.0 - s.wait_over_30m_share) / nullif(s.wait_valid_n, 0)) END AS spae_state_wait_over_30m_se,
       CASE WHEN s.wait_valid_n >= 10 AND s.wait_over_30m_share BETWEEN 0 AND 1
            THEN 1.96 * sqrt(s.wait_over_30m_share * (1.0 - s.wait_over_30m_share) / nullif(s.wait_valid_n, 0)) END AS spae_state_wait_over_30m_moe95
FROM spae_state s
JOIN dim_county_2022 c ON c."State_Abbr" = s."State_Abbr"
LEFT JOIN spae_county e ON e."Year" = s."Year" AND e.county_fips_2022 = c.county_fips_2022
