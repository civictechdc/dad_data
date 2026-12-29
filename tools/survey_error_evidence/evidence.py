"""Builds the spreadsheet that shows where errors in the federal election survey come from.

It reads the government's joined file, the inputs of its joining scripts, and the vendored list
of moved rows (sources/survey_moved_rows.csv). See README.md for the downloads.
"""

import argparse
from collections.abc import Mapping, Sequence
import csv
from datetime import UTC, datetime
import hashlib
import io
from pathlib import Path
import re
import zipfile

import numpy as np
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
import pandas as pd

SITE = "https://www.eac.gov/sites/default/files/2026-09/"
DEFAULT_MOVED_ROWS = Path(__file__).resolve().parents[2] / "sources" / "survey_moved_rows.csv"
MOVED_ROWS_COLUMNS = ("eavs_row_id", "numbers_are_on", "columns")
_MOVED_ROW_YEAR_RE = re.compile(r"\A\d{4}\Z")
_MOVED_ROW_STATE_RE = re.compile(r"\A[A-Z]{2}\Z")
# More than this many times above or below an office's other years counts as off.
FACTOR = 1.5
MACHINES = {
    "drenovvpat_count1": "QF7a_Num",
    "drevvpat_count1": "QF7b_Num",
    "bmd_count1": "QF7c_Num",
}
# States where the order of PK_ID doesn't explain the 2012 machine counts, and why.
NOT_BY_ORDER = {"AL": "no, 2010 looks traded instead", "CT": "in part"}
ST_MARYS = "2403700000"  # The match gives 89 machines, but 2014 has 301.
# Published reference figures from the 2006 EAC EAVS Report, Table B.
REPORT_2006_TABLE_B = {
    "undeliverable": 129803,
    "unofficial_envelope": 2993,
}
BASE_NOTES = [
    (
        "What this is",
        (
            "Evidence for two draft reports on the Election Administration and Voting Survey (EAVS). "
            "Numbers are computed directly from the local input files listed with SHA-256 checksums below."
        ),
    ),
    (
        "Joined file",
        f"EAVS_Time_Series_2004_2024.xlsx (v2.0): {SITE}EAVS_Time_Series_2004_2024.xlsx",
    ),
    ("Scripts and yearly inputs", f"{SITE}Files_for_Replication_Analysis.zip"),
    (
        "2006 Report Table B reference figures",
        (
            "Tab 4 compares 2006 raw file sums against published reference figures from the "
            "2006 EAC EAVS Report, Table B (129,803 Undeliverable; 2,993 Returned in unofficial envelope)."
        ),
    ),
    (
        "Tabs 1 to 3",
        "Errors made or changed by the joining scripts. Tab 3 is a documented choice, not a slip.",
    ),
    ("Tab 4", "The names of two columns in the 2006 codebook look swapped."),
    (
        "Tabs 5 to 7",
        (
            "Numbers on the wrong office. They are the same in the single-year files, so the joining "
            "did not cause them."
        ),
    ),
    ("Tabs 8 and 9", "Numbers as offices or states filed them."),
    (
        'How "1.5x off" is measured',
        (
            "The number is compared with the middle (geometric mean) of the same office in the 2010 "
            "and 2014 surveys. More than 1.5 times above or below counts as off. In tab 5 one year is "
            "enough if the other has no number. Missing cells and negative EAC sentinel codes "
            "(-66, -77, -88, -99, -888888, -999999) are kept as NaN, excluded from 1.5x error counts, "
            "and reported separately as missingness."
        ),
    ),
    (
        "Tab 5, what is left out",
        (
            "Offices are listed only for the 16 states where matching by PK_ID puts most counts back. "
            "Alabama is left out: its 2012 counts agree with 2008 and 2018, so 2010 looks traded. "
            "Connecticut is left out: the order explains only part of its towns. St. Mary's County, "
            "Maryland, is left out: the match gives 89, but 2014 has 301."
        ),
    ),
    (
        '"After the move"',
        (
            "What the number would be if the list were matched the way described in the report. It is "
            "our inference, tested against other years or other questions, not a value the office "
            "confirmed."
        ),
    ),
]


def file_sha256(path: Path, *, chunk_size: int = 1_048_576) -> str:
    """Return the hex SHA-256 digest of a local input file."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def build_readme_notes(
    input_files: Mapping[str, Path] | None = None,
    *,
    run_date: str | None = None,
) -> pd.DataFrame:
    """Build the Read me tab dynamically with UTC run date and input SHA-256 digests."""
    effective_date = run_date or datetime.now(UTC).date().isoformat()
    rows = list(BASE_NOTES)
    rows.append(("Run date (UTC)", effective_date))
    if input_files:
        for label in sorted(input_files):
            path = Path(input_files[label])
            rows.append((f"Input SHA-256 ({label})", f"{file_sha256(path)}  ({path.name})"))
    return pd.DataFrame(rows, columns=["Item", "Note"])


def find_eavs_dta(year_dir: Path) -> Path:
    """Return the deterministically sorted first *EAVS*.dta file in a year directory."""
    matches = sorted(Path(year_dir).glob("*EAVS*.dta"))
    if not matches:
        raise FileNotFoundError(f"No *EAVS*.dta file found in {year_dir}")
    return matches[0]


def number(column):
    return pd.to_numeric(column, errors="coerce").astype(float)


def filed(column):
    """The numbers of a column. Negative codes stand for a missing answer."""
    return number(column).where(lambda value: value >= 0)


def read_excel(path, **options):
    """Reads a workbook. The 2016 one holds stray files that readers refuse, so they are dropped."""
    with zipfile.ZipFile(path) if zipfile.is_zipfile(path) else io.BytesIO() as book:
        if isinstance(book, zipfile.ZipFile) and any("[trash]" in n for n in book.namelist()):
            clean = io.BytesIO()
            with zipfile.ZipFile(clean, "w") as copy:
                for name in book.namelist():
                    if "[trash]" not in name:
                        copy.writestr(name, book.read(name))
            path = clean
    return pd.read_excel(path, engine="calamine", dtype=object, **options)


def by_code(table, codes=None):
    """One row per FIPS code. Codes that lost their leading zeros get them back.

    Fails closed on duplicate FIPSCode rows instead of silently dropping records.
    """
    code = table["FIPSCode"].astype(str).str.strip().str.replace(r"\.0$", "", regex=True)
    normalized = code.str.zfill(10)
    dups = normalized[normalized.duplicated()].unique().tolist()
    if dups:
        sample = ", ".join(dups[:5])
        raise ValueError(f"Duplicate FIPSCode row(s) detected ({len(dups)} unique): {sample}")
    return table.set_axis(normalized, axis=0)


def normalize_2006_id(series: pd.Series) -> pd.Series:
    """Normalize 2006 EAVS IDs into 10-digit EAVS FIPS codes.

    - 1..5 digit county FIPS codes (with or without leading zero) are left-padded to 5 digits
      and suffixed with '00000'.
    - 6..10 digit MCD/sub-county codes are left-padded to 10 digits without adding extra zeros.
    - Non-digit or >10 digit IDs fail closed with ValueError.
    """
    cleaned = series.astype(str).str.strip().str.replace(r"\.0$", "", regex=True)
    out: list[str] = []
    for raw in cleaned:
        if not raw or not raw.isdigit() or len(raw) > 10:
            raise ValueError(f"Invalid 2006 EAVS ID {raw!r}; expected 1 to 10 digits.")
        if len(raw) <= 5:
            out.append(raw.zfill(5) + "00000")
        else:
            out.append(raw.zfill(10))
    return pd.Series(out, index=series.index, dtype="object")


def is_off(value, usual):
    return np.log(value.where(value > 0) / usual).abs() > np.log(FACTOR)


def zeros_2006(joined, book, *, min_offices=20):
    """Where the 2006 file says None and the joined file 0, or the other way around."""
    sheets = []
    for name in ("juri_02_34", "juri_set3a", "juri_set3c"):
        sheet = book[name]
        codes = normalize_2006_id(sheet["id"])
        sheet = sheet.assign(code=codes).drop_duplicates("code").set_index("code")
        drop_cols = [c for c in ("id", "state", "county", "place") if c in sheet.columns]
        sheets.append(sheet.drop(columns=drop_cols))
    raw = pd.concat(sheets, axis=1)
    raw = raw.loc[:, ~raw.columns.duplicated()]
    offices = joined.index.intersection(raw.index)
    joined, raw = joined.loc[offices], raw.loc[offices]
    answers = [c for c in raw if not c.endswith(("nnn", "comment", "other"))]
    source = match_columns(joined, raw[answers], least=0.8, offices=min_offices)
    rows = []
    for column, item in source.items():
        text, value = raw[item].astype(str), filed(joined[column])
        none = int(((text == "None") & (value == 0)).sum())
        zero = int(((text == "0") & value.isna()).sum())
        if none + zero:
            rows.append((column, item, none, zero))
    names = ["Joined file column", "2006 file column"]
    names += ['"None" in 2006, 0 in joined file', "0 in 2006, blank in joined file"]
    questions = pd.DataFrame(rows, columns=names).sort_values(names[2], ascending=False)
    print("2006:", len(offices), "offices,", questions[names[2:]].sum().to_dict())

    examples = []
    for code in ("4820100000", "4811300000", "0603700000", "1322300000", "3915100000"):
        if code not in joined.index:
            continue
        office = joined.loc[code]
        for q in ("pollplace_tot", "pworker_tot", "remov_death", "turnout_ev", "precinct_tot"):
            if q not in source:
                continue
            shown = office[q] if pd.notna(office[q]) else "(blank)"
            place = (office["State_Abbr"], office["Jurisdiction_Name"], code, office["turnout_tot"])
            examples.append((*place, q, source[q], str(raw.at[code, source[q]]), shown))
    names = ["State", "Office", "FIPS", "Ballots cast (joined)", *names[:2]]
    names += ["2006 file says", "Joined file says"]
    return questions, pd.DataFrame(examples, columns=names)


def match_columns(joined, raw, least, offices):
    """Names, for each joined column, the filed column that holds the same positive numbers."""
    filed_numbers = np.stack([number(raw[c]).to_numpy() for c in raw], axis=1)
    source = {}
    for column in joined.columns[5:]:
        if column.endswith(("_com", "_str")):
            continue
        value = number(joined[column]).to_numpy()
        positive = value > 0
        if positive.sum() < offices:
            continue
        same = ((filed_numbers == value[:, None]) & positive[:, None]).sum(axis=0)
        if same.max() / positive.sum() >= least:
            source[column] = raw.columns[same.argmax()]
    return source


def maine_new_hampshire_2012(years, section_a):
    """Registered voters in the joined file against the 2012 file, by FIPS code."""
    states = ["ME", "NH"]
    own = by_code(section_a)
    joined = years[2012]
    others = joined[~joined["State_Abbr"].isin(states)]
    others = others.loc[others.index.intersection(own.index)]
    answers = own.loc[others.index, [c for c in own if c.startswith("QA")]]
    source = match_columns(others, answers, least=0.8, offices=3)
    joined = joined[joined["State_Abbr"].isin(states)]
    same_offices = joined.loc[joined.index.intersection(own.index)]
    moved = pd.DataFrame(
        {
            c: filed(same_offices[c]).fillna(-1) != filed(own.loc[same_offices.index, i]).fillna(-1)
            for c, i in source.items()
        }
    )
    print("ME, NH 2012: numbers that differ", int(moved.sum().sum()), "in", len(source), "columns")

    table = pd.DataFrame(
        {
            "State": joined["State_Abbr"],
            "Office": joined["Jurisdiction_Name"],
            "2010 joined": filed(years[2010]["regist_tot"]).reindex(joined.index),
            "2012 joined": filed(joined["regist_tot"]),
            "2012 own file, by FIPS code": filed(own["QA1a"]).reindex(joined.index),
            "2014 joined": filed(years[2014]["regist_tot"]).reindex(joined.index),
            "2012 ballots cast (joined)": filed(joined["turnout_tot"]),
        }
    )
    before, after = (table[c].where(table[c] > 0) for c in ("2010 joined", "2014 joined"))
    usual = np.sqrt(before * after)
    for name, column in (
        ("Joined is 1.5x off 2010 and 2014", "2012 joined"),
        ("Own file is 1.5x off", "2012 own file, by FIPS code"),
    ):
        verdict = np.where(is_off(table[column], usual), "yes", "no")
        table[name] = np.where(usual.isna(), "", verdict)
    return table.reset_index(names="FIPS")


BOOTHS_FILES = {
    2010: "2010/EAVS Section F.xlsx",
    2012: "2012/Section F.xls",
    2014: "2014/EAVS_Section_F_GAupdated.xlsx",
    2016: "2016/EAVS_2016_WithFVAPitems.xlsx",
}


def booths(years, inputs):
    """Offices whose scanners in the joined file are scanners plus voting booths."""
    tables = []
    for year, file in BOOTHS_FILES.items():
        names = ("QF7d_Num_Counters", "QF7d_Num_Booths")
        if year == 2016:
            names = ("F7d_NumCounters", "F7d_NumBooths")
        own = by_code(read_excel(inputs / file))
        joined = years[year]
        offices = joined.index.intersection(own.index)
        joined, own = joined.loc[offices], own.loc[offices]
        scanners, booth = filed(own[names[0]]), filed(own[names[1]])
        total = filed(joined["scanner_count1"])
        table = pd.DataFrame(
            {
                "Year": year,
                "State": joined["State_Abbr"],
                "Office": joined["Jurisdiction_Name"],
                "FIPS": offices,
                "Scanners filed": scanners,
                "Voting booths filed": booth,
                "Joined scanner_count1": total,
            }
        )
        tables.append(table[(booth > 0) & ((total == booth) | (total == scanners + booth))])
    table = pd.concat(tables, ignore_index=True)
    print("booths:", len(table), table["Year"].value_counts(sort=False).to_dict())
    return table.sort_values(["Year", "Voting booths filed"], ascending=[True, False])


def undeliverable_2006(book):
    sheet = next(s for s in book.values() if "q41brn" in s)
    total = {c: filed(sheet[c]).sum() for c in ("q41brn", "q41bre")}
    names = ["2006 file column", "Name in the 2006 codebook", "Sum in the 2006 file"]
    names += ["Nearest figure in the 2006 report, Table B", "Name in the 2006 report"]
    rows = [
        (
            "q41brn",
            "In Unofficial Envelope",
            total["q41brn"],
            REPORT_2006_TABLE_B["undeliverable"],
            "Undeliverable",
        ),
        (
            "q41bre",
            "Returned Undeliverable",
            total["q41bre"],
            REPORT_2006_TABLE_B["unofficial_envelope"],
            "Returned in unofficial envelope",
        ),
    ]
    return pd.DataFrame(rows, columns=names)


def machines_2012(years, section_f):
    """Machine counts as published, and in the order of PK_ID, which follows names, not codes."""
    own = by_code(section_f)
    rows = []
    for state, offices in own.groupby("State", sort=True):
        pk_id = number(offices["PK_ID"])
        valid = pk_id.notna()
        if not valid.any():
            continue
        offices = offices.loc[valid]
        order = pk_id.loc[valid].rank(method="first").astype(int).to_numpy() - 1
        for column, item in MACHINES.items():
            published = filed(offices[item])
            table = pd.DataFrame(
                {
                    "State": state,
                    "FIPS": offices.index,
                    "Office": offices["Jurisdiction"].to_numpy(),
                    "Question": item,
                    "published": published.to_numpy(),
                    "matched": published.to_numpy()[order],
                    "row": offices["Jurisdiction"].to_numpy()[order],
                    "before": filed(years[2010][column]).reindex(offices.index).to_numpy(),
                    "after": filed(years[2014][column]).reindex(offices.index).to_numpy(),
                }
            )
            rows.append(table[order != np.arange(len(offices))])

    state_columns = [
        "State",
        "Counts that can be tested",
        "1.5x off 2010 and 2014, as published",
        "Missing in 2012, as published",
        "1.5x off after matching by PK_ID order",
        "Missing after matching by PK_ID order",
        "Better after",
    ]
    office_rename = {
        "published": "2012 as published",
        "matched": "2012 after matching by PK_ID order",
        "row": "Office whose row holds that number",
        "before": "2010 joined",
        "after": "2014 joined",
    }
    office_columns = [
        "State",
        "FIPS",
        "Office",
        "Question",
        office_rename["published"],
        office_rename["matched"],
        office_rename["row"],
        office_rename["before"],
        office_rename["after"],
    ]
    if not rows:
        return pd.DataFrame(columns=state_columns), pd.DataFrame(columns=office_columns)

    table = pd.concat(rows, ignore_index=True)
    table = table[(table["published"] > 0) | (table["matched"] > 0)]
    table = table[table["published"].fillna(-1) != table["matched"].fillna(-1)]
    near = table[["before", "after"]].where(lambda value: value > 0)
    usual = np.exp(np.log(near).mean(axis=1))
    tested = table[usual > 0].assign(usual=usual[usual > 0])

    if tested.empty:
        return pd.DataFrame(columns=state_columns), pd.DataFrame(columns=office_columns)

    def off(column):
        value = tested[column]
        # Keep missing/masked EAC sentinels as NaN (excluded from 1.5x error counts).
        ratio_off = np.log((value + 1) / (tested["usual"] + 1)).abs() > np.log(FACTOR)
        return ratio_off.where(value.notna(), False)

    tested = tested.assign(
        published_off=off("published"),
        published_missing=tested["published"].isna(),
        matched_off=off("matched"),
        matched_missing=tested["matched"].isna(),
    )
    states = tested.groupby("State").agg(
        tested=("usual", "size"),
        published=("published_off", "sum"),
        published_missing=("published_missing", "sum"),
        matched=("matched_off", "sum"),
        matched_missing=("matched_missing", "sum"),
    )
    better = pd.Series(np.where(states["matched"] < states["published"], "yes", "no"), states.index)
    states["Better after"] = better.where(~better.index.isin(NOT_BY_ORDER), pd.Series(NOT_BY_ORDER))
    good = states[states["Better after"] == "yes"]
    print("machines:", len(good), "states,", good.iloc[:, :5].sum().to_dict())
    states = states.reset_index().rename(
        columns={
            "tested": "Counts that can be tested",
            "published": "1.5x off 2010 and 2014, as published",
            "published_missing": "Missing in 2012, as published",
            "matched": "1.5x off after matching by PK_ID order",
            "matched_missing": "Missing after matching by PK_ID order",
        }
    )
    numbers = ["published", "matched", "before", "after"]
    table[numbers] = table[numbers].where(table[numbers] >= 0)
    table = table.dropna(subset=["published", "matched"], how="all")
    table = table[table["State"].isin(good.index) & (table["FIPS"] != ST_MARYS)]
    return states, table.rename(columns=office_rename)


def _validate_moved_row_key(value: str, column: str, line_num: int) -> None:
    """Validate a non-empty moved_rows key (4- or 5-part Year|State|FIPS|Jurisdiction[|seq])."""
    parts = value.split("|")
    if (
        "\n" in value
        or "\r" in value
        or len(parts) not in (4, 5)
        or not _MOVED_ROW_YEAR_RE.fullmatch(parts[0])
        or not _MOVED_ROW_STATE_RE.fullmatch(parts[1])
        or any(not part.strip() for part in parts[2:])
    ):
        raise ValueError(
            f"moved_rows CSV line {line_num}: malformed {column!r} key {value!r}; "
            "expected Year|State|FIPS|Jurisdiction[|seq]"
        )


def validate_moved_rows_csv(path: Path = DEFAULT_MOVED_ROWS) -> pd.DataFrame:
    """Read and fail-closed validate a moved_rows CSV file."""
    expected_cols = list(MOVED_ROWS_COLUMNS)
    rows: list[list[str]] = []
    with Path(path).open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header is None:
            raise ValueError(f"moved_rows CSV {path}: file is empty (missing header)")
        if header != expected_cols:
            raise ValueError(
                f"moved_rows CSV {path}: expected columns {expected_cols}, got {header}"
            )
        for line_num, raw_row in enumerate(reader, start=2):
            if len(raw_row) != len(expected_cols):
                raise ValueError(
                    f"moved_rows CSV line {line_num}: expected {len(expected_cols)} columns, "
                    f"got {len(raw_row)}"
                )
            row_id, source_id, columns = raw_row
            if not columns.strip():
                raise ValueError(f"moved_rows CSV line {line_num}: blank 'columns' value")
            has_row_id = row_id != ""
            has_source_id = source_id != ""
            if not has_row_id and not has_source_id:
                raise ValueError(
                    f"moved_rows CSV line {line_num}: both 'eavs_row_id' and 'numbers_are_on' are blank"
                )
            if has_row_id:
                _validate_moved_row_key(row_id, "eavs_row_id", line_num)
            if has_source_id:
                _validate_moved_row_key(source_id, "numbers_are_on", line_num)
            rows.append(raw_row)
    if not rows:
        raise ValueError(f"moved_rows CSV {path}: file has no data rows")
    return pd.DataFrame(rows, columns=expected_cols)


def _split_moved_row_keys(series: pd.Series) -> pd.DataFrame:
    """Split pipe-delimited moved_rows keys safely even when all entries are blank."""
    parts = series.str.split("|", expand=True)
    return parts.reindex(columns=[0, 1, 2, 3], fill_value="").fillna("")


def moved_rows(
    path: Path = DEFAULT_MOVED_ROWS,
    year: str | None = None,
    state: str | None = None,
) -> pd.DataFrame:
    """Load offices with numbers on another row from sources/survey_moved_rows.csv (or another path)."""
    moved = validate_moved_rows_csv(path)
    place = _split_moved_row_keys(moved["eavs_row_id"])
    source = _split_moved_row_keys(moved["numbers_are_on"])
    table = pd.DataFrame(
        {"FIPS": place[2], "Office": place[3], "source": source[2], "row": source[3]}
    ).assign(columns=moved["columns"])
    mask = pd.Series(True, index=moved.index)
    if year is not None:
        mask &= place[0] == year
    if state is not None:
        mask &= place[1] == state
    return table[mask]


def vermont(years, path: Path = DEFAULT_MOVED_ROWS):
    towns = moved_rows(path, "2024", "VT").drop_duplicates("FIPS")
    # The joined file cuts this name off after 15 letters in some years.
    row = towns["row"].replace("SOUTH BURLINGTO", "SOUTH BURLINGTON")
    table = {"FIPS": towns["FIPS"], "Town": towns["Office"]}
    for year, survey in years.items():
        if year != 2006:  # Vermont has no numbers by town in 2006.
            table[str(year)] = filed(survey["regist_tot"]).reindex(towns["FIPS"]).to_numpy()
    return pd.DataFrame(table).assign(**{"Row that holds its 2024 numbers": row})


def kansas_2020(own, path: Path = DEFAULT_MOVED_ROWS):
    moved = moved_rows(path, "2020", "KS")
    moved = moved[moved["columns"].str.contains(r"trans_|count_|fpca|\*")].drop_duplicates("FIPS")
    counted = filed(own["B14a"])
    return pd.DataFrame(
        {
            "FIPS": moved["FIPS"],
            "County": moved["Office"],
            "Overseas voters who voted (F1c)": filed(own["F1c"]).reindex(moved["FIPS"]).to_numpy(),
            "Overseas ballots counted (B14a), as published": counted.reindex(
                moved["FIPS"]
            ).to_numpy(),
            "B14a after the move": counted.reindex(moved["source"]).to_numpy(),
            "County row that holds it": moved["row"],
        }
    )


def south_carolina_2018(own):
    own = own[own["State_Abbr"] == "SC"]
    same = filed(own["B1a"]) == filed(own["F1c"])
    more = same & (filed(own["F1c"]) > filed(own["B9a"]))
    print("SC 2018: same number", int(same.sum()), "more voters than ballots", int(more.sum()))
    return pd.DataFrame(
        {
            "FIPS": own.index,
            "County": own["Jurisdiction_Name"],
            "Registered overseas voters (B1a)": filed(own["B1a"]),
            "Overseas ballots returned (B9a)": filed(own["B9a"]),
            "Overseas voters who voted (F1c)": filed(own["F1c"]),
            "Voters equal registered": np.where(same, "yes", "no"),
        }
    )


def arkansas_2024(own):
    names = {
        "F4c_1": "DRE with paper trail (F4c_1)",
        "F5c_1": "Marking devices (F5c_1)",
        "F8c_1": "Scanners (F8c_1)",
        "F11a": "Registration systems (F11a)",
    }
    own = own[own["State_Abbr"] == "AR"]
    answers = own[list(names)].apply(filed)
    codes = answers.isin([77, 88])
    print("AR 2024: 77 or 88", codes.sum().to_dict(), "of", len(own))
    table = answers.rename(columns=names)
    table.insert(0, "FIPS", own.index)
    table.insert(1, "County", own["Jurisdiction_Name"])
    return table[codes.any(axis=1)]


def write(path, tabs):
    top = Alignment(wrap_text=True, vertical="top")
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for name, table in tabs.items():
            table.to_excel(writer, sheet_name=name, index=False)
        for sheet in writer.book:
            notes = sheet.title == "Read me"
            sheet.freeze_panes = "A2"
            if not notes:
                sheet.auto_filter.ref = sheet.dimensions
            for i in range(1, sheet.max_column + 1):
                width = (26 if i == 1 else 120) if notes else 20
                sheet.column_dimensions[get_column_letter(i)].width = width
            for cell in sheet[1]:
                cell.font = Font(bold=True)
                cell.fill = PatternFill("solid", fgColor="DDE6F0")
                cell.alignment = top
            for row in sheet.iter_rows(min_row=2):
                for cell in row:
                    if isinstance(cell.value, float):
                        cell.number_format = "#,##0"
                    if notes:
                        cell.alignment = top


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("timeseries", type=Path, help="EAVS_Time_Series_2004_2024.xlsx")
    parser.add_argument("inputs", type=Path, help="the folder Input Data of the replication files")
    parser.add_argument("out", type=Path, help="the spreadsheet to write")
    parser.add_argument(
        "--moved-rows",
        type=Path,
        default=DEFAULT_MOVED_ROWS,
        help="path to the list of moved rows (defaults to sources/survey_moved_rows.csv)",
    )
    return parser


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    return build_parser().parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    validate_moved_rows_csv(args.moved_rows)

    sheets = read_excel(args.timeseries, sheet_name=None)
    survey = max(sheets.values(), key=len).astype("string")
    years = {int(year): by_code(table) for year, table in survey.groupby("Year")}
    own = {}
    input_files: dict[str, Path] = {
        "timeseries": args.timeseries,
        "moved_rows": args.moved_rows,
        "2006_eavs": args.inputs / "2006/EAVS 2006.xls",
        "2012_section_a": args.inputs / "2012/Section A.xlsx",
        "2012_section_f": args.inputs / "2012/Section F.xls",
    }
    for year, rel_file in BOOTHS_FILES.items():
        input_files[f"booths_{year}"] = args.inputs / rel_file
    for year in (2018, 2020, 2024):
        file = find_eavs_dta(args.inputs / str(year))
        input_files[f"eavs_{year}_dta"] = file
        own[year] = by_code(pd.read_stata(file, convert_categoricals=False))
    book_2006 = read_excel(
        args.inputs / "2006/EAVS 2006.xls", sheet_name=None, keep_default_na=False
    )
    questions, examples = zeros_2006(years[2006], book_2006)
    states, offices = machines_2012(years, read_excel(args.inputs / "2012/Section F.xls"))
    section_a = read_excel(args.inputs / "2012/Section A.xlsx")
    tabs = {
        "Read me": build_readme_notes(input_files),
        "1 2006 by question": questions,
        "1 2006 examples": examples,
        "2 Maine, New Hampshire 2012": maine_new_hampshire_2012(years, section_a),
        "3 Booths in scanner counts": booths(years, args.inputs),
        "4 2006 undeliverable": undeliverable_2006(book_2006),
        "5 Machines 2012 by state": states,
        "5 Machines 2012 by office": offices,
        "6 Vermont registered voters": vermont(years, args.moved_rows),
        "7 Kansas 2020 overseas": kansas_2020(own[2020], args.moved_rows),
        "8 South Carolina 2018": south_carolina_2018(own[2018]),
        "9 Arkansas 2024": arkansas_2024(own[2024]),
    }
    write(args.out, tabs)


if __name__ == "__main__":
    main()
