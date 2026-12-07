from dme_coordinator.geo import miles_from_patient, rank_suppliers
from dme_coordinator.intake import load_suppliers
from dme_coordinator.models import Supplier

PATIENT_ADDRESS = "4821 N Damen Ave, Apt 2B, Chicago, IL 60625"


def test_every_directory_address_is_geocoded():
    for s in load_suppliers():
        assert miles_from_patient(PATIENT_ADDRESS, s.address) is not None, s.name


def test_closest_suppliers_come_first():
    ranked = rank_suppliers(PATIENT_ADDRESS, load_suppliers())
    ids = [s.id for s, _ in ranked]
    assert ids[:2] == ["northside-careplus-equipment", "prairie-state-medical-supply"]
    assert ids[-1] == "south-loop-medical-supply"
    miles = [m for _, m in ranked]
    assert miles == sorted(miles)
    assert miles[0] < 1.5


def test_unknown_address_is_ranked_last_not_dropped():
    stranger = Supplier(id="x", name="X", phone="", address="1 Nowhere Rd, Somewhere, IL 60000", zip="60000")
    ranked = rank_suppliers(PATIENT_ADDRESS, load_suppliers() + [stranger])
    assert ranked[-1] == (stranger, None)
    assert len(ranked) == 13
