"""What a tenant may do in one hour or one day.

Each use takes one numbered slot of the current window with a create that fails if the slot is
there. So calls at the same moment cannot share a slot, and no counter can be wrong. Windows start
at fixed times (UTC), so a tenant can use two windows' worth around such a time.
"""

from __future__ import annotations

from migrateiq.common.errors import ItemExistsError, LimitReachedError
from migrateiq.common.tenancy import TTL_ATTRIBUTE, TenantRepository
from migrateiq.services.models import utc_now


def take_slot(repo: TenantRepository, name: str, *, limit: int, window_seconds: int) -> str:
    """Take a slot, or raise. Returns its key, to give it back if the work was not queued."""
    window = int(utc_now().timestamp()) // window_seconds
    for number in range(limit):
        sk = f"LIMIT#{name}#{window}#{number}"
        try:
            repo.put_item(sk, {TTL_ATTRIBUTE: (window + 2) * window_seconds})
        except ItemExistsError:
            continue
        return sk
    raise LimitReachedError(f"limit_reached:{name}")
