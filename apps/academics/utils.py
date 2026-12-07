import re

import requests
from bs4 import BeautifulSoup

from config.utils import parse_time_range


def _clean_portal_day(day_raw):
    d = str(day_raw or "").upper()
    if "MON" in d:
        return "Monday"
    if "TUE" in d:
        return "Tuesday"
    if "WED" in d:
        return "Wednesday"
    if "THU" in d:
        return "Thursday"
    if "FRI" in d:
        return "Friday"
    if "SAT" in d:
        return "Saturday"
    if "SUN" in d:
        return "Sunday"
    return "Monday"


def _parse_portal_period(period_raw):
    start_t, end_t, duration = parse_time_range(period_raw)
    if start_t and end_t and duration > 0:
        return start_t.strftime("%H:%M"), end_t.strftime("%H:%M")
    return "08:00", "10:00"


def _parse_portal_timetable_html(html):
    """
    Parse the Daystar Student Portal timetable HTML table.
    Returns `{"codes": [...], "classes": [...]}` or `{"error": ...}`.
    """
    soup = BeautifulSoup(html, "html.parser")

    table = None
    all_tables = soup.find_all("table")
    for t in all_tables:
        text = t.get_text().upper()
        if "UNIT" in text and ("DAY" in text or "PERIOD" in text or "LECTURE ROOM" in text):
            table = t
            break

    if not table:
        return {"error": f"Timetable table not found on the portal page (Found {len(all_tables)} tables). Check failed_table_portal.html", "save_debug": True}

    rows = table.find_all("tr")
    has_my_timetable_header = any("MY TIMETABLE" in r.get_text(separator=" ", strip=True).upper() for r in rows)
    collecting = not has_my_timetable_header

    course_codes = []
    seen_codes = set()
    classes = []

    for row in rows:
        row_text = row.get_text(separator=" ", strip=True).upper()

        if "MY TIMETABLE" in row_text:
            collecting = True
            continue

        if "COURSES IN TIMETABLE" in row_text:
            break

        if not collecting:
            continue

        cells = row.find_all("td")
        if len(cells) < 2:
            continue

        unit_raw = " ".join(cells[0].get_text(strip=True).split())
        unit_upper = unit_raw.upper()
        if not unit_raw or unit_upper == "UNIT" or "COURSE" in unit_upper:
            continue

        clean_unit = re.sub(r"[^A-Z0-9]", "", unit_upper)
        section_raw = " ".join(cells[1].get_text(strip=True).split())
        section_part = section_raw.split("-")[0].strip().upper() if section_raw else ""

        if len(clean_unit) >= 3:
            full_code = f"{clean_unit}{section_part}"
            if full_code not in seen_codes:
                seen_codes.add(full_code)
                course_codes.append(full_code)

        if len(cells) >= 5:
            day_raw = " ".join(cells[2].get_text(strip=True).split())
            period_raw = " ".join(cells[3].get_text(strip=True).split())
            campus_raw = " ".join(cells[4].get_text(strip=True).split())
            venue_raw = " ".join(cells[5].get_text(strip=True).split()) if len(cells) > 5 else ""
            lecturer_raw = " ".join(cells[6].get_text(strip=True).split()) if len(cells) > 6 else ""

            display_code = f"{unit_raw} {section_part}" if section_part else unit_raw
            start_time, end_time = _parse_portal_period(period_raw)

            classes.append(
                {
                    "code": display_code,
                    "unit": unit_raw,
                    "section": section_raw,
                    "title": f"Class: {display_code}",
                    "day_of_week": _clean_portal_day(day_raw),
                    "start_time": start_time,
                    "end_time": end_time,
                    "period": period_raw,
                    "campus": campus_raw,
                    "venue": venue_raw,
                    "lecturer": lecturer_raw,
                }
            )

    return {"codes": course_codes, "classes": classes}


def scrape_portal(admission_number, password):
    """
    Scrapes the Daystar Student Portal to find the student's current unit codes and class timetable rows.
    Returns `{"codes": [...], "classes": [...]}` on success, or `{"error": ...}` on failure.
    """
    LOGIN_URL = "https://student.daystar.ac.ke/"
    # The screenshot shows capitalization: StudentTimeTable
    TIMETABLE_URL = "https://student.daystar.ac.ke/Course/StudentTimeTable"

    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.5",
        "Origin": "https://student.daystar.ac.ke",
        "Referer": "https://student.daystar.ac.ke/",
    })

    PORTAL_TIMEOUT = 30

    try:
        # 1. Start Session
        # Hit the root to get initial load-balancer/session cookies
        session.get("https://student.daystar.ac.ke/", timeout=PORTAL_TIMEOUT)
        
        # 2. AJAX Login (Mirroring portal's jQuery AJAX exactly)
        LOGIN_API_URL = "https://student.daystar.ac.ke/Login/LoginUser"
        
        login_payload = {
            "userlogin": {
                "Username": admission_number,
                "Password": password
            }
        }
        
        # Exact headers and spacing from the portal's script
        headers = {
            "Content-Type": "application/json; charset = utf-8",
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Referer": "https://student.daystar.ac.ke/",
            "Origin": "https://student.daystar.ac.ke"
        }

        login_response = session.post(
            LOGIN_API_URL, 
            json=login_payload, 
            headers=headers,
            timeout=PORTAL_TIMEOUT, 
        )
        
        # 3. Check for Login Success
        try:
            res_json = login_response.json()
            if not res_json.get("success"):
                portal_msg = res_json.get("message") or "Invalid credentials"
                return {"error": f"Portal Sync failed: {portal_msg}. Please check your credentials."}
        except Exception as e:
            # SAVE FOR DEBUGGING
            with open("failed_login_portal.html", "w", encoding="utf-8") as f:
                f.write(login_response.text)
            
            return {"error": f"Portal authentication failed (Non-JSON response). check failed_login_portal.html"}

        # 4. Navigate to Timetable
        # Try primary URL case
        timetable_response = session.get(TIMETABLE_URL, timeout=PORTAL_TIMEOUT)
        
        # Verify we didn't get kicked back to login
        if "Account/Login" in timetable_response.url or "Login/Index" in timetable_response.url:
             # Fallback: try the other capitalization
             alt_url = "https://student.daystar.ac.ke/Course/StudentTimetable"
             timetable_response = session.get(alt_url, timeout=PORTAL_TIMEOUT)
             
             if "Account/Login" in timetable_response.url or "Login/Index" in timetable_response.url:
                 # SAVE FAILED HTML FOR DEBUGGING
                 with open("failed_sync_portal.html", "w", encoding="utf-8") as f:
                     f.write(timetable_response.text)
                 return {"error": "Portal authentication failed (AJAX response ok but session not established). check failed_sync_portal.html"}

        # 5. Parse Timetable
        parsed = _parse_portal_timetable_html(timetable_response.text)
        if "error" in parsed:
            if parsed.pop("save_debug", False):
                with open("failed_table_portal.html", "w", encoding="utf-8") as f:
                    f.write(timetable_response.text)
            return parsed

        return parsed

    except requests.exceptions.RequestException as e:
        return {"error": f"Portal connection failed: {str(e)}"}
    except Exception as e:
        return {"error": f"An unexpected error occurred during sync: {str(e)}"}
