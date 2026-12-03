from typing import Literal
from api.sema.base import SemaType
from api.sema.property_format import MonthDay


class TouSeason(SemaType):
    """Sema: https://schemas.electricity.works/types/tou.season/000"""

    name: str
    start: MonthDay
    end: MonthDay
    type_name: Literal["tou.season"] = "tou.season"
    version: Literal["000"] = "000"
