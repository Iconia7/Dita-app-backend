import re
from datetime import datetime
from decimal import Decimal

import docx
import openpyxl
from docx.table import Table
from django.utils import timezone


def parse_date_string(date_str):
    if not date_str:
        return None
    match = re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})", str(date_str))
    if match:
        day, month, year = match.groups()
        if len(year) == 2:
            year = "20" + year
        try:
            return datetime(int(year), int(month), int(day)).date()
        except ValueError:
            return None
    return None


def parse_time_range(time_str):
    """Returns (start_time_obj, end_time_obj, duration_decimal)"""
    if not time_str:
        return None, None, 0
    s = (
        str(time_str)
        .upper()
        .replace(".", ":")
        .replace("–", "-")
        .replace("—", "-")
    )
    s = re.sub(r"\s+", "", s)
    try:
        parts = s.split("-")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            return None, None, 0

        def parse_t(t):
            for fmt in ("%I:%M%p", "%I%p", "%H:%M"):
                try:
                    return datetime.strptime(t, fmt)
                except ValueError:
                    continue
            return None

        def has_meridiem(t):
            return t.endswith("AM") or t.endswith("PM")

        def pick_best_start(start_raw, end_dt):
            candidates = []
            for suffix in ("AM", "PM"):
                cand = parse_t(start_raw + suffix)
                if cand:
                    diff = (end_dt - cand).total_seconds() % 86400
                    if diff > 0:
                        candidates.append((diff, cand))
            if candidates:
                return min(candidates, key=lambda item: item[0])[1]
            return parse_t(start_raw)

        def pick_best_end(start_dt, end_raw):
            candidates = []
            for suffix in ("AM", "PM"):
                cand = parse_t(end_raw + suffix)
                if cand:
                    diff = (cand - start_dt).total_seconds() % 86400
                    if diff > 0:
                        candidates.append((diff, cand))
            if candidates:
                return min(candidates, key=lambda item: item[0])[1]
            return parse_t(end_raw)

        start_has_m = has_meridiem(parts[0])
        end_has_m = has_meridiem(parts[1])

        if not start_has_m and end_has_m:
            end_dt = parse_t(parts[1])
            start_dt = pick_best_start(parts[0], end_dt) if end_dt else None
        elif start_has_m and not end_has_m:
            start_dt = parse_t(parts[0])
            end_dt = pick_best_end(start_dt, parts[1]) if start_dt else None
        else:
            start_dt = parse_t(parts[0])
            end_dt = parse_t(parts[1])

        if not start_dt or not end_dt:
            return None, None, 0

        diff = (end_dt - start_dt).total_seconds()
        if diff < 0:
            diff += 86400
        duration = Decimal(diff) / Decimal(3600)

        return start_dt.time(), end_dt.time(), duration
    except Exception as e:
        print(f"Error parsing time range: {e}")
        return None, None, 0


def expand_course_codes(val):
    """
    Expands shorthand course codes like BIL112X/Y into ['BIL112X', 'BIL112Y']
    and LLD345/407 into ['LLD345', 'LLD407'].

    Handles patterns such as:
        ACS211A/SIT211A           -> ['ACS211A', 'SIT211A']
        ACS213A/MIS221A/SIT213A   -> ['ACS213A', 'MIS221A', 'SIT213A']
        LLB 111/204/203A/419A     -> ['LLB111', 'LLB204', 'LLB203A', 'LLB419A']
        ACT 200/LLB212/307/422    -> ['ACT200', 'LLB212', 'LLB307', 'LLB422']
        LLB 213/315/407/214       -> ['LLB213', 'LLB315', 'LLB407', 'LLB214']
        BIL112X/Y                 -> ['BIL112X', 'BIL112Y']
    """
    if not val:
        return []

    parts = re.split(r"[/&\n,;]", str(val))
    expanded = []
    last_prefix = ""      # letter-only prefix of the last full code, e.g. "LLB"
    last_full_code = ""   # last full normalised code, e.g. "LLB111"

    for p in parts:
        # Normalise: remove ALL whitespace and uppercase
        p = re.sub(r"\s+", "", p).upper()
        if not p or p in ["CHAPEL", "BREAK", "NONE"]:
            continue

        # ── Pattern A: full course code  e.g. "ACS211A", "LLB111", "SIT213A"
        #    2+ leading letters, 1+ digits, optional trailing letters
        if re.match(r"^[A-Z]{2,}\d+[A-Z]*$", p):
            expanded.append(p)
            last_full_code = p
            m = re.match(r"^([A-Z]+)", p)
            last_prefix = m.group(1) if m else last_prefix

        # ── Pattern B: digits + optional trailing letters  e.g. "204", "203A", "419A"
        #    No leading letters — inherit last_prefix
        elif re.match(r"^\d+[A-Z]*$", p) and last_prefix:
            expanded.append(last_prefix + p)
            # Keep last_prefix unchanged for subsequent shorthand codes

        # ── Pattern C: single/double letter suffix  e.g. "Y" in "BIL112X/Y"
        #    Replace the last N chars of the previous full code
        elif re.match(r"^[A-Z]{1,2}$", p) and last_full_code and len(last_full_code) > len(p):
            expanded.append(last_full_code[: -len(p)] + p)

        # ── Fallback: keep as-is (unexpected format)
        else:
            if len(p) >= 3:
                expanded.append(p)
            last_full_code = p
            m = re.match(r"^([A-Z]+)", p)
            last_prefix = m.group(1) if m else last_prefix

    return expanded


def process_exam_excel(file_path):
    workbook = openpyxl.load_workbook(file_path, data_only=True)
    all_exams = []
    DAYS_SET = {"MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY"}

    for sheet_name in workbook.sheetnames:
        sheet = workbook[sheet_name]
        # Normalize sheet name for venue prefix (clean up extra spaces)
        display_sheet_name = sheet_name.replace(" ", "").upper()

        rows = list(sheet.iter_rows(values_only=True))
        i = 0
        col_map = {}

        while i < len(rows):
            row = rows[i]
            if not row:
                i += 1
                continue

            row_text = " ".join([str(x).upper() for x in row if x])

            # 1. HEADER ROW DETECTION
            # Check if any cell in the row contains a day from our set
            is_header = any(day in row_text for day in DAYS_SET)

            if is_header:
                col_map = {}
                active_date = None
                for idx, cell in enumerate(row):
                    if not cell:
                        # Propagate active date across merged cells
                        if active_date:
                            col_map[idx] = {"date": active_date}
                        continue

                    new_date = parse_date_string(cell)
                    if new_date:
                        active_date = new_date
                        col_map[idx] = {"date": active_date}
                    elif active_date:
                        col_map[idx] = {"date": active_date}

                # 2. TIME ROW (Expected immediately below header)
                if i + 1 < len(rows):
                    i += 1  # Move to the time row
                    time_row = rows[i]
                    final_map = {}
                    for idx, meta in col_map.items():
                        if idx < len(time_row) and time_row[idx]:
                            s_time, e_time, dur = parse_time_range(time_row[idx])
                            if dur > 0:
                                meta["start"] = s_time
                                meta["end"] = e_time
                                meta["duration"] = dur
                                final_map[idx] = meta
                    col_map = final_map

            # 3. DATA ROW
            elif col_map and row[0]:
                venue_label = str(row[0]).strip()
                if venue_label.upper() not in ["ROOM", "NOTE:", "LUNCH", "BREAK", "CHAPEL"]:
                    # Prepend sheet name for unique campus venues
                    full_venue = f"{display_sheet_name} - {venue_label}"

                    for col_idx, meta in col_map.items():
                        if col_idx < len(row) and row[col_idx]:
                            val = str(row[col_idx]).strip()

                            # Use the new robust expansion logic
                            codes = expand_course_codes(val)

                            for code in codes:
                                if len(code) >= 3:
                                    naive_dt = datetime.combine(meta["date"], meta["start"])
                                    # Make the datetime aware of Africa/Nairobi offset
                                    full_datetime = timezone.make_aware(naive_dt)
                                    all_exams.append(
                                        {
                                            "course_code": code,
                                            "title": code,
                                            "date": full_datetime,
                                            "end_time": meta["end"],
                                            "venue": full_venue,
                                            "duration_hours": meta["duration"],
                                        }
                                    )
            i += 1
    return all_exams


_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_INLINE_CONTAINERS = {
    f"{_W_NS}hyperlink",
    f"{_W_NS}ins",
    f"{_W_NS}smartTag",
    f"{_W_NS}fldSimple",
}
_MONTH_TOKENS = {
    "JAN", "FEB", "MAR", "APR", "MAY", "JUN",
    "JUL", "AUG", "SEP", "SEPT", "OCT", "NOV", "DEC",
}
_DAY_PREFIX_RE = re.compile(
    r"\b(?:MON|MONDAY|TUE|TUES|TUESDAY|WED|WEDNESDAY|THU|THUR|THURS|THURSDAY|FRI|FRIDAY|SAT|SATURDAY|SUN|SUNDAY)\b",
    re.IGNORECASE,
)
_NURSING_COURSE_CODE_RE = re.compile(r"\b([A-Z]{2,4})[\s-]*(\d{3,4}[A-Z]{0,2})\b")
_SHORTHAND_SUFFIX_RE = re.compile(r"\s*/\s*(\d{3,4}[A-Z]{0,2})\b")
_TIME_HEADER_RE = re.compile(
    r"(\d{1,2}\s*[.:]\s*\d{2}\s*(?:AM|PM)?\s*[-–—]\s*\d{1,2}\s*[.:]\s*\d{2}(?:\s*(?:AM|PM))?)",
    re.IGNORECASE,
)
_CAMPUS_HEADER_RE = re.compile(r"\bCAMP\s*US\b", re.IGNORECASE)
_VENUE_HEADER_RE = re.compile(r"\bVEN\s*UE\b", re.IGNORECASE)
_HRS_HEADER_RE = re.compile(r"\bHR\s*S\b", re.IGNORECASE)
_DEFAULT_SLOT_TIMES = ("8.30AM-11.30AM", "1.30PM-4.30PM")
_NOISE_LINES = {"NONE", "NIL", "N/A", "-", "HR", "HRS", "S", "AM", "PM"}
_CAMPUS_Y_TOLERANCE = 0.08


def _collapse_ws(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _compact_upper(text):
    return re.sub(r"\s+", "", str(text or "")).upper()


def _parse_duration_token(text):
    """Extract a sensible exam duration in hours (0 < d <= 12) from a cell/tab token."""
    cleaned = _collapse_ws(text)
    if not cleaned:
        return None
    match = re.search(r"(\d+(?:\.\d+)?)", cleaned)
    if not match:
        return None
    try:
        val = Decimal(match.group(1))
    except Exception:
        return None
    if 0 < val <= 12:
        return val
    return None


def _iter_inline_runs(elem):
    """Yield direct inline w:r elements, skipping drawings, picts, deletions, and AlternateContent textboxes."""
    for child in elem:
        if child.tag == f"{_W_NS}r":
            yield child
        elif child.tag in _INLINE_CONTAINERS:
            yield from _iter_inline_runs(child)
        elif child.tag == f"{_W_NS}sdt":
            sdt_content = child.find(f"{_W_NS}sdtContent")
            if sdt_content is not None:
                yield from _iter_inline_runs(sdt_content)


def _split_paragraph_by_column_breaks(p_elem):
    """
    Extract plain text segments from a w:p element separated by w:br[type='column'].
    Skips embedded drawings/textboxes to avoid mc:AlternateContent duplicate text.
    Returns a list of strings (length 1 if no column break is present).
    """
    segments = []
    buf = []
    for run in _iter_inline_runs(p_elem):
        for el in run:
            tag = el.tag
            if tag == f"{_W_NS}t" and el.text:
                buf.append(el.text)
            elif tag == f"{_W_NS}tab":
                buf.append("\t")
            elif tag == f"{_W_NS}cr":
                buf.append("\n")
            elif tag == f"{_W_NS}br":
                br_type = el.attrib.get(f"{_W_NS}type", "textWrapping")
                if br_type == "column":
                    segments.append("".join(buf))
                    buf = []
                elif br_type in ("textWrapping", ""):
                    buf.append("\n")
    segments.append("".join(buf))
    return segments


def _paragraph_plain_text(p_elem):
    return "".join(_split_paragraph_by_column_breaks(p_elem))


def _cell_plain_text(tc_elem):
    lines = [_paragraph_plain_text(p).strip() for p in tc_elem.findall(f"{_W_NS}p")]
    return "\n".join(line for line in lines if line)


def _find_valid_course_matches(text_upper):
    """Return valid regex Match objects for Daystar-style course codes (e.g. NUR 422, NUP 225U, NUR 123R)."""
    matches = []
    for match in _NURSING_COURSE_CODE_RE.finditer(text_upper):
        prefix, num = match.group(1), match.group(2)
        digits_only = re.match(r"\d+", num).group(0)
        if len(digits_only) == 4 and prefix in _MONTH_TOKENS:
            continue
        matches.append(match)
    return matches


def _extract_nursing_course_codes(text):
    """
    Extract normalised course codes from a single nursing course entry.
    Requires 3-4 digits so trailing title numbers (CHN 3, SURG 1, MIDWIFERY 2) are ignored.
    Also expands immediate numeric shorthands like 'NUR 320/320R'.
    """
    upper = str(text or "").upper()
    codes = []
    seen = set()
    for match in _find_valid_course_matches(upper):
        prefix, num = match.group(1), match.group(2)
        code = f"{prefix}{num}"
        if code not in seen:
            seen.add(code)
            codes.append(code)
        pos = match.end()
        while True:
            sh = _SHORTHAND_SUFFIX_RE.match(upper, pos)
            if not sh:
                break
            alt_code = f"{prefix}{sh.group(1)}"
            if alt_code not in seen:
                seen.add(alt_code)
                codes.append(alt_code)
            pos = sh.end()
    return codes


def _group_course_lines(entries):
    """
    Group raw line entries into full course units, attaching wrapped title continuation lines
    to the preceding course code entry.

    Each item in `entries` is a tuple `(line_text, duration_or_None, y_or_None)`.
    Returns a list of dicts: `{"codes": [...], "title": str, "hrs": Decimal|None, "y": float|None}`.
    """
    units = []
    for raw_text, hrs_val, y_pos in entries:
        cleaned = _collapse_ws(raw_text)
        if not cleaned:
            continue
        upper = cleaned.upper()
        matches = _find_valid_course_matches(upper)
        if matches:
            # Slice from the first course code to drop orphan header fragments like 'S ' in 'S NUR 124 FUND'
            title_part = _collapse_ws(cleaned[matches[0].start():])
            codes = _extract_nursing_course_codes(title_part)
            units.append(
                {
                    "codes": codes,
                    "title": title_part,
                    "hrs": hrs_val,
                    "y": y_pos,
                }
            )
        elif units:
            if upper in _NOISE_LINES:
                continue
            units[-1]["title"] = _collapse_ws(f"{units[-1]['title']} {cleaned}")
            if units[-1]["hrs"] is None and hrs_val is not None:
                units[-1]["hrs"] = hrs_val
    return units


def _estimate_wrapped_lines(text, avail_twips, sz_half_pts, tab_stops=None):
    """Estimate how many visual lines a paragraph wraps across inside a narrow Word column."""
    if not text or not text.strip():
        return 1
    scale = max(sz_half_pts, 10) / 20.0
    char_w = 115.0 * scale
    space_w = 55.0 * scale
    total = 0
    for physical_line in text.split("\n"):
        if not physical_line.strip():
            total += 1
            continue
        if "\t" in physical_line:
            parts = physical_line.split("\t")
            left = parts[0].strip()
            left_avail = tab_stops[0] if tab_stops else max(200.0, avail_twips * 0.85)
            lines = _count_word_wrap_lines(left, left_avail, char_w, space_w)
            total += lines
        else:
            total += _count_word_wrap_lines(physical_line, avail_twips, char_w, space_w)
    return max(total, 1)


def _count_word_wrap_lines(text, avail_twips, char_w, space_w):
    words = text.split()
    if not words:
        return 1
    avail = max(avail_twips, char_w * 2)
    lines = 1
    cur_w = 0.0
    for word in words:
        ww = len(word) * char_w
        if cur_w > 0 and cur_w + space_w + ww > avail:
            lines += 1
            cur_w = ww
        else:
            cur_w = ww if cur_w == 0 else cur_w + space_w + ww
    return lines


def _paragraph_layout_metrics(p_elem, text, col_width):
    """Return `(before, after, line_h, lines)` in twips for vertical alignment in multi-column sections."""
    p_pr = p_elem.find(f"{_W_NS}pPr")
    sp = p_pr.find(f"{_W_NS}spacing") if p_pr is not None else None
    ind = p_pr.find(f"{_W_NS}ind") if p_pr is not None else None

    before = int(sp.attrib.get(f"{_W_NS}before", 0)) if sp is not None else 0
    after = int(sp.attrib.get(f"{_W_NS}after", 0)) if sp is not None else 0
    line = int(sp.attrib.get(f"{_W_NS}line", 240)) if sp is not None else 240
    rule = sp.attrib.get(f"{_W_NS}lineRule", "auto") if sp is not None else "auto"

    left = int(ind.attrib.get(f"{_W_NS}left", 0)) if ind is not None else 0
    right = int(ind.attrib.get(f"{_W_NS}right", 0)) if ind is not None else 0
    avail = max(200, col_width - max(0, left) - max(0, right))

    tab_stops = []
    if p_pr is not None:
        tabs_el = p_pr.find(f"{_W_NS}tabs")
        if tabs_el is not None:
            for tab in tabs_el.findall(f"{_W_NS}tab"):
                pos = tab.attrib.get(f"{_W_NS}pos")
                if pos and pos.isdigit():
                    tab_stops.append(int(pos) - max(0, left))

    sz_el = None
    for run in _iter_inline_runs(p_elem):
        r_pr = run.find(f"{_W_NS}rPr")
        if r_pr is not None:
            sz_el = r_pr.find(f"{_W_NS}sz")
            if sz_el is not None:
                break
    sz_hp = int(sz_el.attrib.get(f"{_W_NS}val", 20)) if sz_el is not None else 20

    if rule == "exact":
        line_h = float(line)
    else:
        line_h = (sz_hp * 10.0) * (line / 240.0) * 1.15

    lines = _estimate_wrapped_lines(text, avail, sz_hp, tab_stops or None)
    return before, after, line_h, lines


def _classify_multicolumn_roles(columns):
    """Classify each column of a multi-column Word section by its header/content role."""
    roles = []
    for col_items in columns:
        joined = "\n".join(it["text"] for it in col_items if it["text"].strip())
        compact = _compact_upper(joined)
        if not compact:
            roles.append("empty")
        elif any(parse_date_string(it["text"]) for it in col_items if it["text"].strip()):
            roles.append("date")
        elif _CAMPUS_HEADER_RE.search(joined):
            roles.append("campus")
        elif "COORDINAT" in compact:
            roles.append("coordinator")
        elif "INVIGILAT" in compact:
            roles.append("invigilator")
        elif _VENUE_HEADER_RE.search(joined) and not _TIME_HEADER_RE.search(joined):
            roles.append("venue")
        elif _TIME_HEADER_RE.search(joined) or _find_valid_course_matches(joined.upper()):
            roles.append("slot")
        elif _HRS_HEADER_RE.search(joined):
            roles.append("hrs")
        else:
            roles.append("other")
    return roles


def _split_delimited_column_blocks(col_items, header_re):
    """
    Split a column (e.g. CAMPUS or VENUE) into day blocks using a header regex.
    Handles concatenated paragraphs like 'VENUE DMMLC' and 'DAC 201 VENUE'.
    Returns `(pre_items, blocks)` where each block is `{"start_y": float, "items": [{"text": str, "y": float}]}`.
    """
    pre_items = []
    blocks = []
    for it in col_items:
        raw = it["text"]
        if not raw.strip():
            continue
        parts = header_re.split(raw)
        if len(parts) == 1:
            val = _collapse_ws(raw)
            if val:
                target = blocks[-1]["items"] if blocks else pre_items
                target.append({"text": val, "y": it["y"]})
            continue

        # Approximate vertical offsets inside a single paragraph split across wrapped lines
        line_h = it["line_h"]
        n_segments = sum(1 for p in parts if p.strip()) + (len(parts) - 1)
        step = (line_h * it["lines"]) / max(n_segments, 1)
        cur_y = it["y"]

        before_txt = _collapse_ws(parts[0])
        if before_txt:
            target = blocks[-1]["items"] if blocks else pre_items
            target.append({"text": before_txt, "y": cur_y})
            cur_y += step

        for seg in parts[1:]:
            blocks.append({"start_y": cur_y, "items": []})
            cur_y += step
            after_txt = _collapse_ws(seg)
            if after_txt:
                blocks[-1]["items"].append({"text": after_txt, "y": cur_y})
                cur_y += step

    return pre_items, blocks


def _split_slot_column_blocks(col_items, default_time_range):
    """
    Split a multi-column course slot column into day blocks anchored by time-range headers.
    Returns `(pre_entries, blocks)` where each block has `start_y`, `time_range`, and `units`.
    """
    pre_raw = []
    raw_blocks = []
    expecting_meridiem = False

    for it in col_items:
        raw = it["text"]
        if not raw.strip():
            continue
        left_part = raw.split("\t", 1)[0]
        time_match = _TIME_HEADER_RE.search(left_part)
        if time_match:
            time_str = _collapse_ws(time_match.group(1))
            raw_blocks.append(
                {
                    "start_y": it["y"],
                    "time_str": time_str,
                    "entries": [],
                }
            )
            expecting_meridiem = not re.search(r"(?:AM|PM)\s*$", time_str, re.IGNORECASE)
            continue

        # Handle wrapped trailing AM/PM on the line right below a time header (e.g. '8.30AM- 11.30\tHR' / 'AM\tS')
        if expecting_meridiem and raw_blocks and not raw_blocks[-1]["entries"]:
            m_tail = re.match(r"^\s*(AM|PM)\b", left_part, re.IGNORECASE)
            if m_tail:
                raw_blocks[-1]["time_str"] = f"{raw_blocks[-1]['time_str']} {m_tail.group(1).upper()}"
                expecting_meridiem = False
                remainder = left_part[m_tail.end():].strip()
                if not remainder:
                    continue
                raw = raw[m_tail.end():]
            else:
                expecting_meridiem = False

        # Extract optional tab-separated duration column (e.g. 'NUR 420\t3')
        hrs_val = None
        course_line = raw
        if "\t" in raw:
            tab_parts = raw.rsplit("\t", 1)
            candidate_hrs = _parse_duration_token(tab_parts[1])
            if candidate_hrs is not None:
                hrs_val = candidate_hrs
                course_line = tab_parts[0]
            elif _compact_upper(tab_parts[1]) in ("HR", "HRS", "S"):
                course_line = tab_parts[0]

        target = raw_blocks[-1]["entries"] if raw_blocks else pre_raw
        target.append((course_line, hrs_val, it["y"]))

    blocks = []
    for rb in raw_blocks:
        s_t, _, dur = parse_time_range(rb["time_str"])
        t_range = rb["time_str"] if (s_t and dur > 0) else default_time_range
        blocks.append(
            {
                "start_y": rb["start_y"],
                "time_range": t_range,
                "units": _group_course_lines(rb["entries"]),
            }
        )
    return _group_course_lines(pre_raw), blocks


def _pick_campus_for_y(campus_entries, rel_y, fallback_campus):
    if not campus_entries:
        return fallback_campus
    if len(campus_entries) == 1:
        return campus_entries[0]["text"]
    chosen = campus_entries[0]["text"]
    for entry in campus_entries:
        if entry["rel_y"] <= rel_y + _CAMPUS_Y_TOLERANCE:
            chosen = entry["text"]
        else:
            break
    return chosen


def _normalize_block_items(items, start_y, height):
    denom = max(float(height), 1.0)
    normalized = []
    for item in items:
        copy = dict(item)
        copy["rel_y"] = (item["y"] - start_y) / denom
        normalized.append(copy)
    return normalized


def _align_blocks_to_days(pre_items, blocks, dates, max_y, items_key="items"):
    """Align per-column day blocks to dates directly when counts match, else by Y interval."""
    n_days = len(dates)
    by_day = [[] for _ in range(n_days)]
    if len(blocks) == n_days and not pre_items:
        for d_idx, blk in enumerate(blocks):
            h = (
                blocks[d_idx + 1]["start_y"] - blk["start_y"]
                if d_idx + 1 < n_days
                else max(max_y - blk["start_y"], 1.0)
            )
            by_day[d_idx] = _normalize_block_items(blk[items_key], blk["start_y"], h)
        return by_day

    flat = list(pre_items) + [it for blk in blocks for it in blk[items_key]]
    for item in flat:
        d_idx = _find_date_bucket(dates, item["y"])
        y0 = dates[d_idx]["y"]
        y1 = dates[d_idx + 1]["y"] if d_idx + 1 < n_days else max_y
        h = max(float(y1 - y0), 1.0)
        by_day[d_idx].append({**item, "rel_y": (item["y"] - y0) / h})
    return by_day


def _append_exam(all_exams, seen_keys, code, title, exam_date, start_time, end_time, venue, duration):
    naive_dt = datetime.combine(exam_date, start_time)
    full_dt = timezone.make_aware(naive_dt)
    clean_code = code[:50]
    clean_title = _collapse_ws(title)[:200]
    clean_venue = _collapse_ws(venue)[:100]
    key = (clean_code, full_dt, clean_venue)
    if key in seen_keys:
        return
    seen_keys.add(key)
    all_exams.append(
        {
            "course_code": clean_code,
            "title": clean_title,
            "date": full_dt,
            "end_time": end_time,
            "venue": clean_venue,
            "duration_hours": duration,
        }
    )


def _parse_multicolumn_section(p_elems, col_widths, state, all_exams, seen_keys):
    """Parse a multi-column Word section (commonly produced by PDF-to-DOCX conversion)."""
    num_cols = max(len(col_widths), 1)
    columns = [[] for _ in range(num_cols)]
    col_y = [0.0] * num_cols
    col_idx = 0

    for p_elem in p_elems:
        segments = _split_paragraph_by_column_breaks(p_elem)
        for seg_idx, seg_text in enumerate(segments):
            if seg_idx > 0:
                col_idx += 1
                if col_idx >= len(columns):
                    columns.append([])
                    col_y.append(0.0)
                    col_widths.append(col_widths[-1] if col_widths else 1500)
            cw = col_widths[col_idx] if col_idx < len(col_widths) else 1500
            before, after, line_h, lines = _paragraph_layout_metrics(p_elem, seg_text, cw)
            if seg_idx == 0:
                col_y[col_idx] += before
            # Skip synthetic leading empty segment right before a column break at start of paragraph
            if not (seg_idx == 0 and len(segments) > 1 and not seg_text):
                columns[col_idx].append(
                    {
                        "text": seg_text,
                        "y": col_y[col_idx],
                        "line_h": line_h,
                        "lines": lines,
                    }
                )
                col_y[col_idx] += line_h * lines + (after if seg_idx == len(segments) - 1 else 0)

    roles = _classify_multicolumn_roles(columns)
    date_cols = [i for i, r in enumerate(roles) if r == "date"]
    campus_cols = [i for i, r in enumerate(roles) if r == "campus"]
    slot_specs = []
    for i, r in enumerate(roles):
        if r == "slot":
            hrs_col = None
            venue_col = None
            for j in range(i + 1, len(roles)):
                if roles[j] == "slot":
                    break
                if roles[j] == "hrs" and hrs_col is None:
                    hrs_col = j
                elif roles[j] == "venue" and venue_col is None:
                    venue_col = j
            slot_specs.append((i, hrs_col, venue_col))

    if not slot_specs:
        return

    # Collect date anchors
    dates = []
    if date_cols:
        for it in columns[date_cols[0]]:
            d = parse_date_string(it["text"])
            if d:
                dates.append({"date": d, "y": it["y"]})
    if not dates:
        if state["current_date"]:
            dates = [{"date": state["current_date"], "y": 0.0}]
        else:
            return

    n_days = len(dates)
    max_y = max(col_y) if col_y else 1.0

    # Parse campus column into per-day normalized entries
    campus_by_day = [[] for _ in range(n_days)]
    if campus_cols:
        pre_c, c_blocks = _split_delimited_column_blocks(columns[campus_cols[0]], _CAMPUS_HEADER_RE)
        campus_by_day = _align_blocks_to_days(pre_c, c_blocks, dates, max_y)

    # Parse each slot (and paired venue / hrs columns) into per-day normalized entries
    parsed_slots = []
    for slot_idx, (s_col, h_col, v_col) in enumerate(slot_specs):
        default_tr = state["slot_times"].get(
            slot_idx,
            _DEFAULT_SLOT_TIMES[slot_idx] if slot_idx < len(_DEFAULT_SLOT_TIMES) else _DEFAULT_SLOT_TIMES[-1],
        )
        pre_u, s_blocks = _split_slot_column_blocks(columns[s_col], default_tr)
        units_by_day = _align_blocks_to_days(pre_u, s_blocks, dates, max_y, items_key="units")
        if len(s_blocks) == n_days and not pre_u:
            time_by_day = [blk["time_range"] for blk in s_blocks]
        elif s_blocks:
            time_by_day = [s_blocks[min(d, len(s_blocks) - 1)]["time_range"] for d in range(n_days)]
        else:
            time_by_day = [default_tr] * n_days

        venues_by_day = [[] for _ in range(n_days)]
        if v_col is not None:
            pre_v, v_blocks = _split_delimited_column_blocks(columns[v_col], _VENUE_HEADER_RE)
            venues_by_day = _align_blocks_to_days(pre_v, v_blocks, dates, max_y)

        hrs_by_day = [[] for _ in range(n_days)]
        if h_col is not None:
            pre_h, h_blocks = _split_delimited_column_blocks(columns[h_col], _HRS_HEADER_RE)
            hrs_by_day = _align_blocks_to_days(pre_h, h_blocks, dates, max_y)

        parsed_slots.append((slot_idx, time_by_day, units_by_day, venues_by_day, hrs_by_day))

    # Emit exams day by day and keep shared state up to date for following sections/tables
    for d_idx, d_meta in enumerate(dates):
        day_date = d_meta["date"]
        if day_date != state["current_date"]:
            state["current_date"] = day_date
            state["last_campus"] = ""
        day_campuses = sorted(campus_by_day[d_idx], key=lambda c: c["rel_y"])

        for slot_idx, time_by_day, units_by_day, venues_by_day, hrs_by_day in parsed_slots:
            time_str = time_by_day[d_idx]
            state["slot_times"][slot_idx] = time_str
            s_time, e_time, dur_fallback = parse_time_range(time_str)
            if not s_time:
                continue

            campus_venues = {}
            for v_item in venues_by_day[d_idx]:
                v_campus = _pick_campus_for_y(day_campuses, v_item["rel_y"], state["last_campus"])
                campus_venues.setdefault(v_campus, []).append(v_item)
                state["slot_venues"][(day_date, v_campus, slot_idx)] = v_item["text"]

            day_hrs = [
                (h_item["rel_y"], _parse_duration_token(h_item["text"]))
                for h_item in hrs_by_day[d_idx]
            ]
            day_hrs = [(ry, dv) for ry, dv in day_hrs if dv is not None]

            for unit in units_by_day[d_idx]:
                u_campus = _pick_campus_for_y(day_campuses, unit["rel_y"], state["last_campus"])
                v_list = campus_venues.get(u_campus, [])
                if len(v_list) == 1:
                    venue = v_list[0]["text"]
                elif len(v_list) > 1:
                    venue = min(v_list, key=lambda v: abs(v["rel_y"] - unit["rel_y"]))["text"]
                else:
                    venue = state["slot_venues"].get((day_date, u_campus, slot_idx), "TBA")

                full_venue = f"{u_campus} - {venue}" if u_campus else venue

                dur = unit["hrs"]
                if dur is None and day_hrs:
                    dur = min(day_hrs, key=lambda pair: abs(pair[0] - unit["rel_y"]))[1]
                if dur is None:
                    dur = dur_fallback

                for code in unit["codes"]:
                    _append_exam(
                        all_exams,
                        seen_keys,
                        code=code,
                        title=unit["title"],
                        exam_date=day_date,
                        start_time=s_time,
                        end_time=e_time,
                        venue=full_venue,
                        duration=dur,
                    )

        if day_campuses:
            state["last_campus"] = day_campuses[-1]["text"]


def _find_date_bucket(dates, y_pos):
    chosen = 0
    for idx, d_meta in enumerate(dates):
        if d_meta["y"] <= y_pos + 120:
            chosen = idx
        else:
            break
    return chosen


def _detect_table_header_layout(cells, compact_cells, fallback_times):
    """Detect date, campus, and (course, hrs, venue, time_range) column indices from a table header row."""
    date_col = 0
    for idx, (raw, comp) in enumerate(zip(cells, compact_cells)):
        if parse_date_string(raw) or comp in ("DATE", "DAY", "DAY/DATE"):
            date_col = idx
            break

    campus_col = 1
    for idx, comp in enumerate(compact_cells):
        if "CAMPUS" in comp:
            campus_col = idx
            break

    time_cols = []
    for idx, raw in enumerate(cells):
        m = _TIME_HEADER_RE.search(raw)
        if m:
            time_cols.append((idx, _collapse_ws(m.group(1))))

    if not time_cols:
        return None

    slots = []
    for slot_idx, (c_col, time_str) in enumerate(time_cols):
        next_c_col = time_cols[slot_idx + 1][0] if slot_idx + 1 < len(time_cols) else len(cells)
        hrs_col = None
        venue_col = None
        for j in range(c_col + 1, next_c_col):
            comp = compact_cells[j]
            if hrs_col is None and comp in ("HRS", "HR", "HOURS", "DURATION"):
                hrs_col = j
            elif venue_col is None and "VENUE" in comp:
                venue_col = j
        s_t, _, dur = parse_time_range(time_str)
        if not s_t or dur <= 0:
            time_str = fallback_times.get(
                slot_idx,
                _DEFAULT_SLOT_TIMES[slot_idx] if slot_idx < len(_DEFAULT_SLOT_TIMES) else _DEFAULT_SLOT_TIMES[-1],
            )
        slots.append((c_col, hrs_col, venue_col, time_str))

    return date_col, campus_col, slots


def _is_nursing_table_header(raw_cells, compact_cells):
    if any(_find_valid_course_matches(c.upper()) for c in raw_cells):
        return False
    if any("COORDINAT" in c or "CAMPUS" in c or "INVIGILAT" in c for c in compact_cells):
        return True
    marker_count = sum(1 for c in compact_cells if c in ("HRS", "HOURS", "VENUE", "DATE", "DAY"))
    return marker_count >= 2


def _parse_nursing_table(tbl_elem, parent_doc, state, all_exams, seen_keys):
    """Parse a Word table containing nursing exam rows, propagating state from earlier sections/rows."""
    table = Table(tbl_elem, parent_doc)
    date_col = 0
    campus_col = 1
    slots = [
        (3, 4, 5, state["slot_times"].get(0, _DEFAULT_SLOT_TIMES[0])),
        (7, 8, 9, state["slot_times"].get(1, _DEFAULT_SLOT_TIMES[1])),
    ]
    seen_course_tcs = set()

    for row in table.rows:
        row_cells = row.cells
        if len(row_cells) < 5:
            continue

        cell_tcs = [c._tc for c in row_cells]
        cells = [_cell_plain_text(tc) for tc in cell_tcs]
        if not any(cells):
            continue

        compact = [_compact_upper(c) for c in cells]

        # 1. Date Propagation (check BEFORE skipping header rows, as dates live on header rows)
        if date_col < len(cells):
            potential_date = parse_date_string(cells[date_col])
            if potential_date and potential_date != state["current_date"]:
                state["current_date"] = potential_date
                state["last_campus"] = ""

        # 2. Header Detection & Dynamic Slot Discovery
        if _is_nursing_table_header(cells, compact):
            layout = _detect_table_header_layout(cells, compact, state["slot_times"])
            if layout:
                date_col, campus_col, slots = layout
                for slot_idx, (_, _, _, t_str) in enumerate(slots):
                    state["slot_times"][slot_idx] = t_str
            continue

        if not state["current_date"]:
            continue

        # 3. Campus Propagation
        raw_campus = _collapse_ws(cells[campus_col]) if campus_col < len(cells) else ""
        if raw_campus:
            campus = raw_campus
            state["last_campus"] = campus
        else:
            campus = state["last_campus"]

        # 4. Extract Exams for Each Slot
        for slot_idx, (c_col, h_col, v_col, time_range) in enumerate(slots):
            if c_col >= len(cells):
                continue

            venue_text = cells[v_col] if (v_col is not None and v_col < len(cells)) else ""
            venues = [_collapse_ws(v) for v in venue_text.split("\n") if v.strip()]
            if venues:
                state["slot_venues"][(state["current_date"], campus, slot_idx)] = venues[-1]

            # Avoid emitting duplicate exams when a course cell is vertically merged across rows
            if cell_tcs[c_col] in seen_course_tcs:
                continue
            seen_course_tcs.add(cell_tcs[c_col])

            course_text = cells[c_col]
            if not course_text or _compact_upper(course_text) in ("NONE", "NIL", "N/A"):
                continue

            s_time, e_time, dur_fallback = parse_time_range(time_range)
            if not s_time:
                continue

            units = _group_course_lines([(line, None, None) for line in course_text.split("\n")])
            if not units:
                continue

            hrs_text = cells[h_col] if (h_col is not None and h_col < len(cells)) else ""
            durations = [
                dv for dv in (_parse_duration_token(line) for line in hrs_text.split("\n")) if dv is not None
            ]

            for u_idx, unit in enumerate(units):
                dur = (
                    unit["hrs"]
                    if unit["hrs"] is not None
                    else (durations[u_idx] if u_idx < len(durations) else (durations[0] if durations else dur_fallback))
                )
                venue = (
                    venues[u_idx]
                    if u_idx < len(venues)
                    else (
                        venues[0]
                        if venues
                        else state["slot_venues"].get((state["current_date"], campus, slot_idx), "TBA")
                    )
                )
                full_venue = f"{campus} - {venue}" if campus else venue

                for code in unit["codes"]:
                    _append_exam(
                        all_exams,
                        seen_keys,
                        code=code,
                        title=unit["title"],
                        exam_date=state["current_date"],
                        start_time=s_time,
                        end_time=e_time,
                        venue=full_venue,
                        duration=dur,
                    )


def _iter_docx_sections(body_elem):
    """Yield `(elements, sectPr_or_None)` tuples for each OOXML section in document order."""
    buf = []
    for child in body_elem:
        if child.tag == f"{_W_NS}sectPr":
            if buf:
                yield buf, child
                buf = []
            continue
        buf.append(child)
        if child.tag == f"{_W_NS}p":
            p_pr = child.find(f"{_W_NS}pPr")
            sect_pr = p_pr.find(f"{_W_NS}sectPr") if p_pr is not None else None
            if sect_pr is not None:
                yield buf, sect_pr
                buf = []
    if buf:
        yield buf, None


def process_nursing_exam_docx(file_path):
    """
    Parses the Nursing School Word document exam timetable.
    Handles standard Word tables, multi-column PDF-converted sections, merged cells,
    multi-line course titles, campus/venue propagation across page breaks, and multi-exam cells.
    """
    doc = docx.Document(file_path)
    all_exams = []
    seen_keys = set()
    state = {
        "current_date": None,
        "last_campus": "",
        "slot_venues": {},
        "slot_times": {0: _DEFAULT_SLOT_TIMES[0], 1: _DEFAULT_SLOT_TIMES[1]},
    }

    for elements, sect_pr in _iter_docx_sections(doc.element.body):
        cols_el = sect_pr.find(f"{_W_NS}cols") if sect_pr is not None else None
        num_cols = int(cols_el.attrib.get(f"{_W_NS}num", 1)) if cols_el is not None else 1

        if num_cols > 1:
            col_widths = [int(c.attrib.get(f"{_W_NS}w", 1500)) for c in cols_el.findall(f"{_W_NS}col")]
            if not col_widths:
                col_widths = [1500] * num_cols

            # Process contiguous paragraph runs as multi-column layouts, preserving any inline tables in order
            p_run = []
            for el in elements:
                if el.tag == f"{_W_NS}p":
                    p_run.append(el)
                elif el.tag == f"{_W_NS}tbl":
                    if p_run:
                        _parse_multicolumn_section(p_run, list(col_widths), state, all_exams, seen_keys)
                        p_run = []
                    _parse_nursing_table(el, doc, state, all_exams, seen_keys)
            if p_run:
                _parse_multicolumn_section(p_run, list(col_widths), state, all_exams, seen_keys)
        else:
            for el in elements:
                if el.tag == f"{_W_NS}p":
                    text = _collapse_ws(_paragraph_plain_text(el))
                    if text and _DAY_PREFIX_RE.search(text):
                        potential_date = parse_date_string(text)
                        if potential_date and potential_date != state["current_date"]:
                            state["current_date"] = potential_date
                            state["last_campus"] = ""
                elif el.tag == f"{_W_NS}tbl":
                    _parse_nursing_table(el, doc, state, all_exams, seen_keys)

    return all_exams
