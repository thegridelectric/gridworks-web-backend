"""The visualizer's tariff: the fleet's residential time-of-use tariff,
served as the `residential.tou.tariff` word.

Every house in the fleet settles delivery under Versant Rate A-1, so the
route serves that one tariff, the registry's instance. A house's own
tariff is the `Tariff` of its `layout.lite` 015 row, sent to the browser
inside its `gw.house.summary`; this route is the fallback for a house
whose latest layout is older.
"""

from pathlib import Path

from fastapi import APIRouter, Depends

from api.sema.types import ResidentialTouTariff

from ..dependencies import get_current_username

router = APIRouter()

FLEET_TARIFF_PATH = (
    Path(__file__).resolve().parents[2] / "sema" / "samples" / "residential.tou.tariff.000.json"
)

FLEET_TARIFF = ResidentialTouTariff.from_bytes(FLEET_TARIFF_PATH.read_bytes())


@router.get("/api/v2/tou-tariff/current", response_model=None)
async def get_current_tou_tariff(
    username: str = Depends(get_current_username),
) -> dict:
    """The fleet's tariff as a `residential.tou.tariff` word: seasons,
    period windows, delivery prices and holidays."""
    return FLEET_TARIFF.to_dict()
