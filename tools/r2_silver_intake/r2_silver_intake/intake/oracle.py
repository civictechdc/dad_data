"""Pure-stdlib header, ZIP-member, PDF, SHA-dedup, and PII intake oracle."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
import functools
import re
from typing import Any
import urllib.parse

from r2_silver_intake.intake.json_pii_scan import normalize_r2_key_path
from r2_silver_intake.intake.overrides import (
    DEFAULT_OVERRIDES_PATH,
    IntakeOverride,
    load_intake_overrides,
    match_intake_override,
)

ELECTION_YEAR_RE = re.compile(r"(?<!\d)(20(?:0\d|1\d|2\d|30))(?!\d)")
VERSION_TOKEN_RE = re.compile(r"\b\d+(?:\.\d+){2,}\b")
RUN_DATE_RE = re.compile(r"run\s*date\s*:\s*\d{1,2}/\d{1,2}/\d{2,4}", re.IGNORECASE)
SUMMARY_HEADER_RE = re.compile(
    r"\bsummary\s+rept\b|"
    r"(?=.*\bofficial\s+results\b)(?=.*\bregistered\s+voters\b)(?=.*\bballots\s+cast\b)",
    re.IGNORECASE | re.DOTALL,
)
PII_MEMBER_PATTERNS = (
    "exit checklist",
    "voter participation",
    "voter list",
    "voter roll",
    "absentee request",
    "provisional list",
    "poll book",
)
STATE_NAME_TO_ABBR: dict[str, str] = {
    "alabama": "AL",
    "alaska": "AK",
    "arizona": "AZ",
    "arkansas": "AR",
    "california": "CA",
    "colorado": "CO",
    "connecticut": "CT",
    "delaware": "DE",
    "district of columbia": "DC",
    "florida": "FL",
    "georgia": "GA",
    "hawaii": "HI",
    "idaho": "ID",
    "illinois": "IL",
    "indiana": "IN",
    "iowa": "IA",
    "kansas": "KS",
    "kentucky": "KY",
    "louisiana": "LA",
    "maine": "ME",
    "maryland": "MD",
    "massachusetts": "MA",
    "michigan": "MI",
    "minnesota": "MN",
    "mississippi": "MS",
    "missouri": "MO",
    "montana": "MT",
    "nebraska": "NE",
    "nevada": "NV",
    "new hampshire": "NH",
    "new jersey": "NJ",
    "new mexico": "NM",
    "new york": "NY",
    "north carolina": "NC",
    "north dakota": "ND",
    "ohio": "OH",
    "oklahoma": "OK",
    "oregon": "OR",
    "pennsylvania": "PA",
    "rhode island": "RI",
    "south carolina": "SC",
    "south dakota": "SD",
    "tennessee": "TN",
    "texas": "TX",
    "utah": "UT",
    "vermont": "VT",
    "virginia": "VA",
    "washington": "WA",
    "west virginia": "WV",
    "wisconsin": "WI",
    "wyoming": "WY",
}

KNOWN_MISLABELED_MIRROR_KEYS: dict[str, tuple[str, str, str]] = {
    "raw/fetched-tier-bc/tier4_serp_ga/cvr_mirror/ga_fayette_2024_cvr.csv": (
        "MISLABELED_STATE",
        "quarantine_remap_county",
        "Fayette URL served Forsyth County 2024 General CVR (SHA-256 duplicate of ga_forsyth).",
    ),
    "raw/fetched-tier-bc/tier4_serp_in/cvr/in_carroll_2022_cvr.pdf": (
        "MISLABELED_CYCLE",
        "quarantine_exclude_non_cvr",
        "Labeled 2022 CVR, content is 2020 General Election official results summary PDF.",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz": (
        "MISLABELED_STATE",
        "quarantine_remap_state",
        "Filed under DC, content header is 2024 Gasconade Primary (MO).",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz_csv.csv.gz": (
        "MISLABELED_STATE",
        "quarantine_remap_state",
        "Filed under DC, duplicate of xyz.csv.gz containing 2024 Gasconade Primary (MO).",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/id/kootenai_nov2024_from_or_dir.csv.gz": (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        "Upstream URL filed under /Oregon/, exact SHA-256 duplicate of Idaho 2024 Kootenai CVR.",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz": (
        "MISLABELED_CYCLE",
        "quarantine_remap_cycle",
        "Labeled 2026, header is Erie General Election 2020.",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__lycoming__cvr.csv.gz": (
        "MISLABELED_CYCLE",
        "quarantine_remap_cycle",
        "Labeled 2026, header is November 3, 2020 General Election.",
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
        "mclean_not_including_city_of_bloomington__McLean_IL_2022_Primary.csv.gz"
    ): (
        "MISLABELED_STATE",
        "quarantine_remap_state",
        (
            "Filed under CA 2022_primaries, content is McLean County, IL "
            "June 28, 2022 General Primary CVR."
        ),
    ),
    (
        "raw/fetched-tier-bc/tier14_greedy_wave5/aud_MO/"
        "57de30_MST-2026-Post-Election-Audit-Report.pdf"
    ): (
        "MISLABELED_STATE",
        "quarantine_remap_state",
        (
            "Filed under aud_MO, OCR text is Clay County, FL Form DS-DE 107 "
            "Voting System Post-Election Audit Report (04/14/2026)."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/"
        "pre2024__seneca__CVRArchive_1646_1583_0_510404.zip"
    ): (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        (
            "Filed under OH Seneca, exact SHA-256 duplicate of Galveston County, TX CVR "
            "(Bacliff MUD, City of Dickinson, TX-14)."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Wood__CVR_11-2-2021.xlsx": (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        (
            "Filed under WI Wood, exact SHA-256 duplicate of Erie County, OH CVR "
            "(City of Sandusky / Huron SD)."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Wood__CVR_11-3-2020.xlsx": (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        (
            "Filed under WI Wood, exact SHA-256 duplicate of Erie County, OH CVR "
            "(City of Sandusky / Erie County Health District)."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Wood__CVR_11-5-2019.xlsx": (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        (
            "Filed under WI Wood, exact SHA-256 duplicate of Erie County, OH CVR "
            "(City of Sandusky / Bay View / Castalia)."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Wood__CVR_3-17-2020.xlsx": (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        (
            "Filed under WI Wood, exact SHA-256 duplicate of Erie County, OH CVR "
            "(March 17, 2020 Primary)."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Wood__CVR_5-3-2022.xlsx": (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        (
            "Filed under WI Wood, exact SHA-256 duplicate of Erie County, OH CVR "
            "(May 3, 2022 Primary)."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Wood__CVR_5-4-2021.xlsx": (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        (
            "Filed under WI Wood, exact SHA-256 duplicate of Erie County, OH CVR "
            "(City of Vermilion / Huron City SD / Margaretta SD)."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Wood__CVR_8-2-2022.xlsx": (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        (
            "Filed under WI Wood, exact SHA-256 duplicate of Erie County, OH CVR "
            "(OH 13th District / Huron precinct 0003 HUR C)."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__riverside__Election_Data_Nov_2020_1.zip"
    ): (
        "MISLABELED_COUNTY",
        "quarantine_remap_county",
        (
            "Filed under CA Riverside (and duplicated under TX Cameron); multi-county archive "
            "starting with Tuolumne County 2020 General CVR."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__riverside__Election_Data_Nov_2020_1.zip.part000"
    ): (
        "MISLABELED_COUNTY",
        "quarantine_remap_county",
        (
            "Part 000 of CA Riverside / TX Cameron duplicate multi-county archive "
            "starting with Tuolumne 2020 General CVR."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__riverside__Election_Data_Nov_2020_1.zip.part001"
    ): (
        "MISLABELED_COUNTY",
        "quarantine_remap_county",
        (
            "Part 001 of CA Riverside / TX Cameron duplicate multi-county archive "
            "starting with Tuolumne 2020 General CVR."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__riverside__Election_Data_Nov_2020_1.zip.part002"
    ): (
        "MISLABELED_COUNTY",
        "quarantine_remap_county",
        (
            "Part 002 of CA Riverside / TX Cameron duplicate multi-county archive "
            "starting with Tuolumne 2020 General CVR."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__riverside__Election_Data_Nov_2020_1.zip.part003"
    ): (
        "MISLABELED_COUNTY",
        "quarantine_remap_county",
        (
            "Part 003 of CA Riverside / TX Cameron duplicate multi-county archive "
            "starting with Tuolumne 2020 General CVR."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Cameron__Election_Data_Nov_2020.zip": (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        (
            "Filed under TX Cameron (exact SHA-256 duplicate of CA Riverside multi-county "
            "archive starting with Tuolumne 2020 General CVR)."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Cameron__Election_Data_Nov_2020.zip.part000": (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        (
            "Part 000 of TX Cameron / CA Riverside duplicate multi-county archive "
            "starting with Tuolumne 2020 General CVR."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Cameron__Election_Data_Nov_2020.zip.part001": (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        (
            "Part 001 of TX Cameron / CA Riverside duplicate multi-county archive "
            "starting with Tuolumne 2020 General CVR."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Cameron__Election_Data_Nov_2020.zip.part002": (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        (
            "Part 002 of TX Cameron / CA Riverside duplicate multi-county archive "
            "starting with Tuolumne 2020 General CVR."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Cameron__Election_Data_Nov_2020.zip.part003": (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        (
            "Part 003 of TX Cameron / CA Riverside duplicate multi-county archive "
            "starting with Tuolumne 2020 General CVR."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip": (
        "MISLABELED_STATE",
        "quarantine_remap_state",
        (
            "Filed under WI Sauk, content is Taylor County, TX CVR "
            "(Abilene City Council, Blackwell C.I.S.D., Wylie I.S.D.)."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/mi/"
        "Oakland-CVRExport-7-5-2022_09-27-25_AM.zip"
    ): (
        "MISLABELED_STATE",
        "quarantine_remap_state",
        "Filed under MI Oakland, content is CA 2021 Gavin Newsom Recall election CVR.",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Erath__CVR_November_2020.zip": (
        "MISLABELED_COUNTY",
        "quarantine_remap_county",
        (
            "Filed under TX Erath, content is Galveston County, TX CVR "
            "(Bacliff MUD, Dickinson, League City, Tiki Island)."
        ),
    ),
    "raw/fetched-tier-bc/tier4_serp_mo/cvr/mo_boone_cvr.csv.gz": (
        "MISLABELED_COUNTY",
        "quarantine_remap_county",
        (
            "Named mo_boone_cvr.csv.gz, content is Greene County, MO CVR "
            "(US Rep District 7, 31st Judicial Circuit)."
        ),
    ),
    "raw/fetched-tier-bc/tier4_serp_wy/wy_rds_precinct_school_districts.geojson.gz": (
        "MISLABELED_STATE",
        "quarantine_remap_state",
        (
            "Filed under WY, content is Minnesota school districts "
            "(Braham ISD 314 and neighboring MN districts)."
        ),
    ),
    "raw/fetched-tier-bc/tier4_serp_ar/cvr_mirror/ar_faulkner_2020_manifest.csv": (
        "NON_CVR_MANIFEST",
        "quarantine_exclude_non_cvr",
        (
            "Non-CVR manifest CSV mixed into ar_faulkner CVR folder "
            "(Type, Print Version (Official), Print Version (Facsimile) columns)."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
        "pre2024__cheboygan__SheboyganNovemberGeneral2020202009150914bdf.cvr_1.zip"
    ): (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        "Filed under MI Cheboygan, content is Sheboygan County, WI November 2020 General CVR.",
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
        "pre2024__cheboygan__SheboyganNovemberGeneral2020202009150914bdf.cvr_1_2.zip"
    ): (
        "MISLABELED_STATE",
        "quarantine_dedup_cross_state",
        "Filed under MI Cheboygan, content is Sheboygan County, WI November 2020 General CVR.",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/nm/Otero__CvrExport.json.gz": (
        "DUPLICATE_UNRESOLVED_DOMINION_JSON",
        "quarantine_dedup_resolved_zip",
        (
            "Unresolved Dominion JSON duplicate of already-resolved "
            "nm/Otero__CVR_Export_20220120105928.zip."
        ),
    ),
    **{
        f"raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/pre2024__alcona__CvrExport_{i}.json.gz": (
            "DUPLICATE_UNRESOLVED_DOMINION_JSON",
            "quarantine_dedup_resolved_zip",
            (
                "Unresolved Dominion JSON duplicate of already-resolved "
                "mi/pre2024__alcona__AlconaCVR.zip."
            ),
        )
        for i in range(12)
    },
    **{
        f"raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/pre2024__gogebic__CvrExport_{i}.json.gz": (
            "DUPLICATE_UNRESOLVED_DOMINION_JSON",
            "quarantine_dedup_resolved_zip",
            (
                "Unresolved Dominion JSON duplicate of already-resolved "
                "mi/pre2024__gogebic__cvr__november_2020__CVR_Export_20220525113228.zip."
            ),
        )
        for i in (3, 7, 10, 11)
    },
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sheboygan__cvr.csv.gz": (
        "DUPLICATE_MIRROR_CVR",
        "quarantine_dedup_same_state",
        (
            "Exact 0-row-diff duplicate of "
            "wi/Sheboygan__SheboyganNovemberGeneral2020202009150914bdf.cvr.csv.gz."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__orange__Orange_Manifest_and_Batch_Reports_REQUIRES_PASSWORD.zip"
    ): (
        "NON_CVR_MANIFEST",
        "quarantine_exclude_non_cvr",
        "Batch/container manifest report with zero contest rows.",
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/"
        "pre2024__trumbull__Trumbull_County_OH_info.zip"
    ): (
        "NON_CVR_SUMMARY",
        "quarantine_exclude_non_cvr",
        "Summary/metadata CSV bundle; genuine CVR is oh/pre2024__trumbull__cvr.csv.gz.",
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/"
        "pre2024__clinton__Clinton_CVR_s_2019_to_2022.zip"
    ): (
        "NON_CVR_SCANNER_REPORT",
        "quarantine_exclude_non_cvr",
        "100% scanner hardware status report with zero contest votes.",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__la.csv.gz": (
        "UNMAPPED_VSAP_CODEBOOK",
        "quarantine_defer_vsap_parser",
        "Emits only BoxNumber metadata without VSAP CandidateCodes codebook parser (Wave 5).",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Bexar__CVR.csv.gz": (
        "MISLABELED_COUNTY",
        "quarantine_dedup_cross_county",
        (
            "Filed under TX Bexar, exact 5,868-line copy of Andrews County, TX 2020 General CVR "
            "(TX-11, HD-81, 8th Court of Appeals; 207 rows / 82,138 votes matching "
            "Andrews__cvr.csv.gz)."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Bexar__CVR.xlsx": (
        "MISLABELED_COUNTY",
        "quarantine_dedup_cross_county",
        (
            "Filed under TX Bexar, exact copy of Andrews County, TX 2020 General CVR "
            "(TX-11, HD-81, 8th Court of Appeals; 207 rows / 82,138 votes matching "
            "Andrews__CVRAndrewsTexas.xlsx)."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
        "pre2024__grand_traverse__Grand_Traverse_Nov_2020_Cast_Vote_Records_File.csv.gz"
    ): (
        "MISLABELED_STATE_AND_CYCLE",
        "quarantine_mislabel",
        (
            "Path claims MI Grand Traverse Nov 2020, but payload header is "
            "'Fayette 2022 05 24 Gen Prim' (Georgia GOP primary US Senate: "
            "Gary W. Black, Herschel Walker, Brian Kemp, Raphael Warnock)."
        ),
    ),
}

KNOWN_DUPLICATE_MIRROR_KEYS: dict[str, tuple[str, str, str]] = {
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__clatsop__Nov2020CVR_1.xlsx": (
        "DUPLICATE_MIRROR_CVR",
        "quarantine_dedup_same_state",
        "Exact duplicate of or/pre2024__clatsop__cvr.csv.gz.",
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/"
        "pre2024__columbia__Cast-Vote-Record_11-2020ColumbiaOR.xlsx"
    ): (
        "DUPLICATE_MIRROR_CVR",
        "quarantine_dedup_same_state",
        "Exact duplicate of or/pre2024__columbia__Columbia_OR.csv.gz.",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__coos__cvr.csv.gz": (
        "DUPLICATE_MIRROR_CVR",
        "quarantine_dedup_same_state",
        "Exact duplicate of or/pre2024__coos__November32020GeneralElectionCVR.csv.gz.",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__deschutes__cvr.csv.gz": (
        "DUPLICATE_MIRROR_CVR",
        "quarantine_dedup_same_state",
        (
            "Exact duplicate of or/pre2024__deschutes__"
            "OR_Deschutes_2020_Nov_General_Official_Election.cvr.csv.gz "
            "(cvr.csv.gz has Excel-corrupted '1-Dec' precinct tokens)."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__douglas__cvr.csv.gz": (
        "DUPLICATE_MIRROR_CVR",
        "quarantine_dedup_same_state",
        (
            "Exact duplicate of or/pre2024__douglas__"
            "November_2020_Douglas_County_General.cvr.csv.gz."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/"
        "pre2024__lincoln__LincolnORCast_Vote_Records_11032020.xlsx"
    ): (
        "DUPLICATE_MIRROR_CVR",
        "quarantine_dedup_same_state",
        "Exact duplicate of or/pre2024__lincoln__cvr.csv.gz.",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__polk__CVR__Export.xlsx": (
        "DUPLICATE_MIRROR_CVR",
        "quarantine_dedup_same_state",
        "Exact duplicate of or/pre2024__polk__cvr.csv.gz.",
    ),
}

KNOWN_MIRROR_INNER_DUPLICATES: dict[str, tuple[str, str, str]] = {
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/oh/Harden_CVRs_2019_to_2022.zip": (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact inner-member duplicate (repacked timestamps; inner SHA 2303bd42a09d52a1, "
            "8/8 members; 15,472 rows / 490,264 votes) of canonical keeper "
            "oh/pre2024__hardin__Hardin_2019_to_2022_CVR.zip."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/oh/"
        "Wyandot_OH_Nov2020_Nov2021_May2022.zip"
    ): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact outer+inner duplicate (inner SHA 3a149e88a1c5442d, 6/6 members; "
            "4,134 rows / 307,165 votes) of canonical keeper "
            "oh/pre2024__wyandot__Wyandot_OH_Nov2020_Nov2021_May2022.zip."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/oh/"
        "VanWert_OH_Nov2020_Nov2021_May2022_CVR.zip"
    ): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact outer+inner duplicate (inner SHA f91e7d85b0420379, 3/3 members; "
            "7,220 rows / 512,567 votes) of canonical keeper "
            "oh/pre2024__vanwert__VanWert_OH_Nov2020_Nov2021_May2022_CVR.zip."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
        "san_luis_obispo__San_Luis_Obispo_CVRs_2020_and_June_2022_.zip"
    ): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact outer+inner duplicate (inner SHA 95576a0438f4ae44, 2/2 members; "
            "30,814 rows / 4,781,436 votes) of canonical keeper "
            "ca/pre2024__san_luis_obispo__San_Luis_Obispo_CVR_s_2020_and_June_2022.zip."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
        "glenn__2022_Primary_CVR_Export_Glenn_2022.zip"
    ): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact outer+inner duplicate (inner SHA 4220d7b4448e3292, 159/159 members; "
            "9,044 rows / 104,991 votes) of canonical keeper "
            "ca/pre2024__glenn__2022_Primary_CVR_Export_Glenn_2022.zip."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
        "glenn__CVR_Export_20220518140049_2_.zip"
    ): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact outer+inner duplicate (inner SHA 8bc0ab48ceffd1e5, 283/283 members; "
            "5,882 rows / 212,720 votes) of canonical keeper "
            "ca/pre2024__glenn__Glenn_CVR_Export_20220518140049.zip."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/mi/"
        "Alger_County_MI_Aug_2022_Prim_json.zip"
    ): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact outer+inner duplicate (inner SHA e1054515f5910ac5, 16/16 members; "
            "545 rows / 20,213 votes) of canonical keeper "
            "mi/pre2024__alger__2022_august_primary__CVR_Export_20220817152738.zip."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
        "pre2024__charlevoix__CVR_Charlavoix_County_MI.zip"
    ): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact inner-member duplicate (repacked timestamps, typo 'Charlavoix'; "
            "inner SHA d95fbd9453626204, 16/16 members; 4,875 rows / 741,882 votes) of "
            "canonical keeper mi/pre2024__charlevoix__CVR_Export_20220316153101.zip."
        ),
    ),
    ("raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/pre2024__oceana__CVR_Export_Nov_2020_1.zip"): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact inner-member duplicate (repacked timestamps; inner SHA 58540a4c9bfc5f73, "
            "16/16 members; 6,184 rows / 570,588 votes) of canonical keeper "
            "mi/pre2024__oceana__CVR_Export_20220831120027.zip."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
        "pre2024__wayne__CVR_Export_20240422165853.zip"
    ): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact inner-member duplicate (renamed CSV member, identical CRC32 147735cb; "
            "inner SHA 87be0882290329dc, 285,503,243 B; 19,554 rows / 3,004,630 votes) of "
            "canonical keeper mi/pre2024__wayne__CVR_Export_20220419122825.zip."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
        "pre2024__manistee__CVR_Export_20220826160046_1.zip"
    ): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact inner-member duplicate excluding 18 macOS __MACOSX/._* AppleDouble files "
            "(inner SHA e8fea36ded47e6cd, 18/18 real members; 696 rows / 68,247 votes) of "
            "canonical keeper mi/pre2024__manistee__CVR_Export_20220826160046.zip."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Green__CVR_Export_20220830100944.zip": (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact Dominion payload duplicate (14/15 manifests identical, SplitFilesPerBatch "
            "diff only; sessions multiset SHA b30f0278454f5392, 7,715 sessions; "
            "2,366 rows / 100,409 votes) of canonical keeper "
            "wi/Green__CVR_Export_20220830100818.zip."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/nv/"
        "Nevada_Douglas_County_Primary_2022_CVR_Export_THIRD_20220816161055.zip"
    ): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact Dominion payload duplicate (14/15 manifests identical, "
            "IncludeOnlyPublishedResultContainers diff only; sessions multiset SHA "
            "936abd5f98b4c9d9, 18,163 sessions; 14,685 rows / 196,599 votes) of canonical "
            "keeper 2022_primaries/nv/"
            "Nevada_Douglas_County_Primary_2022_CVR_Export_FIRST_20220816154915.zip."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/oh/adams_ohio.zip": (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact outer+inner duplicate (inner SHA 97a7c2232395526b, 145/145 members; "
            "2,712 rows / 52,290 votes) of canonical keeper "
            "oh/pre2024__adams__Adams_OH_CVR_Export_20220908094818.zip."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/il/"
        "Pike__03Nov2020_IL_General_Clinton_CVR-7-7-2022.xlsx"
    ): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact raw SHA-256 95cc3387 duplicate (2,329 rows / 294,148 votes) of "
            "canonical keeper il/Clinton__03Nov2020_IL_General_Clinton_CVR-7-7-2022.xlsx."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/"
        "Orr__Sue_McDonald_-_CastVoteRecord11032020_EC_ORR_1_.xlsx"
    ): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact raw SHA-256 accc76ce duplicate (1,417 rows / 410,057 votes) of "
            "canonical keeper wi/Eu_Claire__Sue_McDonald_-_CastVoteRecord11032020_EC_ORR.xlsx."
        ),
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/"
        "Orr__Sue_McDonald_-_CastVoteRecord11032020_EC_ORR_3_.xlsx"
    ): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact raw SHA-256 accc76ce triplicate (1,417 rows / 410,057 votes) of "
            "canonical keeper wi/Eu_Claire__Sue_McDonald_-_CastVoteRecord11032020_EC_ORR.xlsx."
        ),
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/nv/2024__clark__cvr.csv.gz": (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact line-identical duplicate on lines 1..1,033,288 after stripping 226 trailing "
            "commas on line 0 (133,247/133,247 canonical rows & 23,947,485 votes match 100%; "
            "empty jurisdiction_name='') of canonical keeper "
            "nv/2024__clark__cvr_Clark_2024.zip (jurisdiction_name='NV')."
        ),
    ),
    ("raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_glenn_cvr_export_20250109.zip"): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact raw SHA-256 778dbafee66477eb duplicate (261/261 members; "
            "8,541 rows / 217,595 votes) of canonical keeper "
            "tier4_serp_ca/cvr_mirror/ca_glenn_2024_cvr.zip."
        ),
    ),
    ("raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_glenn_json_bundle.tar.gz"): (
        "EXACT_INNER_DUPLICATE",
        "quarantine_dedup_inner_hash",
        (
            "Exact 261/261 inner-member SHA-256 duplicate tar bundle "
            "(8,541 rows / 217,595 votes) of canonical keeper "
            "tier4_serp_ca/cvr_mirror/ca_glenn_2024_cvr.zip."
        ),
    ),
}

KNOWN_ENCRYPTED_ARCHIVE_KEYS: dict[str, tuple[str, str, str]] = {
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
        "san_diego__Vote_Cast_2022_GP_San_Diego.zip"
    ): (
        "ENCRYPTED_ARCHIVE",
        "quarantine_encrypted_archive",
        "Password-protected encrypted ZIP archive (San Diego 2022 GP); cannot extract without key.",
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__contracosta__CVR_Export_20220829091808.zip"
    ): (
        "ENCRYPTED_ARCHIVE",
        "quarantine_encrypted_archive",
        (
            "Password-protected encrypted ZIP archive (Contra Costa CVR_Export_20220829091808); "
            "cannot extract without key."
        ),
    ),
}

_KNOWN_ENCRYPTED_ARCHIVE_BASENAMES: dict[str, tuple[str, str, str]] = {
    key.rsplit("/", 1)[-1].lower(): entry for key, entry in KNOWN_ENCRYPTED_ARCHIVE_KEYS.items()
}

KNOWN_OPAQUE_UUID_ENR_KEYS: dict[str, tuple[str, str, str]] = {
    (
        "raw/fetched-tier-bc/tier18_greedy_2026_terr/ar_tally_enr/"
        "ar_20260106_232c8b44_2026_january_special_election_FullDataFile.json.gz"
    ): (
        "OPAQUE_UUID_ENR",
        "quarantine_opaque_uuid_enr",
        (
            "AR Tally ENR payload contains opaque UUIDs only (ContestID/ChoiceID/PartyID/"
            "VoteTypeID) with no ContestName/Name and no sibling lookup manifest in ar_tally_enr/."
        ),
    ),
    (
        "raw/fetched-tier-bc/tier18_greedy_2026_terr/ar_tally_enr/"
        "ar_20260203_d70c4503_2026_special_runoff_election_FullDataFile.json.gz"
    ): (
        "OPAQUE_UUID_ENR",
        "quarantine_opaque_uuid_enr",
        (
            "AR Tally ENR payload contains opaque UUIDs only (ContestID/ChoiceID/PartyID/"
            "VoteTypeID) with no ContestName/Name and no sibling lookup manifest in ar_tally_enr/."
        ),
    ),
    (
        "raw/fetched-tier-bc/tier18_greedy_2026_terr/ar_tally_enr/"
        "ar_20260303_55355810_2026_special_general_FullDataFile.json.gz"
    ): (
        "OPAQUE_UUID_ENR",
        "quarantine_opaque_uuid_enr",
        (
            "AR Tally ENR payload contains opaque UUIDs only (ContestID/ChoiceID/PartyID/"
            "VoteTypeID) with no ContestName/Name and no sibling lookup manifest in ar_tally_enr/."
        ),
    ),
    (
        "raw/fetched-tier-bc/tier18_greedy_2026_terr/ar_tally_enr/"
        "ar_20260303_7f77a178_2026_preferential_primary_FullDataFile.json.gz"
    ): (
        "OPAQUE_UUID_ENR",
        "quarantine_opaque_uuid_enr",
        (
            "AR Tally ENR payload contains opaque UUIDs only (ContestID/ChoiceID/PartyID/"
            "VoteTypeID) with no ContestName/Name and no sibling lookup manifest in ar_tally_enr/."
        ),
    ),
    (
        "raw/fetched-tier-bc/tier18_greedy_2026_terr/ar_tally_enr/"
        "ar_20260331_b412bdef_2026_primary_runoff_FullDataFile.json.gz"
    ): (
        "OPAQUE_UUID_ENR",
        "quarantine_opaque_uuid_enr",
        (
            "AR Tally ENR payload contains opaque UUIDs only (ContestID/ChoiceID/PartyID/"
            "VoteTypeID) with no ContestName/Name and no sibling lookup manifest in ar_tally_enr/."
        ),
    ),
    (
        "raw/fetched-tier-bc/tier18_greedy_2026_terr/ar_tally_enr/"
        "ar_20260602_4dfe2063_special_primary_house_44_FullDataFile.json.gz"
    ): (
        "OPAQUE_UUID_ENR",
        "quarantine_opaque_uuid_enr",
        (
            "AR Tally ENR payload contains opaque UUIDs only (ContestID/ChoiceID/PartyID/"
            "VoteTypeID) with no ContestName/Name and no sibling lookup manifest in ar_tally_enr/."
        ),
    ),
    (
        "raw/fetched-tier-bc/tier18_greedy_2026_terr/ar_tally_enr/"
        "ar_20260630_fefa84d5_special_primary_runoff_house_44_FullDataFile.json.gz"
    ): (
        "OPAQUE_UUID_ENR",
        "quarantine_opaque_uuid_enr",
        (
            "AR Tally ENR payload contains opaque UUIDs only (ContestID/ChoiceID/PartyID/"
            "VoteTypeID) with no ContestName/Name and no sibling lookup manifest in ar_tally_enr/."
        ),
    ),
    (
        "raw/fetched-tier-bc/tier18_greedy_2026_terr/ar_tally_enr/"
        "ar_20260804_e7ecbe00_special_general_house_44_FullDataFile.json.gz"
    ): (
        "OPAQUE_UUID_ENR",
        "quarantine_opaque_uuid_enr",
        (
            "AR Tally ENR payload contains opaque UUIDs only (ContestID/ChoiceID/PartyID/"
            "VoteTypeID) with no ContestName/Name and no sibling lookup manifest in ar_tally_enr/."
        ),
    ),
    (
        "raw/fetched-tier-bc/tier18_greedy_2026_terr/ar_tally_enr/"
        "ar_20260818_4b025e66_2026_primary_special_election_FullDataFile.json.gz"
    ): (
        "OPAQUE_UUID_ENR",
        "quarantine_opaque_uuid_enr",
        (
            "AR Tally ENR payload contains opaque UUIDs only (ContestID/ChoiceID/PartyID/"
            "VoteTypeID) with no ContestName/Name and no sibling lookup manifest in ar_tally_enr/."
        ),
    ),
}

KNOWN_MANUAL_REVIEW_GATES: dict[str, tuple[str, str, str]] = {
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/vt/Hubbardton_File_4.zip": (
        "PII_REVIEW_REQUIRED",
        "hold_visual_pii_review",
        (
            "Contains 'Exit checklist.pdf' and 'November 2020 Voter Participation.pdf' "
            "requiring visual PII check."
        ),
    ),
    "raw/fetched-tier-bc/tier4_serp_ma/cvr/ma_pelham_cvr.pdf": (
        "OCR_REQUIRED",
        "hold_for_ocr",
        "Valid 14-page scanned image PDF with no embedded text layer; OCR required before parsing.",
    ),
}

_COUNTY_TOKEN_RE = re.compile(
    r"^(?:[a-z]{2}_)?([a-z][a-z]+?)(?:_\d{4}[a-z]?|_cvr|_gen|_primary|\.csv|\.pdf|\.zip|\.gz|$)",
    re.IGNORECASE,
)
_GENERIC_STEMS = frozenset({"cvr", "ballot", "export", "file", "xyz", "data", "results"})
_PART_SUFFIX_RE = re.compile(r"\.part\d+$", re.IGNORECASE)


def strip_part_suffix(r2_key: str) -> str:
    """Strip trailing ``.partNNN`` chunk suffix from an R2 key when present."""
    return _PART_SUFFIX_RE.sub("", normalize_r2_key_path(r2_key))


def lookup_known_mirror_entry(
    r2_key: str,
    mapping: dict[str, tuple[str, str, str]],
) -> tuple[str, str, str] | None:
    """Look up an R2 key with normalized, case-insensitive, and ``.partNNN`` fallback."""
    norm_key = normalize_r2_key_path(r2_key)
    if norm_key in mapping:
        return mapping[norm_key]
    base_key = strip_part_suffix(norm_key)
    if base_key in mapping:
        return mapping[base_key]
    norm_low, base_low = norm_key.lower(), base_key.lower()
    prefix_low = f"{base_low}.part" if base_low != norm_low else ""
    for known_key, entry in mapping.items():
        kl = normalize_r2_key_path(known_key).lower()
        if kl in (norm_low, base_low) or (prefix_low and kl.startswith(prefix_low)):
            return entry
    return None


def lookup_known_encrypted_archive_entry(
    r2_key: str,
) -> tuple[str, str, str] | None:
    """Look up an R2 key against known encrypted/password-protected archives."""
    norm_key = normalize_r2_key_path(r2_key)
    exact = lookup_known_mirror_entry(norm_key, KNOWN_ENCRYPTED_ARCHIVE_KEYS)
    if exact is not None:
        return exact
    return _KNOWN_ENCRYPTED_ARCHIVE_BASENAMES.get(
        strip_part_suffix(norm_key).rsplit("/", 1)[-1].lower()
    )


def _unique_preserve_order(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


@dataclass(frozen=True)
class MirrorFileInput:
    """Bounded header and archive metadata extracted from one mirror object."""

    r2_key: str
    state_folder: str = ""
    expected_year: str = ""
    sha256: str = ""
    header_text: str = ""
    zip_members: tuple[str, ...] = ()
    pdf_pages: int = 0
    source_url: str = ""
    bytes_size: int = 0


@dataclass(frozen=True)
class MirrorIntakeVerdict:
    """Fail-closed intake verdict controlling L0->L1 mirror admission."""

    r2_key: str
    verdict: str
    admissible_for_l1: bool
    reasons: tuple[str, ...]
    detected_years: tuple[str, ...]
    pii_flags: tuple[str, ...]
    duplicate_keys: tuple[str, ...]
    quarantine_action: str


def extract_election_years(text: str) -> list[str]:
    """Extract plausible 4-digit election years (2000-2030), ignoring version/run-date tokens."""
    if not text:
        return []
    cleaned = VERSION_TOKEN_RE.sub(" ", text)
    cleaned = RUN_DATE_RE.sub(" ", cleaned)
    return _unique_preserve_order(ELECTION_YEAR_RE.findall(cleaned))


def detect_pii_zip_members(member_names: Iterable[str]) -> list[str]:
    """Flag archive members whose filenames suggest individual voter lists or checklists."""
    flagged: list[str] = []
    for name in member_names:
        low = str(name).lower()
        if any(marker in low for marker in PII_MEMBER_PATTERNS):
            flagged.append(str(name))
    return _unique_preserve_order(flagged)


def detect_summary_report_header(text: str) -> bool:
    """Return True when a file labeled as CVR actually looks like an election summary report."""
    if not text:
        return False
    return bool(SUMMARY_HEADER_RE.search(text))


def _state_from_url(url: str) -> str:
    if not url:
        return ""
    decoded = urllib.parse.unquote(urllib.parse.urlparse(url).path).lower()
    segments = [seg.strip() for seg in decoded.split("/") if seg.strip()]
    for seg in segments:
        if seg in STATE_NAME_TO_ABBR:
            return STATE_NAME_TO_ABBR[seg]
    return ""


def _county_token_from_key(r2_key: str) -> str:
    name = r2_key.rsplit("/", 1)[-1].lower()
    name = re.sub(r"\.(?:csv|xlsx|xls|pdf|zip|gz|tar)+$", "", name)
    match = _COUNTY_TOKEN_RE.match(name)
    if not match:
        return ""
    tok = match.group(1)
    return "" if tok in _GENERIC_STEMS or tok.isdigit() else tok


def detect_cross_folder_sha_duplicates(
    records: Sequence[MirrorFileInput],
) -> dict[str, list[str]]:
    """Map each r2_key to sibling r2_keys sharing the same non-empty SHA-256 digest."""
    by_sha: dict[str, list[str]] = defaultdict(list)
    for rec in records:
        sha = rec.sha256.strip().lower()
        if sha:
            by_sha[sha].append(rec.r2_key)
    out: dict[str, list[str]] = {}
    for keys in by_sha.values():
        unique_keys = sorted(set(keys))
        if len(unique_keys) <= 1:
            continue
        for key in unique_keys:
            out[key] = [other for other in unique_keys if other != key]
    return out


@dataclass(frozen=True)
class RemapDirective:
    """Declarative metadata remap admitting a unique-signal misfiled mirror artifact."""

    r2_key: str
    remap_state: str | None = None
    remap_county: str | None = None
    remap_cycle: str | None = None
    remap_route: str | None = None
    reason: str = ""
    remapped_from_r2_key: str = ""


@functools.lru_cache(maxsize=4)
def _load_default_overrides_by_stat(
    path_str: str,
    mtime_ns: int,
    size: int,
) -> tuple[IntakeOverride, ...]:
    _ = (mtime_ns, size)
    return load_intake_overrides(path_str)


def _get_default_overrides() -> tuple[IntakeOverride, ...]:
    if not DEFAULT_OVERRIDES_PATH.is_file():
        return ()
    st = DEFAULT_OVERRIDES_PATH.stat()
    return _load_default_overrides_by_stat(str(DEFAULT_OVERRIDES_PATH), st.st_mtime_ns, st.st_size)


def lookup_mirror_quarantine_or_remap(
    r2_key: str,
    *,
    overrides: Sequence[IntakeOverride] | None = None,
) -> tuple[tuple[str, str, str] | None, RemapDirective | None]:
    """Resolve an R2 key to either a fail-closed quarantine entry or an audited S1 remap.

    Manual review gates (``KNOWN_MANUAL_REVIEW_GATES``), duplicates
    (``KNOWN_DUPLICATE_MIRROR_KEYS`` and ``KNOWN_MIRROR_INNER_DUPLICATES``), encrypted archives
    (``KNOWN_ENCRYPTED_ARCHIVE_KEYS``), and opaque UUID ENR payloads
    (``KNOWN_OPAQUE_UUID_ENR_KEYS``) ALWAYS fail closed and cannot be bypassed by remaps.
    Otherwise, an explicit ``IntakeOverride`` carrying any ``remap_*`` field returns
    ``(None, RemapDirective(...))`` even when ``r2_key`` remains recorded in
    ``KNOWN_MISLABELED_MIRROR_KEYS`` for historical lineage.
    """
    r2_key = normalize_r2_key_path(r2_key)
    for table in (
        KNOWN_MANUAL_REVIEW_GATES,
        KNOWN_DUPLICATE_MIRROR_KEYS,
        KNOWN_MIRROR_INNER_DUPLICATES,
    ):
        if (hit := lookup_known_mirror_entry(r2_key, table)) is not None:
            return (hit, None)
    if (enc := lookup_known_encrypted_archive_entry(r2_key)) is not None:
        return (enc, None)
    if (op := lookup_known_mirror_entry(r2_key, KNOWN_OPAQUE_UUID_ENR_KEYS)) is not None:
        return (op, None)

    active_overrides = _get_default_overrides() if overrides is None else overrides
    ov = match_intake_override(r2_key, active_overrides)
    if ov is None and (base_key := strip_part_suffix(r2_key)) != r2_key:
        ov = match_intake_override(base_key, active_overrides)
    if ov is not None and any(
        val is not None for val in (ov.remap_state, ov.remap_county, ov.remap_cycle, ov.remap_route)
    ):
        return (
            None,
            RemapDirective(
                r2_key=r2_key,
                remap_state=ov.remap_state,
                remap_county=ov.remap_county,
                remap_cycle=ov.remap_cycle,
                remap_route=ov.remap_route,
                reason=ov.reason,
                remapped_from_r2_key=ov.match_r2_key or r2_key,
            ),
        )

    known = lookup_known_mirror_entry(r2_key, KNOWN_MISLABELED_MIRROR_KEYS)
    if known is not None:
        return (known, None)
    if ov is not None and ov.format == "encrypted_archive_skip":
        return (("ENCRYPTED_ARCHIVE", "quarantine_encrypted_archive", ov.reason), None)
    return (None, None)


def evaluate_mirror_batch(
    records: Sequence[MirrorFileInput],
    *,
    overrides: Sequence[IntakeOverride] | None = None,
    apply_remap_overrides: bool = False,
) -> list[MirrorIntakeVerdict]:
    """Evaluate a batch of third-party mirror records with fail-closed L1 admission.

    When ``apply_remap_overrides=True`` or an explicit ``overrides`` sequence is provided,
    unique-signal keys covered by a ``RemapDirective`` are admitted as ``REMAPPED_ADMIT_L1``
    provided no PII, manual-gate, OCR, or cross-key duplicate checks fail, while all
    unremapped duplicates remain fail-closed.
    """
    by_key = {rec.r2_key: rec for rec in records}
    dup_map = detect_cross_folder_sha_duplicates(records)
    use_remaps = apply_remap_overrides or (overrides is not None)
    active_overrides: Sequence[IntakeOverride] | None = (
        (_get_default_overrides() if overrides is None else overrides) if use_remaps else None
    )
    verdicts: list[MirrorIntakeVerdict] = []

    for rec in records:
        reasons: list[str] = []
        detected_years = tuple(extract_election_years(rec.header_text))
        pii_flags = tuple(detect_pii_zip_members(rec.zip_members))
        dup_keys = tuple(dup_map.get(rec.r2_key, ()))
        verdict = "NEEDS_MANUAL_CHECK"
        action = "allow_with_audit_note"
        admissible = True

        remap_dir: RemapDirective | None = None
        if use_remaps:
            q_entry, remap_dir = lookup_mirror_quarantine_or_remap(
                rec.r2_key, overrides=active_overrides
            )
            if q_entry is not None:
                verdict, action, note = q_entry
                reasons.append(note)
                admissible = False
        else:
            known = (
                lookup_known_mirror_entry(rec.r2_key, KNOWN_MISLABELED_MIRROR_KEYS)
                or lookup_known_mirror_entry(rec.r2_key, KNOWN_DUPLICATE_MIRROR_KEYS)
                or lookup_known_mirror_entry(rec.r2_key, KNOWN_MIRROR_INNER_DUPLICATES)
                or lookup_known_encrypted_archive_entry(rec.r2_key)
                or lookup_known_mirror_entry(rec.r2_key, KNOWN_OPAQUE_UUID_ENR_KEYS)
            )
            gate = lookup_known_mirror_entry(rec.r2_key, KNOWN_MANUAL_REVIEW_GATES)
            if known is not None:
                verdict, action, note = known
                reasons.append(note)
                admissible = False
            elif gate is not None:
                verdict, action, note = gate
                reasons.append(note)
                admissible = False

        state_folder = (
            (
                remap_dir.remap_state
                if (remap_dir is not None and remap_dir.remap_state)
                else rec.state_folder
            )
            .strip()
            .upper()
        )
        url_state = _state_from_url(rec.source_url)
        if remap_dir is not None and remap_dir.remap_cycle:
            cycle_years = extract_election_years(remap_dir.remap_cycle)
            expected_year = cycle_years[0] if cycle_years else remap_dir.remap_cycle.strip()
        else:
            expected_year = rec.expected_year.strip()
        is_cvr_path = (
            (remap_dir.remap_route == "cvr_canonical")
            if (remap_dir is not None and remap_dir.remap_route)
            else ("cvr" in rec.r2_key.lower())
        )

        if pii_flags:
            reasons.append(f"PII-risk archive members: {', '.join(pii_flags)}")
            if verdict in {"NEEDS_MANUAL_CHECK", "VERIFIED_MATCH"}:
                verdict = "PII_REVIEW_REQUIRED"
                action = "hold_visual_pii_review"
            admissible = False

        if (
            state_folder
            and url_state
            and url_state != state_folder
            and not (remap_dir is not None and remap_dir.remap_state)
        ):
            reasons.append(f"Source URL indicates state {url_state} but folder is {state_folder}.")
            if verdict in {"NEEDS_MANUAL_CHECK", "VERIFIED_MATCH"}:
                verdict = "MISLABELED_STATE"
                action = "quarantine_remap_state"
            admissible = False

        if dup_keys:
            my_county = _county_token_from_key(rec.r2_key)
            for other_key in dup_keys:
                if (
                    use_remaps
                    and remap_dir is not None
                    and lookup_mirror_quarantine_or_remap(other_key, overrides=active_overrides)[0]
                    is not None
                ):
                    continue
                other = by_key.get(other_key)
                other_state = (other.state_folder.strip().upper() if other else "") or ""
                other_county = _county_token_from_key(other_key)
                if state_folder and other_state and other_state != state_folder:
                    reasons.append(f"Cross-state SHA-256 duplicate of {other_key} ({other_state}).")
                    if verdict in {"NEEDS_MANUAL_CHECK", "VERIFIED_MATCH"}:
                        verdict = "MISLABELED_STATE"
                        action = "quarantine_dedup_cross_state"
                    admissible = False
                elif my_county and other_county and my_county != other_county:
                    reasons.append(
                        f"Cross-county SHA-256 duplicate ({my_county} vs {other_county}): "
                        f"{other_key}."
                    )
                    if verdict in {"NEEDS_MANUAL_CHECK", "VERIFIED_MATCH"}:
                        verdict = "MISLABELED_STATE"
                        action = "quarantine_remap_county"
                    admissible = False

        if expected_year and detected_years and expected_year not in detected_years:
            reasons.append(
                f"Expected cycle {expected_year}, header detected {list(detected_years)}."
            )
            if verdict in {"NEEDS_MANUAL_CHECK", "VERIFIED_MATCH"}:
                verdict = "MISLABELED_CYCLE"
                action = "quarantine_remap_cycle"
            admissible = False

        if is_cvr_path and detect_summary_report_header(rec.header_text):
            reasons.append("Header resembles an election summary report rather than a CVR.")
            if verdict in {"NEEDS_MANUAL_CHECK", "VERIFIED_MATCH"}:
                verdict = "NON_CVR_SUMMARY_REPORT"
                action = "quarantine_exclude_non_cvr"
            admissible = False

        if rec.pdf_pages > 0 and not rec.header_text.strip():
            reasons.append(f"PDF has {rec.pdf_pages} pages with empty embedded text; OCR required.")
            if verdict in {"NEEDS_MANUAL_CHECK", "VERIFIED_MATCH"}:
                verdict = "OCR_REQUIRED"
                action = "hold_for_ocr"
            admissible = False

        if admissible and remap_dir is not None:
            verdict = "REMAPPED_ADMIT_L1"
            action = "admit_l1_remapped"
            reasons.append(f"Remapped from {remap_dir.remapped_from_r2_key}: {remap_dir.reason}")
        elif admissible and not reasons:
            if expected_year and expected_year in detected_years:
                verdict = "VERIFIED_MATCH"
                action = "admit_l1"
                reasons.append(f"Header year matches expected cycle {expected_year}.")
            else:
                verdict = "NEEDS_MANUAL_CHECK"
                action = "allow_with_audit_note"
                reasons.append("No mislabel, duplicate, or PII risk signals detected.")

        verdicts.append(
            MirrorIntakeVerdict(
                r2_key=rec.r2_key,
                verdict=verdict,
                admissible_for_l1=admissible,
                reasons=tuple(_unique_preserve_order(reasons)),
                detected_years=detected_years,
                pii_flags=pii_flags,
                duplicate_keys=dup_keys,
                quarantine_action=action,
            )
        )

    return verdicts


def _records_from_audit_json(payload: dict[str, Any]) -> list[MirrorFileInput]:
    records: list[MirrorFileInput] = []
    for entry in payload.get("all_files") or []:
        if not isinstance(entry, dict) or not entry.get("r2_key"):
            continue
        header_parts = [
            str(entry.get("header_title") or ""),
            str(entry.get("header_preview") or ""),
        ]
        members = entry.get("zip_members") or entry.get("member_names") or ()
        records.append(
            MirrorFileInput(
                r2_key=str(entry["r2_key"]),
                state_folder=str(entry.get("state_folder") or ""),
                expected_year=str(entry.get("expected_year") or ""),
                sha256=str(entry.get("sha256") or entry.get("sha256_prefix") or ""),
                header_text=" | ".join(p for p in header_parts if p),
                zip_members=tuple(str(m) for m in members),
                pdf_pages=int(entry.get("pdf_pages") or 0),
                source_url=str(entry.get("source_url") or ""),
                bytes_size=int(entry.get("bytes") or 0),
            )
        )
    return records


def check_geo_state_consistency(
    source_r2_key: str,
    jurisdiction_name: str,
    *,
    valid_states: frozenset[str],
    remapped_state: str = "",
    overrides: Sequence[IntakeOverride] | None = None,
) -> dict[str, str] | None:
    """Detect archive/path state prefixes conflicting with reported US state jurisdiction.

    Honors an explicit ``remapped_state`` or an audited ``RemapDirective`` from
    ``overrides.json`` so S1 remapped files (e.g., ``wy_rds_precinct_school_districts`` -> ``MN``,
    ``Sauk__November2020_CVRs.zip`` -> ``TX``) validate against their true target state instead
    of failing on their original misfiled path prefix.
    """
    j_up = str(jurisdiction_name or "").strip().upper()
    rk_s = normalize_r2_key_path(str(source_r2_key or ""))
    if j_up not in valid_states:
        return None

    eff_remap = str(remapped_state or "").strip().upper()
    if not eff_remap:
        _, remap_dir = lookup_mirror_quarantine_or_remap(rk_s, overrides=overrides)
        if remap_dir is not None and remap_dir.remap_state:
            eff_remap = remap_dir.remap_state.strip().upper()
    if eff_remap:
        if eff_remap == j_up:
            return None
        return {
            "jurisdiction_name": j_up,
            "expected_dir_state": eff_remap,
            "source_r2_key": rk_s,
        }

    dir_states = [
        seg.upper() for seg in rk_s.split("/")[:-1] if len(seg) == 2 and seg.upper() in valid_states
    ]
    if dir_states and dir_states[-1] != j_up:
        return {
            "jurisdiction_name": j_up,
            "expected_dir_state": dir_states[-1],
            "source_r2_key": rk_s,
        }
    return None
