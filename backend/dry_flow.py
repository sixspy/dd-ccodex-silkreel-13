"""烘丝房湿度回执与入仓闸。

口径：湿度回执未达标，入仓号一概禁止抬正式栏。
寅班烘丝房湿度超标只许影子待入，不得借总览绿灯代放。
"""
from __future__ import annotations

from datetime import datetime, timezone

from backend import store
from backend.policy import PolicyError

HUMIDITY_LIMIT_PCT = 65.0
DRY_ROOMS = ("寅班烘丝房", "卯班烘丝房", "辰班烘丝房")


def list_receipts(conn) -> list[dict]:
    return store.fetchall(
        conn,
        "SELECT * FROM humidity_receipts ORDER BY id DESC",
    )


def get_receipt(conn, receipt_id: int) -> dict | None:
    return store.fetchone(conn, "SELECT * FROM humidity_receipts WHERE id=?", (receipt_id,))


def humidity_ok(humidity_pct: float, limit_pct: float = HUMIDITY_LIMIT_PCT) -> bool:
    return humidity_pct < limit_pct


def record_receipt(
    conn,
    *,
    receipt_code: str,
    dry_room: str,
    shift: str,
    humidity_pct: float,
    lot_code: str,
    note: str,
    actor: str,
    limit_pct: float = HUMIDITY_LIMIT_PCT,
) -> dict:
    """落一条烘丝湿度回执。超标回执照落，但 humidity_ok 记 0。"""
    if humidity_pct < 0:
        raise PolicyError("湿度读数非法")
    if shift not in dry_room:
        raise PolicyError("烘丝房与班次不匹配")
    ok = 1 if humidity_ok(humidity_pct, limit_pct) else 0
    now = datetime.now(timezone.utc).isoformat()
    try:
        conn.execute(
            """INSERT INTO humidity_receipts(
                 receipt_code, dry_room, shift, humidity_pct, humidity_limit_pct,
                 humidity_ok, lot_code, status, note, recorded_at, operator)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                receipt_code,
                dry_room,
                shift,
                humidity_pct,
                limit_pct,
                ok,
                lot_code,
                "已回执",
                note,
                now,
                actor,
            ),
        )
    except Exception as exc:
        raise PolicyError(f"回执号重复或非法：{exc}") from exc
    rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    store.write_journal(
        conn,
        actor,
        "humidity.receipt",
        f"receipt:{rid}",
        {
            "lot_code": lot_code,
            "humidity_pct": humidity_pct,
            "limit_pct": limit_pct,
            "humidity_ok": bool(ok),
        },
    )
    conn.commit()
    return get_receipt(conn, rid)


def assert_receipt_compliant(receipt: dict | None, lot_code: str) -> dict:
    """未达标回执禁止抬正式栏。"""
    if not receipt:
        raise PolicyError("湿度回执缺失，禁止抬正式入仓栏")
    if receipt["lot_code"] != lot_code:
        raise PolicyError("湿度回执与丝绞号不匹配，禁止抬正式入仓栏")
    if not receipt.get("humidity_ok"):
        raise PolicyError(
            f"湿度回执未达标（{receipt['humidity_pct']}% ≥ {receipt['humidity_limit_pct']}%），禁止抬正式入仓栏"
        )
    return receipt


def stats(conn) -> dict:
    rows = list_receipts(conn)
    ok_n = sum(1 for r in rows if r["humidity_ok"])
    return {"total": len(rows), "compliant": ok_n, "over_limit": len(rows) - ok_n}
