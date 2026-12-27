"""The last integrity check of each capture in the catalog (FR-STO-16).

``integrity_checks`` holds one row for a capture: when its files were last compared with its
manifests, and what was wrong. The rows are kept when ``maruvan reindex`` builds the
captures again. The capture itself is never written to (FR-STO-05).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import insert, select, update

from .db import Catalog, utc_now
from .notifications import tell_damage
from .schema import captures, integrity_checks

PROBLEMS_KEPT = 20
"""Problems of a capture kept in its row; ``problems`` counts all of them."""


def record_check(
    catalog: Catalog,
    capture_id: str,
    package_path: str,
    *,
    files: int,
    size: int,
    problems: Sequence[dict[str, Any]],
    now: dt.datetime | None = None,
) -> None:
    """Replace the last check of a capture; ``package_path`` is relative to the storage. Damage
    that the check before did not find is told (FR-SCH-04)."""
    values = {
        "package_path": package_path,
        "checked_at": now or utc_now(),
        "valid": not problems,
        "files": files,
        "bytes": size,
        "problems": len(problems),
        "problems_json": list(problems[:PROBLEMS_KEPT]) or None,
    }
    table = integrity_checks
    with catalog.write() as conn:
        valid = select(table.c.valid).where(table.c.capture_id == capture_id)
        if problems and conn.execute(valid).scalar() is not False:
            tell_damage(conn, capture_id, problems)
        result = conn.execute(
            update(table).where(table.c.capture_id == capture_id).values(**values)
        )
        if result.rowcount == 0:
            conn.execute(insert(table).values(capture_id=capture_id, **values))


def last_checks(catalog: Catalog) -> dict[str, dict[str, Any]]:
    """The last check of every capture ever checked, by capture id."""
    with catalog.read() as conn:
        rows = conn.execute(select(integrity_checks)).all()
    return {row.capture_id: row._asdict() for row in rows}


def damaged_captures(catalog: Catalog, root: Path) -> list[dict[str, Any]]:
    """Captures whose last check found a problem and that are still in the storage, the
    latest check first; ``path`` is the folder. The catalog knows where a capture is after
    its project was renamed."""
    table = integrity_checks
    with catalog.read() as conn:
        rows = conn.execute(
            select(table, captures.c.package_path.label("current_path"))
            .outerjoin(captures, captures.c.id == table.c.capture_id)
            .where(table.c.valid.is_(False))
            .order_by(table.c.checked_at.desc(), table.c.capture_id)
        ).all()
    found = []
    for row in rows:
        path = root / (row.current_path or row.package_path)
        if path.is_dir():
            found.append({**row._asdict(), "path": path})
    return found
