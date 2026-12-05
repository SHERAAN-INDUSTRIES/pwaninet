"""
SP-RI04-C development seed — prepares the isolated dev database for the
Spark capability bridge.

Creates (idempotently):
- Academic units used by the Mode-A synthetic corpus (SMA B203, SCS B207)
  plus current academic year / semester scaffolding.
- A student login account ``sp_ri04c_student`` enrolled in those units.
  Password comes from ``SP_RI04C_STUDENT_PASSWORD`` (default documented in
  the runbook — development only, never reuse).
- The ``spark-cli`` service account (``ServiceAccount`` + DRF ``Token``)
  authorized for the bridge. The token is written to ``.env.sp-ri04-c``
  (gitignored via ``.env.*``) — never printed to stdout.

Run from repo root:

  DB_NAME=pwaninet_spri04c DB_HOST=127.0.0.1 DB_USER=postgres DB_PASSWORD=postgres \
  DJANGO_SETTINGS_MODULE=pwaninet.settings.local \
  venv/bin/python scripts/sp_ri04c_dev_seed.py
"""
import os
import sys
from datetime import date
from pathlib import Path

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO)

import django  # noqa: E402

django.setup()

from django.contrib.auth import get_user_model  # noqa: E402
from django.utils import timezone  # noqa: E402
from rest_framework.authtoken.models import Token  # noqa: E402

from documents.academic.models import (  # noqa: E402
    AcademicLevel, AcademicUnit, AcademicYear, Semester, StudentUnitEnrollment,
)
from users.models import ServiceAccount  # noqa: E402

User = get_user_model()

SERVICE_ACCOUNT_NAME = "spark-cli"
SERVICE_ACCOUNT_USERNAME = "spark_cli_svc"
STUDENT_USERNAME = "sp_ri04c_student"
STUDENT_PASSWORD = os.environ.get("SP_RI04C_STUDENT_PASSWORD", "sp-ri04c-dev")
UNITS = [
    ("SMA B203", "Linear Algebra", 3),
    ("SCS B207", "Computer Science Core", 4),
]
ENV_FILE = Path(REPO) / ".env.sp-ri04-c"


def ensure_academic_scaffolding():
    year, _ = AcademicYear.objects.get_or_create(
        code="2025/2026",
        defaults={
            "name": "2025/2026 Academic Year",
            "start_date": date(2025, 8, 1),
            "end_date": date(2026, 6, 30),
            "is_current": True,
        },
    )
    if not AcademicYear.objects.filter(is_current=True).exclude(pk=year.pk).exists():
        AcademicYear.objects.filter(pk=year.pk).update(is_current=True)

    level, _ = AcademicLevel.objects.get_or_create(
        level=1,
        defaults={
            "name": "Year 1",
            "description": "First-year undergraduate level",
            "is_active": True,
        },
    )
    sem, _ = Semester.objects.get_or_create(
        number=1,
        academic_year=year,
        defaults={
            "start_date": date(2025, 9, 1),
            "end_date": date(2026, 1, 31),
            "is_current": True,
        },
    )
    return year, level, sem


def ensure_units():
    units = {}
    for code, name, credits in UNITS:
        unit, _ = AcademicUnit.objects.get_or_create(
            code=code,
            defaults={
                "name": name,
                "slug": code.lower().replace(" ", "-"),
                "description": f"SP-RI04-C dev unit {code}",
                "credit_hours": credits,
                "is_active": True,
            },
        )
        units[code] = unit
    return units


def ensure_student(units, level, sem):
    try:
        user = User.objects.get(username=STUDENT_USERNAME)
    except User.DoesNotExist:
        user = User.objects.create_user(
            username=STUDENT_USERNAME, password=STUDENT_PASSWORD)
    # Dev-only deterministic credential — documented in the runbook.
    user.set_password(STUDENT_PASSWORD)
    user.save()
    for unit in units.values():
        StudentUnitEnrollment.objects.get_or_create(
            user=user, academic_unit=unit, is_active=True,
            defaults={
                "academic_level": level,
                "semester": sem,
                "academic_year": sem.academic_year,
                "source": "custom_elective",
            },
        )
    return user


def ensure_service_account():
    try:
        svc_user = User.objects.get(username=SERVICE_ACCOUNT_USERNAME)
    except User.DoesNotExist:
        svc_user = User.objects.create_user(
            username=SERVICE_ACCOUNT_USERNAME, password=None)
    if svc_user.has_usable_password():
        svc_user.set_unusable_password()
        svc_user.save()
    sa, _ = ServiceAccount.objects.get_or_create(
        user=svc_user,
        defaults={"name": SERVICE_ACCOUNT_NAME, "is_active": True},
    )
    if sa.name != SERVICE_ACCOUNT_NAME:
        sa.name = SERVICE_ACCOUNT_NAME
        sa.is_active = True
        sa.save()
    token, created = Token.objects.get_or_create(user=svc_user)
    return token


def main():
    year, level, sem = ensure_academic_scaffolding()
    units = ensure_units()
    student = ensure_student(units, level, sem)
    token = ensure_service_account()

    ENV_FILE.write_text(
        f"# SP-RI04-C dev bridge credentials (gitignored)\n"
        f"SPARK_VASTO_SERVICE_TOKEN={token.key}\n"
        f"VASTO_BASE_URL=http://127.0.0.1:8010\n"
        f"SP_RI04C_STUDENT_USERNAME={STUDENT_USERNAME}\n"
        f"SP_RI04C_STUDENT_PASSWORD={STUDENT_PASSWORD}\n"
    )
    ENV_FILE.chmod(0o600)

    print("academic year:", year.code, "| semester:", sem.number)
    print("units:", ", ".join(sorted(units)))
    print("student:", student.username, "(enrolled in", len(units), "units)")
    print("service account:", SERVICE_ACCOUNT_NAME)
    print("service token written to:", ENV_FILE)
    print("student password env: SP_RI04C_STUDENT_PASSWORD "
          f"(default '{STUDENT_PASSWORD}')")


if __name__ == "__main__":
    main()
