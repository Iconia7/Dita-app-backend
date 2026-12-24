import re
from zipfile import BadZipFile

from django.contrib.admin.views.decorators import staff_member_required
from django.core.files.storage import FileSystemStorage
from django.db import transaction
from django.db.models import Max, Min, Q
from django.shortcuts import render
from django.utils import timezone

from rest_framework import status, viewsets
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.permissions import IsStaffOrReadOnly
from config.utils import process_exam_excel, process_nursing_exam_docx
from .models import AppConfig, AppUpdate, Exam, Resource, Semester, Task, TimetableUpload
from .serializers import (
    AppConfigSerializer, AppUpdateSerializer, ExamSerializer,
    ResourceSerializer, SemesterSerializer, TaskSerializer
)
from .utils import scrape_portal


_CODE_WITH_SUFFIX_RE = re.compile(r"^([A-Z]{2,4}\d{3,4})([A-Z]+)$")


def normalize_course_codes(raw_codes):
    """Uppercase codes and strip non-alphanumerics so 'NUR-229R A' becomes 'NUR229RA'."""
    codes = []
    for code in raw_codes:
        cleaned = re.sub(r"[^A-Z0-9]", "", str(code).upper())
        if cleaned and cleaned not in codes:
            codes.append(cleaned)
    return codes


def _fallback_exact_codes(code):
    """
    Build ordered exact-match fallback candidates when a sectioned/tracked portal code
    (e.g. 'NUR229RA', 'NUR320RA', 'NUP225UA', 'NUR422A') has no direct prefix match.
    Strips trailing suffix letters one at a time down to the base code (e.g. 'NUR229R',
    then 'NUR229'), and for NUR/NUP also checks the 'R'/'U' track variant.
    Never widens across sibling sections (e.g. 'ACS413A' will NOT match 'ACS413B').
    """
    match = _CODE_WITH_SUFFIX_RE.match(code)
    if not match:
        return []
    base, suffix = match.group(1), match.group(2)
    fallbacks = [f"{base}{suffix[:trim]}" for trim in range(len(suffix) - 1, -1, -1)]
    if base.startswith("NUR"):
        variant = f"{base}R"
        if variant != code and variant not in fallbacks:
            fallbacks.append(variant)
    elif base.startswith("NUP"):
        variant = f"{base}U"
        if variant != code and variant not in fallbacks:
            fallbacks.append(variant)
    return fallbacks


def exams_matching_codes(codes):
    """
    Return exams matching any normalized code, ordered by date.
    Tries prefix matching first (`istartswith`), then per-code exact-match fallbacks
    for trailing section/track suffixes (e.g. 'NUR229RA' -> 'NUR229R' -> 'NUR229',
    'NUR320A' -> 'NUR320' -> 'NUR320R') stopping at the most specific hit.
    """
    if not codes:
        return Exam.objects.none()

    candidate_q = Q()
    fallbacks_by_code = {}
    for code in codes:
        candidate_q |= Q(course_code__istartswith=code)
        fbs = _fallback_exact_codes(code)
        fallbacks_by_code[code] = fbs
        for fb in fbs:
            candidate_q |= Q(course_code__iexact=fb)

    candidates = [
        (pk, raw_code.upper())
        for pk, raw_code in Exam.objects.filter(candidate_q).values_list("pk", "course_code")
    ]
    if not candidates:
        return Exam.objects.none()

    matched_pks = set()
    for code in codes:
        hits = [pk for pk, db_code in candidates if db_code.startswith(code)]
        if not hits:
            for fb in fallbacks_by_code[code]:
                hits = [pk for pk, db_code in candidates if db_code == fb]
                if hits:
                    break
        matched_pks.update(hits)

    if not matched_pks:
        return Exam.objects.none()
    return Exam.objects.filter(pk__in=matched_pks).order_by("date")


class ExamViewSet(viewsets.ReadOnlyModelViewSet):
    """ViewSet for listing and retrieving exams, with support for filtering by course codes provided as query parameters."""

    queryset = Exam.objects.all()
    serializer_class = ExamSerializer
    authentication_classes = []
    permission_classes = [AllowAny]

    def get_queryset(self):
        """Override the get_queryset method to allow filtering exams by course codes provided as query parameters."""
        codes_param = self.request.query_params.get("codes")
        if codes_param:
            return exams_matching_codes(normalize_course_codes(codes_param.split(",")))
        return Exam.objects.none()


class TaskViewSet(viewsets.ModelViewSet):
    """The signed-in student's own tasks."""

    serializer_class = TaskSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        """Students only reach their own tasks."""
        return Task.objects.filter(user=self.request.user).order_by("due_date")

    def perform_create(self, serializer):
        """A new task belongs to whoever added it."""
        serializer.save(user=self.request.user)

    def update(self, request, *args, **kwargs):
        """The app sends only the fields it changes, even with PUT."""
        kwargs["partial"] = True
        return super().update(request, *args, **kwargs)


class ResourceViewSet(viewsets.ModelViewSet):
    """
    ViewSet for managing resources, including listing, retrieving, creating, updating, and deleting resources.
    The viewset allows any user to read resources but restricts write operations to staff.
    """

    queryset = Resource.objects.all()
    serializer_class = ResourceSerializer
    permission_classes = [IsStaffOrReadOnly]


MAX_TIMETABLE_MB = 10


@staff_member_required
def upload_timetable(request):
    """
    Page where staff upload the exam timetable.
    - Excel (.xlsx) replaces every exam.
    - Word (.docx, Nursing) adds its exams to the existing ones.
    """
    context = {"max_mb": MAX_TIMETABLE_MB}
    if request.method == "POST":
        try:
            context["saved"] = _import_timetable(request.FILES.get("myfile"), request.user)
        except Exception as e:
            context["error"] = str(e) or "The file could not be read."
    context["last_upload"] = TimetableUpload.objects.first()
    return render(request, "upload.html", context)


def _import_timetable(myfile, user):
    """Save the exams in an uploaded file. Raises with a message for staff when nothing was changed."""
    if not myfile:
        raise ValueError("Choose a file first.")
    if myfile.size > MAX_TIMETABLE_MB * 1024 * 1024:
        raise ValueError(f"That file is larger than {MAX_TIMETABLE_MB} MB.")
    name = myfile.name.lower()
    if name.endswith(".xlsx"):
        parse, replaces_all = process_exam_excel, True
    elif name.endswith(".docx"):
        parse, replaces_all = process_nursing_exam_docx, False
    else:
        raise ValueError("Choose an Excel (.xlsx) or Word (.docx) file.")

    fs = FileSystemStorage()
    filename = fs.save(myfile.name, myfile)
    try:
        exams_data = parse(fs.path(filename))
    except BadZipFile:
        raise ValueError("That file is damaged, or it isn't a real Excel or Word file.")
    finally:
        fs.delete(filename)
    if not exams_data:
        raise ValueError("No exams were found in that file.")

    # Together, so a bad file never leaves students without a timetable
    with transaction.atomic():
        if replaces_all:
            Exam.objects.all().delete()
        Exam.objects.bulk_create(
            Exam(
                course_code=item["course_code"],
                title=item["title"],
                date=item["date"],
                end_time=item["end_time"],
                venue=item["venue"],
                duration_hours=item["duration_hours"],
            )
            for item in exams_data
        )
        return TimetableUpload.objects.create(
            file_name=myfile.name[:255],
            replaced_all=replaces_all,
            exam_count=len(exams_data),
            uploaded_by=user,
        )


def _exam_period():
    """The months the timetable covers, such as 'December 2026' or 'November – December 2026'."""
    span = Exam.objects.aggregate(first=Min("date"), last=Max("date"))
    if not span["last"]:
        return ""
    first, last = timezone.localtime(span["first"]), timezone.localtime(span["last"])
    months = (last.year - first.year) * 12 + last.month - first.month
    if months == 0 or months > 3:  # a longer span means leftovers from an older timetable
        return f"{last:%B %Y}"
    return f"{first:%B} – {last:%B %Y}" if first.year == last.year else f"{first:%B %Y} – {last:%B %Y}"


def _next_paper(exams):
    """How long until the student's next paper, or None when all are done. `exams` is in date order."""
    now = timezone.now()
    for number, exam in enumerate(exams):
        if exam.date > now:
            days = (timezone.localdate(exam.date) - timezone.localdate(now)).days
            label = "First paper" if number == 0 else "Next paper"
            if days < 2:
                return {"label": label, "when": "tomorrow" if days else "today"}
            return {"label": f"{label} in", "when": f"{days} days"}
    return None


def public_exam_search(request):
    """Public page where anyone finds exams by unit code, given as ?codes=ACS401,MAT212."""
    exams = list(exams_matching_codes(normalize_course_codes(request.GET.get("codes", "").split(","))))
    context = {"exams": exams, "period": _exam_period(), "next_paper": _next_paper(exams)}
    return render(request, "exam_search.html", context)


@api_view(["GET"])
@permission_classes([AllowAny])
def check_update(request):
    """API view to check for the latest application update."""
    latest_update = AppUpdate.objects.first()
    if latest_update:
        download_url = request.build_absolute_uri(latest_update.apk_file.url) if not latest_update.apk_file.url.startswith("http") else latest_update.apk_file.url
        return Response({
            "version_code": latest_update.version_code,
            "download_url": download_url,
            "release_notes": latest_update.release_notes,
            "is_mandatory": latest_update.is_mandatory
        })
    return Response({"error": "No updates found"}, status=status.HTTP_404_NOT_FOUND)


@api_view(["GET"])
@permission_classes([AllowAny])
def system_status(request):
    """API view to retrieve the general application configuration settings."""
    config, _ = AppConfig.objects.get_or_create(id=1)
    return Response(AppConfigSerializer(config).data)


@api_view(["GET"])
@permission_classes([AllowAny])
def current_semester(request):
    """API view to retrieve the semester running today. `semester` is null between semesters."""
    semester = Semester.current()
    return Response({"semester": SemesterSerializer(semester).data if semester else None})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def portal_sync_exams(request):
    """API view to sync class timetable rows and matched exams with the university portal."""
    import json
    try:
        data = json.loads(request.body) if request.body else request.data
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return Response({"error": "Required fields missing"}, status=status.HTTP_400_BAD_REQUEST)
    adm = (data.get("admission_number") or "").strip()
    pwd = data.get("password") or ""

    if not adm or not pwd:
        return Response({"error": "Required fields missing"}, status=status.HTTP_400_BAD_REQUEST)

    result = scrape_portal(adm, pwd)
    if isinstance(result, dict) and "error" in result:
        return Response(result, status=status.HTTP_400_BAD_REQUEST)

    if isinstance(result, dict):
        codes = result.get("codes", [])
        classes = result.get("classes", [])
    else:
        codes = result
        classes = []

    unit_codes = normalize_course_codes(codes)
    # Use the same prefix matching as the public search page so the count shown
    # in the sync dialog equals the number of exams on the page it redirects to.
    matched_exams = list(exams_matching_codes(unit_codes))
    serializer = ExamSerializer(matched_exams, many=True)

    return Response({
        "count": len(matched_exams),
        "codes_found": unit_codes,
        "classes": classes,
        "exams": serializer.data,
    })


@api_view(["GET"])
@permission_classes([AllowAny])
def well_known_assetlinks(request):
    """
    API view to serve the Digital Asset Links JSON file for Android App Links verification.
    """
    assetlinks_data = [
        {
            "relation": [
                "delegate_permission/common.handle_all_urls"
            ],
            "target": {
                "namespace": "android_app",
                "package_name": "com.dita.mobile",
                "sha256_cert_fingerprints": [
                    "40:D7:44:BB:85:70:42:02:B2:84:E8:F6:47:D9:12:05:DA:0D:FB:F1:45:F4:8C:18:7E:DA:3C:BC:D9:17:4C:71"
                ]
            }
        }
    ]
    return Response(assetlinks_data)
