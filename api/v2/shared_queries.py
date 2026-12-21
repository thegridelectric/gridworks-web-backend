from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from gw_data.db.models import GNodeSql, UserInstallationRoleSql, UserSql

# Temporary: owners get the real-time page and this much of the visualizer.
OWNER_LOOKBACK = timedelta(hours=5)
# The browser asks for whole minutes, and its clock may be a little behind.
OWNER_LOOKBACK_GRACE = timedelta(minutes=5)


async def verify_data_access(
    db: AsyncSession,
    username: str,
    installation_id: str,
    effective_date: datetime,
    owner_start: datetime | None = None,
):
    # Users with role admin on the house (or on every house, a null
    # ta_g_node_id) can view anything. An owner can only view the last
    # OWNER_LOOKBACK, and only on the routes behind the visualizer: those pass
    # the earliest time they serve as owner_start, and a route that passes none
    # is closed to owners. All others can only view data that is older than 10
    # days. The URL names the house by its alias; the role names it by its
    # TerminalAsset GNodeId, the g_nodes row at "<alias>.ta".

    ta_g_node_id = select(GNodeSql.id).where(GNodeSql.alias == installation_id + ".ta").scalar_subquery()
    roles_query = select(UserInstallationRoleSql).join(UserSql).filter(
        UserSql.username == username,
        or_(
            UserInstallationRoleSql.ta_g_node_id.is_(None),
            UserInstallationRoleSql.ta_g_node_id == ta_g_node_id,
        )
    )

    result = await db.execute(roles_query)
    roles = {r.role for r in result.scalars().all()}

    now = datetime.now(tz=UTC)
    is_old_data = (now - timedelta(days=10)) > effective_date

    def allows(role: str) -> bool:
        if role == 'admin':
            return True
        if role == 'owner':
            return owner_start is not None and owner_start >= now - OWNER_LOOKBACK - OWNER_LOOKBACK_GRACE
        return is_old_data

    if not any(allows(role) for role in roles):
        raise HTTPException(status_code=404)
