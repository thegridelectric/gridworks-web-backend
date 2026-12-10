from typing import Literal
from gateway.sema.base import SemaType
from gateway.sema.enums import TouPeriod
from gateway.sema.types.gw_tou_window import GwTouWindow


class TouPeriodSchedule(SemaType):
    """Sema: https://schemas.electricity.works/types/tou.period.schedule/000"""

    period: TouPeriod
    utility_label: str
    windows: list[GwTouWindow]
    type_name: Literal["tou.period.schedule"] = "tou.period.schedule"
    version: Literal["000"] = "000"
