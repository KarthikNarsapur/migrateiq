"""How connected Azure directories are tested and read (docs/azure-connect-design.md). The steps
around it, the same as for AWS, are in account_reading.py.

Every sign-in uses the IDs and the code of one record, which the caller has just read from the
tenant's own partition. Nothing of a sign-in is kept for the next one.
"""

from __future__ import annotations

from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from migrateiq.common.deadline import Deadline
from migrateiq.common.errors import InternalError
from migrateiq.common.settings import Settings
from migrateiq.common.tenancy import TenantRepository
from migrateiq.services.account_access import AccessError, AccessProblem
from migrateiq.services.account_reading import REFUSED_EVENT, collect_seconds
from migrateiq.services.azure_access import (
    Token,
    check_ids,
    collect,
    count_subscriptions,
    get_note,
    sign_in,
)
from migrateiq.services.connections import (
    AZURE,
    AZURE_PROBLEMS,
    CONNECTED,
    KIND,
    store_azure_test,
)

COUNT_SECONDS = 25.0
# Left after the count, to store the result.
STORE_SECONDS = 5.0
# Logged when AWS gives us no note: our own fault, and then no connection works.
NOTE_FAILED_EVENT = "web_identity_token_failed"
# Logged when Entra gives no token and it is not clearly the customer's side. It can be a wrong
# setting of ours, and then no connection works.
SIGN_IN_FAILED_EVENT = "azure_sign_in_failed"


class AzureReader:
    refusals = frozenset({AccessProblem.AZURE_REFUSED, AccessProblem.NO_SUBSCRIPTIONS})

    def __init__(self, sts: Any, settings: Settings, logger: Any) -> None:
        if settings.azure_audience_prefix is None:  # Azure is switched off
            raise InternalError("invalid_setting:AZURE_AUDIENCE_PREFIX")
        self._sts, self._prefix, self._logger = sts, settings.azure_audience_prefix, logger

    def accepts(self, connection: dict[str, Any]) -> bool:
        return connection.get(KIND) == AZURE

    def _note(self, external_id: str) -> str:
        try:
            return get_note(self._sts, audience_prefix=self._prefix, external_id=external_id)
        except (BotoCoreError, ClientError) as error:
            code = getattr(error, "response", {}).get("Error", {}).get("Code")
            self._logger.error(NOTE_FAILED_EVENT, error_type=type(error).__name__, error_code=code)
            raise AccessError(AccessProblem.TRY_AGAIN) from None

    def _sign_in(self, connection: dict[str, Any]) -> Token:
        ids = {name: connection.get(name) for name in ("directory_id", "application_id")}
        try:
            check_ids(*ids.values(), connection.get("external_id"))
            return sign_in(self._note(connection["external_id"]), **ids)  # type: ignore[arg-type]
        except AccessError as error:
            if error.problem == AccessProblem.AZURE_REFUSED:
                self._logger.warning(REFUSED_EVENT, reason=str(error.problem))
            elif error.detail is not None:
                self._logger.error(SIGN_IN_FAILED_EVENT, reason=error.detail)
            raise

    def test(
        self,
        repo: TenantRepository,
        connection_id: str,
        connection: dict[str, Any],
        deadline: Deadline,
    ) -> str | None:
        problem, found = None, None
        try:
            token = self._sign_in(connection)
            seconds = min(COUNT_SECONDS, deadline.remaining() - STORE_SECONDS)
            found = count_subscriptions(token, seconds=seconds)
        except AccessError as error:
            problem = str(error.problem)
        except Exception as error:  # noqa: BLE001 - or else the connection stays TESTING
            # The type only: the error can hold IDs.
            self._logger.error("azure_test_crashed", error_type=type(error).__name__)
            problem = str(AccessProblem.TRY_AGAIN)
        stored = store_azure_test(
            repo=repo,
            connection_id=connection_id,
            tested=connection,
            problem=problem,
            subscriptions=found,
        )
        if not stored:
            return None
        return CONNECTED if problem is None else AZURE_PROBLEMS[problem]

    def read(self, connection: dict[str, Any], deadline: Deadline) -> bytes:
        token = self._sign_in(connection)
        return collect(token, label=connection["label"], seconds=collect_seconds(deadline))
