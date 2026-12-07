import os
import tempfile
import unittest
from datetime import date, datetime, time
from decimal import Decimal
from unittest import mock

import docx
from django.test import RequestFactory, TestCase
from django.utils import timezone
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn

from apps.academics.models import Exam
from apps.academics.utils import _parse_portal_timetable_html
from apps.academics.views import normalize_course_codes, public_exam_search
from config.utils import parse_time_range, process_nursing_exam_docx


class ExamCodeSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.rf = RequestFactory()
        start = timezone.make_aware(datetime(2026, 12, 18, 8, 30))
        for code in ("NUR422", "NUR229", "NUR123R", "NUR320", "NUR320R", "NUP225U", "NUP320", "ACS401A"):
            Exam.objects.create(
                course_code=code, title=code, date=start, end_time=time(11, 30), venue="ATHI RIVER - DMMLC"
            )
        Exam.objects.create(
            course_code="BIL112", title="BIL112", date=start, end_time=None, venue="MAIN - LT1"
        )

    def test_normalize_course_codes_strips_whitespace_and_deduplicates(self):
        self.assertEqual(
            normalize_course_codes([" nur 422 ", "NUR-422", "NUR\t422", "", " - ", "acs-401 a", "NUR-229R A"]),
            ["NUR422", "ACS401A", "NUR229RA"],
        )

    def test_nursing_portal_section_and_track_suffix_matching(self):
        # NUR229RA -> NUR229, NUR422A -> NUR422, NUR320RA -> NUR320R (prefers most specific over NUR320),
        # NUR123A -> NUR123R, NUP225UA -> NUP225U, NUP320UA -> NUP320
        query = "NUR229RA, NUR422A, NUR320RA, NUR123A, NUP225UA, NUP320UA"
        html = public_exam_search(self.rf.get("/public/exams/", {"codes": query})).content.decode("utf-8")
        for expected in ("NUR229", "NUR422", "NUR320R", "NUR123R", "NUP225U", "NUP320"):
            self.assertIn(f'data-code="{expected}"', html)
        # NUR320RA must pick NUR320R and NOT also include NUR320
        self.assertNotIn('data-code="NUR320"', html)

        # NUP225A (missing U in portal) matches NUP225U
        nup_html = public_exam_search(self.rf.get("/public/exams/", {"codes": "NUP-225 A"})).content.decode("utf-8")
        self.assertIn('data-code="NUP225U"', nup_html)

        # Sibling sections and cross-campus prefixes must NEVER cross-match
        bad_html = public_exam_search(self.rf.get("/public/exams/", {"codes": "ACS401B, NUR225A"})).content.decode("utf-8")
        self.assertNotIn('<article class="exam"', bad_html)

    def test_portal_sync_matches_nursing_ra_codes_and_matches_public_page_count(self):
        with mock.patch(
            "apps.academics.views.scrape_portal",
            return_value={"codes": ["NUR229RA", "NUR320RA", "NUP320UA", "ACS401B"], "classes": []},
        ):
            response = self.client.post(
                "/api/portal-sync/",
                data={"admission_number": "22-0001", "password": "x"},
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        matched_codes = {e["course_code"] for e in data["exams"]}
        self.assertEqual(matched_codes, {"NUR229", "NUR320R", "NUP320"})
        page_html = public_exam_search(
            self.rf.get("/public/exams/", {"codes": ",".join(data["codes_found"])})
        ).content.decode("utf-8")
        self.assertEqual(data["count"], page_html.count('<article class="exam"'))

    def test_public_search_ignores_spaces_and_case_and_renders_end_time(self):
        request = self.rf.get("/public/exams/", {"codes": "nur 422, acs 401"})
        response = public_exam_search(request)
        html = response.content.decode("utf-8")
        self.assertEqual(response.status_code, 200)
        self.assertIn("NUR422", html)
        self.assertIn("ACS401A", html)
        self.assertNotIn("NUR320", html)
        self.assertIn("08:30 – 11:30", html)
        self.assertNotIn("autofocus", html)
        self.assertIn('id="btn-cal-all"', html)
        self.assertIn('data-code="NUR422"', html)
        self.assertIn('data-start="2026-12-18T08:30:00+03:00"', html)
        self.assertIn('data-end-time="11:30"', html)
        self.assertEqual(html.count('class="gcal-link"'), 2)

    def test_public_search_omits_dash_without_end_time_and_autofocuses_when_empty(self):
        empty_html = public_exam_search(self.rf.get("/public/exams/")).content.decode("utf-8")
        self.assertIn("autofocus", empty_html)
        self.assertNotIn('id="btn-cal-all"', empty_html)

        bil_html = public_exam_search(self.rf.get("/public/exams/", {"codes": "BIL 112"})).content.decode("utf-8")
        self.assertIn("BIL112", bil_html)
        self.assertIn("08:30", bil_html)
        self.assertNotIn("08:30 –", bil_html)
        self.assertIn('data-end-time=""', bil_html)

    def test_public_search_blank_codes_returns_nothing(self):
        response = public_exam_search(self.rf.get("/public/exams/", {"codes": " , "}))
        html = response.content.decode("utf-8")
        self.assertIn("No exams found", html)
        self.assertNotIn('<article class="exam"', html)

    def test_portal_sync_count_matches_public_page(self):
        with mock.patch("apps.academics.views.scrape_portal", return_value=["NUR 320", "nur320", "ACS401A"]):
            response = self.client.post(
                "/api/portal-sync/",
                data={"admission_number": "22-0001", "password": "x"},
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["codes_found"], ["NUR320", "ACS401A"])
        page_html = public_exam_search(
            self.rf.get("/public/exams/", {"codes": ",".join(data["codes_found"])})
        ).content.decode("utf-8")
        self.assertEqual(data["count"], page_html.count('<article class="exam"'))
        self.assertEqual(data["count"], 3)  # NUR320, NUR320R, ACS401A

    def test_portal_sync_with_no_codes_matches_nothing(self):
        with mock.patch("apps.academics.views.scrape_portal", return_value=[]):
            response = self.client.post(
                "/api/portal-sync/",
                data={"admission_number": "22-0001", "password": "x"},
                content_type="application/json",
            )
        self.assertEqual(response.json()["count"], 0)
        self.assertEqual(response.json()["classes"], [])

    def test_portal_sync_returns_classes_and_ignores_stale_bearer_token(self):
        scraped = {
            "codes": ["ACS401A"],
            "classes": [
                {
                    "code": "ACS-401 A",
                    "unit": "ACS-401",
                    "section": "A-ATH",
                    "title": "Class: ACS-401 A",
                    "day_of_week": "Tuesday",
                    "start_time": "10:00",
                    "end_time": "13:00",
                    "period": "10:00 AM-01:00 PM",
                    "campus": "ATHI",
                    "venue": "COMPLAB3",
                    "lecturer": "Lincoln Kithandi",
                }
            ],
        }
        with mock.patch("apps.academics.views.scrape_portal", return_value=scraped):
            response = self.client.post(
                "/api/portal-sync/",
                data={"admission_number": " 22-0001 ", "password": "x"},
                content_type="application/json",
                HTTP_AUTHORIZATION="Bearer expired.invalid.token",
            )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["codes_found"], ["ACS401A"])
        self.assertEqual(len(data["classes"]), 1)
        self.assertEqual(data["classes"][0]["venue"], "COMPLAB3")


class PortalHtmlParserTests(unittest.TestCase):
    def test_parses_my_timetable_classes_and_stops_at_courses_section(self):
        html = """
        <table class="table table-hover">
          <tr><th>Unit</th><th>Section</th><th>Day of Week</th><th>Period</th><th>Campus</th><th>Lecture Room</th><th>Lecturer</th></tr>
          <tr><td colspan="7">My Timetable</td></tr>
          <tr><td>ACS-442</td><td>A-ATH</td><td>TUESDAY</td><td>10:00 AM-01:00 PM</td><td>ATHI</td><td>COMPLAB3</td><td>Lincoln   Kithandi</td></tr>
          <tr><td>INS-212</td><td>B-NRB</td><td>MONDAY</td><td>02:10 PM-05:10 PM</td><td>NRB</td><td>DAC 201</td><td>Jane   Doe</td></tr>
          <tr><td colspan="7">Courses in Timetable</td></tr>
          <tr><td>ENG-111</td><td>A-ATH</td><td>FRIDAY</td><td>08:00 AM-10:00 AM</td><td>ATHI</td><td>BCC1</td><td>Other</td></tr>
        </table>
        """
        result = _parse_portal_timetable_html(html)
        self.assertEqual(result["codes"], ["ACS442A", "INS212B"])
        self.assertEqual(len(result["classes"]), 2)
        first = result["classes"][0]
        self.assertEqual(first["code"], "ACS-442 A")
        self.assertEqual(first["title"], "Class: ACS-442 A")
        self.assertEqual(first["day_of_week"], "Tuesday")
        self.assertEqual(first["start_time"], "10:00")
        self.assertEqual(first["end_time"], "13:00")
        self.assertEqual(first["venue"], "COMPLAB3")
        self.assertEqual(first["lecturer"], "Lincoln Kithandi")
        self.assertEqual(result["classes"][1]["start_time"], "14:10")
        self.assertEqual(result["classes"][1]["end_time"], "17:10")

    def test_missing_table_returns_error(self):
        result = _parse_portal_timetable_html("<html><body><p>Empty</p></body></html>")
        self.assertIn("error", result)


class ParseTimeRangeTests(unittest.TestCase):
    def test_explicit_meridiems(self):
        start, end, dur = parse_time_range("8.30AM-11.30AM")
        self.assertEqual(start, time(8, 30))
        self.assertEqual(end, time(11, 30))
        self.assertEqual(dur, Decimal("3"))

    def test_shared_trailing_am_and_pm(self):
        start, end, dur = parse_time_range("8.30-11.30 AM")
        self.assertEqual((start, end, dur), (time(8, 30), time(11, 30), Decimal("3")))

        start, end, dur = parse_time_range("1.30-4.30 PM")
        self.assertEqual((start, end, dur), (time(13, 30), time(16, 30), Decimal("3")))

        start, end, dur = parse_time_range("11.30-1.30 PM")
        self.assertEqual((start, end, dur), (time(11, 30), time(13, 30), Decimal("2")))

        start, end, dur = parse_time_range("9.00-12.00 PM")
        self.assertEqual((start, end, dur), (time(9, 0), time(12, 0), Decimal("3")))

    def test_missing_trailing_meridiem(self):
        start, end, dur = parse_time_range("8.30AM- 11.30")
        self.assertEqual((start, end, dur), (time(8, 30), time(11, 30), Decimal("3")))

        start, end, dur = parse_time_range("1.30PM-4.30")
        self.assertEqual((start, end, dur), (time(13, 30), time(16, 30), Decimal("3")))

    def test_24_hour_and_en_dash(self):
        start, end, dur = parse_time_range("14:00–16:30")
        self.assertEqual((start, end, dur), (time(14, 0), time(16, 30), Decimal("2.5")))


class NursingExamDocxParserTests(unittest.TestCase):
    def _save_temp_docx(self, doc):
        fd, path = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        doc.save(path)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        return path

    def test_table_multiline_titles_and_no_false_positive_codes(self):
        doc = docx.Document()
        table = doc.add_table(rows=5, cols=11)
        headers = [
            "FRI 18/12/26",
            "CAMP US",
            "COORDINATO R",
            "8.30-11.30 AM",
            "HR S",
            "VENUE",
            "INVIGILATOR",
            "1.30-4.30 PM",
            "HR S",
            "VENUE",
            "INVIGILATORS",
        ]
        for idx, text in enumerate(headers):
            table.rows[0].cells[idx].text = text

        row1 = [
            "",
            "ATHI RIVER",
            "DR. GRACE",
            "NUR 422 CHN 3",
            "3",
            "DMMLC",
            "MARUSOI",
            "NUR 228\nMIDWIFERY 2",
            "3",
            "DMMLC",
            "DR. GRACE",
        ]
        row2 = [
            "",
            "",
            "",
            "NUR 134 MED\nSURG 1",
            "3",
            "",
            "FRIDAH",
            "NUR 421 LEADERSHIP &\nMANAGEMENT",
            "2.5",
            "",
            "KIMEMIA",
        ]
        row3 = [
            "",
            "",
            "",
            "NUR 230 CHN2",
            "3",
            "",
            "DAMARIS",
            "NUR 320/320R BIOSTAT",
            "3",
            "",
            "KIRUMBU",
        ]
        row4 = [
            "",
            "NRB",
            "DR. SUSAN",
            "NUP 130 CHN 1",
            "3",
            "DAC 201",
            "DR. AGNES",
            "NUP 320\nBIOSTAT",
            "3",
            "",
            "DR. SUSAN",
        ]
        for r_idx, values in enumerate((row1, row2, row3, row4), start=1):
            for c_idx, text in enumerate(values):
                table.rows[r_idx].cells[c_idx].text = text

        # Vertically merge ATHI RIVER campus and venue across rows 1..3
        table.cell(1, 1).merge(table.cell(3, 1))
        table.cell(1, 5).merge(table.cell(3, 5))
        table.cell(1, 9).merge(table.cell(3, 9))

        path = self._save_temp_docx(doc)
        exams = process_nursing_exam_docx(path)
        by_code = {e["course_code"]: e for e in exams}

        self.assertEqual(
            set(by_code.keys()),
            {"NUR422", "NUR228", "NUR134", "NUR421", "NUR230", "NUR320", "NUR320R", "NUP130", "NUP320"},
        )
        self.assertEqual(by_code["NUR422"]["title"], "NUR 422 CHN 3")
        self.assertEqual(by_code["NUR228"]["title"], "NUR 228 MIDWIFERY 2")
        self.assertEqual(by_code["NUR228"]["date"].hour, 13)
        self.assertEqual(by_code["NUR228"]["end_time"], time(16, 30))
        self.assertEqual(by_code["NUR134"]["title"], "NUR 134 MED SURG 1")
        self.assertEqual(by_code["NUR421"]["title"], "NUR 421 LEADERSHIP & MANAGEMENT")
        self.assertEqual(by_code["NUR421"]["duration_hours"], Decimal("2.5"))
        self.assertEqual(by_code["NUR230"]["venue"], "ATHI RIVER - DMMLC")
        self.assertEqual(by_code["NUP130"]["venue"], "NRB - DAC 201")
        # Blank NRB afternoon venue must NOT leak ATHI RIVER's DMMLC
        self.assertEqual(by_code["NUP320"]["venue"], "NRB - TBA")
        self.assertEqual(by_code["NUP320"]["title"], "NUP 320 BIOSTAT")

    def test_vertically_merged_course_cell_not_duplicated(self):
        doc = docx.Document()
        table = doc.add_table(rows=3, cols=11)
        headers = [
            "THUR 17/12/26",
            "CAMPUS",
            "COORDINATOR",
            "8.30AM-11.30AM",
            "HRS",
            "VENUE",
            "INVIGILATOR",
            "1.30PM-4.30PM",
            "HRS",
            "VENUE",
            "INVIGILATORS",
        ]
        for idx, text in enumerate(headers):
            table.rows[0].cells[idx].text = text

        table.rows[1].cells[1].text = "ATHI RIVER"
        table.rows[1].cells[3].text = "NUR 129\nHUMAN PATH"
        table.rows[1].cells[4].text = "3"
        table.rows[1].cells[5].text = "DMMLC"
        table.rows[1].cells[7].text = "NUR 320R BIOSTAT"
        table.rows[1].cells[8].text = "3"
        table.rows[1].cells[9].text = "DMMLC"
        table.rows[2].cells[7].text = "NUR 322 MHN&PSYCH"
        table.rows[2].cells[8].text = "3"

        table.cell(1, 3).merge(table.cell(2, 3))
        table.cell(1, 1).merge(table.cell(2, 1))
        table.cell(1, 5).merge(table.cell(2, 5))
        table.cell(1, 9).merge(table.cell(2, 9))

        path = self._save_temp_docx(doc)
        exams = process_nursing_exam_docx(path)
        codes = [e["course_code"] for e in exams]
        self.assertEqual(codes.count("NUR129"), 1)
        self.assertEqual(set(codes), {"NUR129", "NUR320R", "NUR322"})

    def test_multi_unit_cell_with_continuation_lines(self):
        doc = docx.Document()
        table = doc.add_table(rows=2, cols=11)
        headers = [
            "MON 14/12/26",
            "CAMPUS",
            "COORDINATOR",
            "9.00AM-12.00PM",
            "HRS",
            "VENUE",
            "INVIGILATOR",
            "2.00PM-5.00PM",
            "HRS",
            "VENUE",
            "INVIGILATORS",
        ]
        for idx, text in enumerate(headers):
            table.rows[0].cells[idx].text = text

        table.rows[1].cells[1].text = "ATHI RIVER"
        table.rows[1].cells[3].text = "NUR 129\nHUMAN PATH\nNUR 226\nCAMPUS HEALTH"
        table.rows[1].cells[4].text = "3\n2"
        table.rows[1].cells[5].text = "DMMLC\nLAB 1"

        path = self._save_temp_docx(doc)
        exams = process_nursing_exam_docx(path)
        by_code = {e["course_code"]: e for e in exams}

        self.assertEqual(set(by_code.keys()), {"NUR129", "NUR226"})
        self.assertEqual(by_code["NUR129"]["title"], "NUR 129 HUMAN PATH")
        self.assertEqual(by_code["NUR129"]["duration_hours"], Decimal("3"))
        self.assertEqual(by_code["NUR129"]["venue"], "ATHI RIVER - DMMLC")
        self.assertEqual(by_code["NUR129"]["date"].hour, 9)
        self.assertEqual(by_code["NUR226"]["title"], "NUR 226 CAMPUS HEALTH")
        self.assertEqual(by_code["NUR226"]["duration_hours"], Decimal("2"))
        self.assertEqual(by_code["NUR226"]["venue"], "ATHI RIVER - LAB 1")

    def test_multicolumn_section_and_table_continuation(self):
        """Ensure PDF-converted multi-column sections extract exams and carry state into following tables."""
        doc = docx.Document()
        body = doc.element.body

        # End initial single-column title section
        p_title = doc.add_paragraph("DAYSTAR UNIVERSITY SCHOOL OF NURSING")
        p_title_pr = p_title._p.get_or_add_pPr()
        p_title_pr.append(parse_xml(f'<w:sectPr {nsdecls("w")}><w:type w:val="continuous"/></w:sectPr>'))

        def add_col_p(text, col_break=False, before=0):
            p = OxmlElement("w:p")
            if before:
                p_pr = OxmlElement("w:pPr")
                sp = OxmlElement("w:spacing")
                sp.set(qn("w:before"), str(before))
                p_pr.append(sp)
                p.append(p_pr)
            r = OxmlElement("w:r")
            if col_break:
                br = OxmlElement("w:br")
                br.set(qn("w:type"), "column")
                r.append(br)
            for idx, part in enumerate(text.split("\t")):
                if idx > 0:
                    r.append(OxmlElement("w:tab"))
                t = OxmlElement("w:t")
                t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                t.text = part
                r.append(t)
            p.append(r)
            body.insert(-1, p)
            return p

        # Col 0: Dates
        add_col_p("MON 14/12/26")
        add_col_p("WED 16/12/26", before=1200)

        # Col 1: Campus (MON block spans y=0..1950; NRB sits at y=1520, ~0.78)
        add_col_p("CAMP US ATHI RIVER", col_break=True)
        add_col_p("NRB", before=600)
        add_col_p("CAMP US ATHI RIVER", before=200)

        # Col 2: Morning slot + HRS (MON block spans y=0..1980; NUP 225U sits at y=1520, ~0.77)
        add_col_p("8.30AM-11.30AM\tHR", col_break=True)
        add_col_p("S")
        add_col_p("NUR 225 MED\t3")
        add_col_p("SURG SPEC 1")
        add_col_p("NUP 225U MED\t3", before=600)
        add_col_p("SURG SPEC 1")
        add_col_p("8.30AM- 11.30\tHR", before=20)
        add_col_p("AM\tS")
        add_col_p("NUR 121 MED\t3")
        add_col_p("PHYSIO")

        # Col 3: Morning Venue (DAC 201 sits at y=1390 before VENUE at y=1620, ~0.86)
        add_col_p("VENUE DMMLC", col_break=True)
        add_col_p("DAC 201 VENUE", before=930)
        p_end = add_col_p("DMMLC", before=200)

        # Close 4-column continuous section
        end_p_pr = p_end.find(qn("w:pPr"))
        if end_p_pr is None:
            end_p_pr = OxmlElement("w:pPr")
            p_end.insert(0, end_p_pr)
        end_p_pr.append(
            parse_xml(
                f'<w:sectPr {nsdecls("w")}>'
                '<w:type w:val="continuous"/>'
                '<w:cols w:num="4" w:equalWidth="0">'
                '<w:col w:w="1000" w:space="50"/>'
                '<w:col w:w="800" w:space="50"/>'
                '<w:col w:w="2200" w:space="50"/>'
                '<w:col w:w="1000" w:space="50"/>'
                "</w:cols></w:sectPr>"
            )
        )

        # Continuation table for WED 16/12/26 without repeating date/campus/venue
        table = doc.add_table(rows=1, cols=11)
        table.rows[0].cells[3].text = "NUR 134 MED\nSURG 1"
        table.rows[0].cells[4].text = "3"

        path = self._save_temp_docx(doc)
        exams = process_nursing_exam_docx(path)
        by_code = {e["course_code"]: e for e in exams}

        self.assertEqual(set(by_code.keys()), {"NUR225", "NUP225U", "NUR121", "NUR134"})
        self.assertNotIn("DAC201", by_code)
        self.assertEqual(by_code["NUR225"]["date"].date(), date(2026, 12, 14))
        self.assertEqual(by_code["NUR225"]["venue"], "ATHI RIVER - DMMLC")
        self.assertEqual(by_code["NUP225U"]["venue"], "NRB - DAC 201")
        self.assertEqual(by_code["NUR121"]["date"].date(), date(2026, 12, 16))
        self.assertEqual(by_code["NUR121"]["title"], "NUR 121 MED PHYSIO")
        self.assertEqual(by_code["NUR134"]["date"].date(), date(2026, 12, 16))
        self.assertEqual(by_code["NUR134"]["venue"], "ATHI RIVER - DMMLC")
