from typing import Literal
from pydantic import model_validator
from api.sema.base import SemaType
from api.sema.enums import CommitStanding
from api.sema.enums import DashboardRole
from api.sema.property_format import GitCommit
from api.sema.property_format import LeftRightDot
from api.sema.property_format import SpaceheatName
from api.sema.property_format import UTCMilliseconds
from api.sema.property_format import UUID4Str
from api.sema.property_format import UtcIso8601Seconds
from api.sema.types.house_operating_status import HouseOperatingStatus
from api.sema.types.old_versions.house_summary_004 import HouseSummary004
from api.sema.types.old_versions.layout_lite_011 import LayoutLite011
from api.sema.types.old_versions.layout_lite_012 import LayoutLite012
from api.sema.types.old_versions.layout_lite_013 import LayoutLite013
from api.sema.types.old_versions.layout_lite_014 import LayoutLite014


class HouseSummary003(SemaType):
    """Sema: https://schemas.electricity.works/types/gw.house.summary/003"""

    role: DashboardRole
    ta_g_node_id: UUID4Str
    g_node_alias: LeftRightDot
    display_name: str | None = None
    layout: LayoutLite011 | LayoutLite012 | LayoutLite013 | LayoutLite014 | None = None
    operating_status: HouseOperatingStatus | None = None
    latest_snapshot_time: UtcIso8601Seconds | None = None
    longest_running_zone_name: SpaceheatName | None = None
    longest_running_zone_start_time: UtcIso8601Seconds | None = None
    scada_commit: GitCommit | None = None
    scada_commit_standing: CommitStanding | None = None
    send_time_ms: UTCMilliseconds
    type_name: Literal["gw.house.summary"] = "gw.house.summary"
    version: Literal["003"] = "003"

    @model_validator(mode="after")
    def check_axiom_1(self) -> "HouseSummary003":
        """
        Axiom 1: ZonePairTogether
        LongestRunningZoneName and LongestRunningZoneStartTime SHALL be present
        together or absent together.
        """
        if (self.longest_running_zone_name is None) != (
            self.longest_running_zone_start_time is None
        ):
            raise ValueError(
                "Axiom 1 (ZonePairTogether) failed: LongestRunningZoneName and "
                "LongestRunningZoneStartTime are present together or absent together."
            )
        return self

    @model_validator(mode="after")
    def check_axiom_2(self) -> "HouseSummary003":
        """
        Axiom 2: StandingNeedsCommit
        ScadaCommitStanding SHALL be absent when ScadaCommit is absent.
        """
        if self.scada_commit is None and self.scada_commit_standing is not None:
            raise ValueError(
                "Axiom 2 (StandingNeedsCommit) failed: ScadaCommitStanding is "
                "present with no ScadaCommit."
            )
        return self

    def upgrade(self) -> HouseSummary004:
        """
        Layout accepts layout.lite 015.
        """
        data = self.model_dump()
        data["version"] = "004"
        return HouseSummary004.model_validate(data)
