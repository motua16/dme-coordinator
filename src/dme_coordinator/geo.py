"""Rank suppliers by straight-line distance from the patient.

MOCK geocoder: the directory gives addresses only. Coordinates below were derived by
hand from Chicago's address grid (State St = 0 E/W, Madison St = 0 N/S, 800 address
numbers = 1 mile), so they are approximate. Production would call a geocoding API.
Distance only orders the calls; whether a supplier actually delivers to 60625 is
asked on the call, because addresses can't answer it.
"""

from math import asin, cos, radians, sin, sqrt

from .models import Supplier

MOCK_GEOCODE: dict[str, tuple[float, float]] = {
    "4821 N Damen Ave, Apt 2B, Chicago, IL 60625": (41.9692, -87.6764),  # Eleanor
    "1820 N Clark St, Chicago, IL 60614": (41.9149, -87.6363),
    "435 W Erie St, Chicago, IL 60654": (41.8855, -87.6384),
    "3344 N Western Ave, Chicago, IL 60618": (41.9425, -87.6861),
    "5215 N Clark St, Chicago, IL 60640": (41.9764, -87.6649),
    "900 S Wabash Ave, Chicago, IL 60605": (41.8656, -87.6266),
    "1147 W Roosevelt Rd, Chicago, IL 60608": (41.8602, -87.6556),
    "2870 N Halsted St, Chicago, IL 60657": (41.9339, -87.6472),
    "6601 W Touhy Ave, Niles, IL 60714": (42.0123, -87.7880),
    "3400 W Belmont Ave, Chicago, IL 60618": (41.9399, -87.7103),
    "2401 N Lincoln Ave, Chicago, IL 60614": (41.9254, -87.6484),
    "1530 S State St, Chicago, IL 60605": (41.8542, -87.6278),
    "1700 Central St, Evanston, IL 60201": (42.0640, -87.6990),
}


def _haversine_miles(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(radians, (*a, *b))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 3958.8 * asin(sqrt(h))


def miles_from_patient(patient_address: str, address: str) -> float | None:
    if patient_address not in MOCK_GEOCODE or address not in MOCK_GEOCODE:
        return None
    return round(_haversine_miles(MOCK_GEOCODE[patient_address], MOCK_GEOCODE[address]), 2)


def rank_suppliers(patient_address: str, suppliers: list[Supplier]) -> list[tuple[Supplier, float | None]]:
    """Nearest first. Suppliers we can't place go last rather than being dropped."""
    scored = [(s, miles_from_patient(patient_address, s.address)) for s in suppliers]
    return sorted(scored, key=lambda sm: (sm[1] is None, sm[1] or 0.0))
