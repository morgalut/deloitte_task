from __future__ import annotations

from dataclasses import dataclass

NEW_ENGLAND = ("CT", "MA", "ME", "NH", "RI", "VT")
REGIONS: dict[str, tuple[str, ...]] = {"New England": NEW_ENGLAND}

# FAA "primary airport" level of annual passenger boardings (49 USC 47102).
PRIMARY_AIRPORT_ENPLANEMENTS = 10_000


@dataclass(frozen=True)
class Airport:
    airport_id: int
    code: str
    name: str
    city: str
    state: str
