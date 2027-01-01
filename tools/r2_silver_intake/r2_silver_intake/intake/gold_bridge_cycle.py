"""Election-cycle parsing, multi-year bundle detection, and contest classifiers for Silver R2 keys.

Carved from ``gold_bridge_geo.py`` to keep both modules concise and independently testable.
"""

from __future__ import annotations

from datetime import date
import re

from r2_silver_intake.intake.oracle import extract_election_years

MIN_ELECTION_YEAR = 2000

_PRE_ARCHIVE_BUCKET_RE = re.compile(r"pre20\d{2}__|\bpre20\d{2}\b", re.IGNORECASE)
_COMPACT_YYYYMMDD_RE = re.compile(
    r"(?<!\d)(20[0-3]\d)(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?:\d{6})?(?!\d)"
)
_UPLOAD_STAMP_RE = re.compile(
    r"(?:\.(?:csv|xlsx|xls|zip))?-20\d{2}-\d{1,2}-\d{1,2}_[0-9._-]+"
    r"|[-_]20\d{2}-?(?:0[1-9]|1[0-2])-?(?:0[1-9]|[12]\d|3[01])T\d{6}Z?(?:-\d{3})?"
    r"|cvr[_ ]?export[-_](?:\d{14}|\d{1,2}[-_]\d{1,2}[-_]20\d{2}"
    r"(?:[_-]\d{1,2}[-_]\d{2}[-_]\d{2}(?:[_-](?:am|pm))?)?)"
    r"|-(?:0?[1-9]|1[0-2])-(?:0?[1-9]|[12]\d|3[01])-20\d{2}(?=[._]|$)",
    re.IGNORECASE,
)
_REDACT_REQUEST_DATE_RE = re.compile(
    r"(?:cora|foia|redacted)[_ -]*(?:\d{1,2}[./-]\d{1,2}[./-])?20\d{2}",
    re.IGNORECASE,
)
_AK_EXPORT_YEAR_RE = re.compile(
    r"ak/ak_cvr_rcv_summary/cvr_export_(20\d{2})11(?:0[1-9]|[12]\d|3[01])\d{6}\.zip$",
    re.IGNORECASE,
)
_MM_YY_GENERAL_RE = re.compile(r"(?:^|[_-])11[-_](2\d)(?:[_.-]|$)")
_BALLOT_IMAGE_FILE_RE = re.compile(r"^\d{1,5}[ci]\.(?:pdf|tif|tiff|jpg|jpeg|png)$", re.IGNORECASE)
_US_PRESIDENTIAL_CONTEST_RE = re.compile(
    r"\b(?:"
    r"(?:u\.?\s*s\.?|united\s+states)\s+president\b"
    r"|(?:u\.?\s*s\.?\s+|united\s+states\s+)?president(?:"
    r"ial\s+electors"
    r"|\s*(?:(?:and|/|&|-|,)\s*)?vice[- ]?president"
    r"|\s+of\s+the\s+united\s+states"
    r")\b"
    r")",
    re.IGNORECASE,
)
_NON_US_PRESIDENT_RE = re.compile(
    r"\b(?:council|village|forest|school|board|borough|town|commission|police\s+jury)\b",
    re.IGNORECASE,
)


def default_max_election_year(today: date | None = None) -> int:
    """Return the clock-derived upper bound for valid election years (injected for tests)."""
    return (today or date.today()).year


def is_us_presidential_contest(contest_name: str) -> bool:
    """Return True when ``contest_name`` names a U.S. Presidential general-ballot contest."""
    text = (contest_name or "").strip()
    if not text or _NON_US_PRESIDENT_RE.search(text):
        return False
    return bool(_US_PRESIDENTIAL_CONTEST_RE.search(text))


def _strip_archive_member(key: str) -> tuple[str, str]:
    """Split ``archive.zip::inner/member`` into ``(outer, inner)``."""
    outer, sep, inner = key.partition("::")
    return (outer, inner) if sep else (key, "")


def _extract_valid_years(text: str, *, max_year: int | None = None) -> list[int]:
    if not text:
        return []
    eff_max = default_max_election_year() if max_year is None else max_year
    out: list[int] = []
    for raw in extract_election_years(text):
        yr = int(raw)
        if MIN_ELECTION_YEAR <= yr <= eff_max and yr not in out:
            out.append(yr)
    return out


def is_multi_year_cvr_bundle(
    source_r2_key: str,
    *,
    max_election_year: int | None = None,
) -> bool:
    """Return True when a CVR archive/file pools multiple election years in one unsplit leaf."""
    eff_max = default_max_election_year() if max_election_year is None else max_election_year
    cleaned_key = _PRE_ARCHIVE_BUCKET_RE.sub("", source_r2_key or "")
    outer_key, _ = _strip_archive_member(cleaned_key)
    low = outer_key.lower()
    if not low.endswith((".zip", ".zip.gz", ".tar.gz", ".tar.xz", ".xlsx", ".csv.gz")):
        return False
    raw_leaf = outer_key.rsplit("/", 1)[-1]
    leaf = _REDACT_REQUEST_DATE_RE.sub(" ", _UPLOAD_STAMP_RE.sub(" ", raw_leaf))
    return len(set(_extract_valid_years(leaf, max_year=eff_max))) >= 2


def _parse_election_year_and_type(
    source_r2_key: str,
    election_label: str = "",
    remap_cycle: str | None = None,
    *,
    max_election_year: int | None = None,
) -> tuple[int | None, str]:
    """Parse 4-digit election year and canonical ``election_type`` deterministically."""
    eff_max = default_max_election_year() if max_election_year is None else max_election_year
    year: int | None = None
    cleaned_key = _PRE_ARCHIVE_BUCKET_RE.sub("", source_r2_key)
    outer_key, member_path = _strip_archive_member(cleaned_key)
    m_ak = _AK_EXPORT_YEAR_RE.search(outer_key)
    if m_ak:
        ak_yr = int(m_ak.group(1))
        if MIN_ELECTION_YEAR <= ak_yr <= eff_max:
            return ak_yr, "general"

    outer_dir, _, raw_leaf = outer_key.rpartition("/")
    leaf = _UPLOAD_STAMP_RE.sub(" ", raw_leaf)
    stripped_key = f"{outer_dir}/{leaf}" if outer_dir else leaf
    member_leaf = member_path.rsplit("/", 1)[-1] if member_path else ""
    safe_member_leaf = "" if _BALLOT_IMAGE_FILE_RE.match(member_leaf) else member_leaf

    search_texts = [remap_cycle or "", election_label or "", leaf]
    if safe_member_leaf:
        search_texts.append(safe_member_leaf)
    for text in search_texts:
        yrs = _extract_valid_years(text, max_year=eff_max)
        if yrs:
            year = yrs[0]
            break
        m_dt = _COMPACT_YYYYMMDD_RE.search(text)
        if m_dt:
            cand_yr = int(m_dt.group(1))
            if MIN_ELECTION_YEAR <= cand_yr <= eff_max:
                year = cand_yr
                break
        m_my = _MM_YY_GENERAL_RE.search(text)
        if m_my:
            cand_yr = 2000 + int(m_my.group(1))
            if MIN_ELECTION_YEAR <= cand_yr <= eff_max:
                year = cand_yr
                break
    if year is None and outer_dir:
        yrs_path = _extract_valid_years(outer_dir, max_year=eff_max)
        if yrs_path:
            year = yrs_path[0]

    candidates = [t for t in (remap_cycle or "", election_label or "") if t.strip()]
    candidates.append(leaf)
    if safe_member_leaf:
        candidates.append(safe_member_leaf)
    if outer_dir:
        kept_dirs = [
            seg
            for seg in outer_dir.split("/")
            if seg
            and (
                year is None
                or not (seg_years := _extract_valid_years(seg, max_year=eff_max))
                or year in seg_years
            )
        ]
        if kept_dirs:
            candidates.append("/".join(kept_dirs))

    state_ctx = f"{outer_dir} {leaf} {election_label}".lower().replace("_", " ").replace("-", " ")
    is_mi_even_year = (
        year is not None
        and year % 2 == 0
        and bool(re.search(r"(?:^|/|\s)(?:mi|michigan)(?:/|\s|$)", state_ctx))
    )

    def _classify_type(txt: str) -> str:
        low = txt.lower().replace("_", " ").replace("-", " ")
        if re.search(
            r"\b(?:primary\s+runoff|prim\s+runoff|pri\s+runoff|gen\s+prim\s+runoff|20\d{2}pr)\b",
            low,
        ):
            return "primary_runoff"
        if re.search(
            r"\b(?:gen\s+prim|general\s+primary|preferential\s+primary|"
            r"presidential\s+primary|primary|prim)\b",
            low,
        ) or re.search(
            r"(?<!\d)20\d{2}(?:ppp|pp|p|prim|primary)(?![a-z0-9])|\bp\d{2}\b|\bprimaries\b",
            low,
        ):
            return "primary"
        if re.search(r"\b(?:special\s+runoff|recall|sp\s+gen)\b", low) or re.search(
            r"\b20\d{2}\s+07\s+28\b|\b20\d{2}\s+08\s+25\b", low
        ):
            return "special"
        # Explicit general-election tokens win over secondary "& Special" / "and Municipal" labels.
        if re.search(
            r"\b(?:general|gen|20\d{2}g|20\d{2}ge|2\dge|20falrec|20novgen)\b",
            low,
        ) or re.search(
            r"(?<![a-z])ge20\d{2}(?!\d)|(?<!\d)20\d{2}(?:general|gen|novgen)(?![a-z0-9])",
            low,
        ):
            return "general"
        if re.search(r"\bspecial\b", low):
            return "special"
        if re.search(r"\bse\b", low) and "county" not in low:
            return "special"
        if re.search(r"\b(?:coordinated|coord)\b", low) or re.search(
            r"(?<!\d)20[0-2]\dc(?![a-z0-9]|\.(?:pdf|tif|tiff|jpg|png)\b)", low
        ):
            return "coordinated"
        if re.search(
            r"\b(?:municipal|maymuni|muni|mayoral|city\s+election|spring\s+election"
            r"|regular\s+local(?:\s+election)?)\b",
            low,
        ):
            return "municipal"
        if is_mi_even_year and (
            re.search(r"\b(?:august|aug(?:20\d{2}|\d{2})?)\b", low)
            or re.search(r"(?<!\d)20\d{2}\s+08\s+0[1-9](?!\d)", low)
            or re.search(r"(?<!\d)20\d{2}080[1-9](?!\d)", low)
            or re.search(r"(?<!\d)08\s+0[1-9]\s+20\d{2}(?!\d)", low)
        ):
            return "primary"
        # November date heuristics apply only when no explicit election type was stated.
        if (
            re.search(r"\b(?:november|nov(?:20\d{2}|\d{2})?)\b", low)
            or re.search(r"20\d{2}\s+11\s+0[2-8]", low)
            or re.search(r"(?<!\d)20\d{2}11(?:0[1-9]|[12]\d|3[01])(?!\d)", low)
            or _MM_YY_GENERAL_RE.search(txt) is not None
        ):
            return "general"
        return "unknown"

    for txt in candidates:
        etype = _classify_type(txt)
        if etype != "unknown":
            return year, etype
    if re.search(
        r"votedatabase_cvr_mirror/[a-z]{2}/20\d{2}__",
        stripped_key,
        re.IGNORECASE,
    ) and not re.search(r"primar", stripped_key, re.IGNORECASE):
        return year, "general"
    return year, "unknown"
