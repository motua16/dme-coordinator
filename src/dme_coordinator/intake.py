"""Intake: Eleanor's case as documented, plus the supplier directory.

Everything here comes from the brief, except fields marked MOCK, which the
system needs but intake doesn't give (the patient's phone, date of birth and MBI,
the PCP's NPI). They are obviously fake values.
"""

import csv
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from .models import PCP, Case, Patient, Supplier

DIRECTORY = Path(__file__).resolve().parents[2] / "supplier_directory.csv"
CARE_TEAM_PHONE, CARE_TEAM_FAX = "(773) 555-0123", "(773) 555-0124"  # MOCK


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def load_suppliers(path: Path = DIRECTORY) -> list[Supplier]:
    with open(path, newline="") as f:
        return [
            Supplier(id=_slug(row["supplier_name"]), name=row["supplier_name"], phone=row["phone"],
                     address=row["address"], zip=row["address"].rsplit(" ", 1)[-1])
            for row in csv.DictReader(f)
        ]


def eleanor_case(now: datetime) -> Case:
    case = Case(
        id="eleanor-martinez-k0001",
        now=now,
        patient=Patient(
            name="Eleanor Martinez", age=72, dob=date(1954, 3, 14),  # DOB is MOCK
            address="4821 N Damen Ave, Apt 2B, Chicago, IL 60625", zip="60625",
            phone="(773) 555-0100",  # MOCK
            mbi="1EG4-TE5-MK73",  # MOCK (CMS's published example MBI format)
            plan="Original Medicare (Part B)", supplemental=None,
        ),
        pcp=PCP(name="Dr. Sarah Chen", practice="Sunrise Family Medicine, Chicago IL",
                phone="(312) 555-0198", npi="1234567893"),  # NPI is MOCK
        suppliers=load_suppliers(),
    )
    case.learn("pcp", "visit_date", (now - timedelta(days=3)).date(), source="intake")
    case.learn("pcp", "verbal_order_in_chart", True, source="intake")
    case.learn("pcp", "written_order_submitted", False, source="intake")
    case.log("intake", "Case opened from intake: standard manual wheelchair (K0001), no suppliers contacted")
    return case
