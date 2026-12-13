"""Alert state. Azure Table Storage in production, an in-memory twin for tests.

Both stores hand out plain dicts carrying `id` and `_etag`. `create` and
`replace` return False instead of raising when another writer got there first,
so callers can re-read and retry.
"""
from __future__ import annotations

import copy
import itertools
import secrets
from datetime import datetime

_INTERNAL = ("id", "_etag")


def _log_row_key(at: datetime) -> str:
    # Inverted timestamp so the newest events sort first.
    return f"{9_999_999_999_999 - int(at.timestamp() * 1000):013d}-{secrets.token_hex(4)}"


class MemoryStore:
    def __init__(self) -> None:
        self._alerts: dict[str, dict] = {}
        self._log: dict[str, dict] = {}
        self._tick: str | None = None
        self._seq = itertools.count(1)

    def get(self, alert_id: str) -> dict | None:
        ent = self._alerts.get(alert_id)
        return copy.deepcopy(ent) if ent else None

    def create(self, ent: dict) -> bool:
        if ent["id"] in self._alerts:
            return False
        ent["_etag"] = str(next(self._seq))
        self._alerts[ent["id"]] = copy.deepcopy(ent)
        return True

    def replace(self, ent: dict) -> bool:
        cur = self._alerts.get(ent["id"])
        if cur is None or cur["_etag"] != ent.get("_etag"):
            return False
        ent["_etag"] = str(next(self._seq))
        self._alerts[ent["id"]] = copy.deepcopy(ent)
        return True

    def list_by_status(self, *statuses: str) -> list[dict]:
        return [copy.deepcopy(e) for e in self._alerts.values() if e["status"] in statuses]

    def log(self, at: datetime, event: str, ent: dict, detail: str = "") -> None:
        self._log[_log_row_key(at)] = _log_entry(at, event, ent, detail)

    def recent_log(self, limit: int = 100) -> list[dict]:
        return [self._log[k] for k in sorted(self._log)[:limit]]

    def set_tick(self, at: datetime) -> None:
        self._tick = at.isoformat()

    def get_tick(self) -> str | None:
        return self._tick


def _log_entry(at: datetime, event: str, ent: dict, detail: str) -> dict:
    return {
        "at": at.isoformat(),
        "event": event,
        "alert_id": ent["id"],
        "title": ent.get("title", ""),
        "severity": ent.get("severity", ""),
        "source": ent.get("source", ""),
        "detail": detail,
    }


class TableStore:
    """One table: partition `alert` = current state, `log` = history, `meta`."""

    def __init__(self, connection_string: str, table: str = "alerts") -> None:
        from azure.data.tables import TableServiceClient

        service = TableServiceClient.from_connection_string(connection_string)
        self._t = service.create_table_if_not_exists(table)

    @staticmethod
    def _from_entity(e) -> dict:
        d = {k: v for k, v in e.items() if k not in ("PartitionKey", "RowKey")}
        d["id"] = e["RowKey"]
        d["_etag"] = e.metadata.get("etag")
        return d

    @staticmethod
    def _to_entity(ent: dict) -> dict:
        e = {k: v for k, v in ent.items() if k not in _INTERNAL}
        e["PartitionKey"] = "alert"
        e["RowKey"] = ent["id"]
        return e

    def get(self, alert_id: str) -> dict | None:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            return self._from_entity(self._t.get_entity("alert", alert_id))
        except ResourceNotFoundError:
            return None

    def create(self, ent: dict) -> bool:
        from azure.core.exceptions import ResourceExistsError

        try:
            meta = self._t.create_entity(self._to_entity(ent))
        except ResourceExistsError:
            return False
        ent["_etag"] = meta.get("etag")
        return True

    def replace(self, ent: dict) -> bool:
        from azure.core import MatchConditions
        from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError
        from azure.data.tables import UpdateMode

        try:
            meta = self._t.update_entity(
                self._to_entity(ent),
                mode=UpdateMode.REPLACE,
                etag=ent.get("_etag"),
                match_condition=MatchConditions.IfNotModified,
            )
        except (ResourceModifiedError, ResourceNotFoundError):
            return False
        ent["_etag"] = meta.get("etag")
        return True

    def list_by_status(self, *statuses: str) -> list[dict]:
        clause = " or ".join(f"status eq '{s}'" for s in statuses)
        rows = self._t.query_entities(f"PartitionKey eq 'alert' and ({clause})")
        return [self._from_entity(e) for e in rows]

    def log(self, at: datetime, event: str, ent: dict, detail: str = "") -> None:
        row = _log_entry(at, event, ent, detail)
        row["PartitionKey"] = "log"
        row["RowKey"] = _log_row_key(at)
        self._t.create_entity(row)

    def recent_log(self, limit: int = 100) -> list[dict]:
        rows = self._t.query_entities("PartitionKey eq 'log'", results_per_page=limit)
        return [dict(e) for e in itertools.islice(rows, limit)]

    def set_tick(self, at: datetime) -> None:
        self._t.upsert_entity({"PartitionKey": "meta", "RowKey": "tick", "at": at.isoformat()})

    def get_tick(self) -> str | None:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            return self._t.get_entity("meta", "tick").get("at")
        except ResourceNotFoundError:
            return None
