"""Battery chemistry, and how to tell it from a VIN."""

from enum import StrEnum
import re
from typing import NewType

Vin = NewType("Vin", str)

# 17 characters; I, O and Q are never used.
_VIN = re.compile(r"[A-HJ-NPR-Z0-9]{17}")

# Tesla's world manufacturer identifiers: Fremont, Fremont (Model Y), Shanghai, Berlin, Austin (Cybertruck).
TESLA_WMIS = frozenset({"5YJ", "7SA", "LRW", "XP7", "7G2"})

# Position 7 of a Tesla VIN is the battery type; F is lithium iron phosphate.
_BATTERY_POSITION = 6
_LFP_CODE = "F"


class Chemistry(StrEnum):
    """The battery chemistry. It sets the health band and whether the car needs calibration charges."""

    LFP = "lfp"
    NMC_NCA = "nmc_nca"


class ChemistrySource(StrEnum):
    """Where the chemistry came from."""

    VIN = "vin"
    OWNER = "owner"


def parse_vin(text: str) -> Vin | None:
    """The VIN, or None when the text is not one."""
    vin = text.strip().upper()
    return Vin(vin) if _VIN.fullmatch(vin) else None


def detect(vin: Vin) -> Chemistry | None:
    """The chemistry a VIN shows, or None when the Owner has to say.

    Only Tesla codes the battery in the VIN, and only an F there is certain.
    """
    if vin[:3] in TESLA_WMIS and vin[_BATTERY_POSITION] == _LFP_CODE:
        return Chemistry.LFP
    return None
