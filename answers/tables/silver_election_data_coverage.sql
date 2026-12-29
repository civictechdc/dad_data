-- Inventory of ballot records, election-results feeds, and official audit or canvass PDFs by place and election.
SELECT "Year", "State_Abbr", geo_code, election_type, county_fips_2022, geo_grain,
       canonical_geo_label, has_official_cvr, has_mirror_cvr, cvr_residual_reporting_mode,
       cvr_reconciliation_grade, has_enr, enr_all_precincts_reported, enr_has_ballot_modes,
       official_pdf_doc_count, official_audit_pdf_count, official_canvass_pdf_count
FROM silver_coverage_rollup
