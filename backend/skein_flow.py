"""丝绞入库：影子入仓匣暂存 → 确认后原子升正。

口径：湿度回执未达标，入仓号禁止抬正式栏。超标只许影子待入。
乙路径：正式入仓栏在升正前零改；升正时匣抬正与丝绞落库同事务。
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone

from backend import dry_flow, mutex, store
from backend.policy import PolicyError

LOCK_NAME = "湿度入仓锁"
SHADOW_STATUS = "影子待入"
FORMAL_STATUS = "在库"

_PROMOTE_GUARD = threading.Lock()


def list_lots(conn) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT l.*, ch.check_code, ch.cert_grade, ch.qualified, ch.is_formal,
               h.humidity_pct, h.humidity_ok, b.bin_code
        FROM skein_lots l
        JOIN cohesion_checks ch ON ch.id=l.check_id
        LEFT JOIN skein_bins b ON b.promoted_lot_id=l.id
        LEFT JOIN humidity_receipts h ON h.id=b.humidity_receipt_id
        ORDER BY l.id DESC
        """,
    )


def get_lot(conn, lot_id: int) -> dict | None:
    return store.fetchone(conn, "SELECT * FROM skein_lots WHERE id=?", (lot_id,))


def get_bin(conn, bin_id: int) -> dict | None:
    return store.fetchone(conn, "SELECT * FROM skein_bins WHERE id=?", (bin_id,))


def list_bins(conn) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT b.*, h.receipt_code, h.humidity_pct, h.humidity_limit_pct,
               h.humidity_ok, ch.check_code, ch.cert_grade, ch.qualified, ch.is_formal
        FROM skein_bins b
        JOIN humidity_receipts h ON h.id=b.humidity_receipt_id
        JOIN cohesion_checks ch ON ch.id=b.check_id
        ORDER BY b.id DESC
        """,
    )


def store_skein(
    conn,
    *,
    lot_code: str,
    check_id: int,
    gross_kg: float,
    net_kg: float,
    remaining_m: float,
    warehouse_slot: str,
    actor: str,
) -> dict:
    """历史直写口：仅限未纳入湿度回执的丝绞。

    凡已落湿度回执的丝绞号，一律只许经影子入仓匣升正，防止绕开入仓锁。
    """
    check = store.fetchone(conn, "SELECT * FROM cohesion_checks WHERE id=?", (check_id,))
    if not check:
        raise LookupError("抱合检不存在")
    if not check.get("qualified"):
        raise PolicyError("抱合检未合格，禁止入库")
    receipt = store.fetchone(
        conn,
        "SELECT * FROM humidity_receipts WHERE lot_code=? ORDER BY id DESC",
        (lot_code,),
    )
    if receipt:
        raise PolicyError("该丝绞号已落湿度回执，只许经影子入仓匣升正，禁止直写正式栏")
    if gross_kg < net_kg:
        raise PolicyError("净重不能大于毛重")
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO skein_lots(
             lot_code, check_id, gross_kg, net_kg, remaining_m,
             warehouse_slot, status, stored_at, operator)
           VALUES (?,?,?,?,?,?, '在库', ?, ?)""",
        (lot_code, check_id, gross_kg, net_kg, remaining_m, warehouse_slot, now, actor),
    )
    lid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    store.write_journal(
        conn,
        actor,
        "skein.store",
        f"lot:{lid}",
        {"lot_code": lot_code, "slot": warehouse_slot, "remaining_m": remaining_m},
    )
    conn.commit()
    return get_lot(conn, lid)


def stage_bin(
    conn,
    *,
    bin_code: str,
    lot_code: str,
    check_id: int,
    humidity_receipt_id: int,
    gross_kg: float,
    net_kg: float,
    remaining_m: float,
    warehouse_slot: str,
    actor: str,
) -> dict:
    """装入影子入仓匣。超标回执照样暂存在影子，不改正式入仓栏。"""
    check = store.fetchone(conn, "SELECT * FROM cohesion_checks WHERE id=?", (check_id,))
    if not check:
        raise LookupError("抱合检不存在")
    if not check.get("qualified"):
        raise PolicyError("抱合检未合格，禁止入匣")
    if not check.get("is_formal"):
        raise PolicyError("影子抱合检不得入仓匣")
    receipt = dry_flow.get_receipt(conn, humidity_receipt_id)
    if not receipt:
        raise LookupError("湿度回执不存在")
    if receipt["lot_code"] != lot_code:
        raise PolicyError("湿度回执与丝绞号不匹配，禁止入匣")
    if gross_kg < net_kg:
        raise PolicyError("净重不能大于毛重")
    if store.fetchone(conn, "SELECT id FROM skein_lots WHERE lot_code=?", (lot_code,)):
        raise PolicyError("丝绞号已正式入仓，禁止重复装匣")
    now = datetime.now(timezone.utc).isoformat()
    try:
        conn.execute(
            """INSERT INTO skein_bins(
                 bin_code, lot_code, check_id, humidity_receipt_id, gross_kg, net_kg,
                 remaining_m, warehouse_slot, status, staged_at, operator)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                bin_code,
                lot_code,
                check_id,
                humidity_receipt_id,
                gross_kg,
                net_kg,
                remaining_m,
                warehouse_slot,
                SHADOW_STATUS,
                now,
                actor,
            ),
        )
    except Exception as exc:
        raise PolicyError(f"匣号重复或非法：{exc}") from exc
    bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    store.write_journal(
        conn,
        actor,
        "skein.stage_bin",
        f"bin:{bid}",
        {
            "lot_code": lot_code,
            "slot": warehouse_slot,
            "humidity_ok": bool(receipt.get("humidity_ok")),
        },
    )
    conn.commit()
    return get_bin(conn, bid)


def promote_bin(conn, bin_id: int, actor: str) -> dict:
    """确认后原子升正：匣抬正与正式丝绞落库同事务，湿度未达标一律拒绝。"""
    with _PROMOTE_GUARD:
        b = get_bin(conn, bin_id)
        if not b:
            raise LookupError("入仓匣不存在")
        mutex.acquire(conn, LOCK_NAME, actor)
        try:
            b = get_bin(conn, bin_id)  # 持锁后重读，防并发抬正
            if b["status"] != SHADOW_STATUS:
                mutex.record_lost(conn, LOCK_NAME, actor)
                raise PolicyError("入仓匣已升正或非影子待入，禁止重复抬栏")
            receipt = dry_flow.get_receipt(conn, b["humidity_receipt_id"])
            dry_flow.assert_receipt_compliant(receipt, b["lot_code"])
            if store.fetchone(
                conn, "SELECT id FROM skein_lots WHERE lot_code=?", (b["lot_code"],)
            ):
                mutex.record_lost(conn, LOCK_NAME, actor)
                raise PolicyError("丝绞号已正式入仓，禁止重复抬栏")

            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """INSERT INTO skein_lots(
                     lot_code, check_id, gross_kg, net_kg, remaining_m,
                     warehouse_slot, status, stored_at, operator)
                   VALUES (?,?,?,?,?,?, '在库', ?, ?)""",
                (
                    b["lot_code"],
                    b["check_id"],
                    b["gross_kg"],
                    b["net_kg"],
                    b["remaining_m"],
                    b["warehouse_slot"],
                    now,
                    actor,
                ),
            )
            lid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "UPDATE skein_bins SET status=?, promoted_lot_id=?, promoted_at=? WHERE id=?",
                (FORMAL_STATUS, lid, now, bin_id),
            )
            store.write_journal(
                conn,
                actor,
                "skein.promote_bin",
                f"bin:{bin_id}",
                {"lot_id": lid, "lot_code": b["lot_code"], "slot": b["warehouse_slot"]},
            )
            conn.commit()
            return get_lot(conn, lid)
        except Exception:
            conn.rollback()
            raise
        finally:
            mutex.release(conn, LOCK_NAME, actor)

def shipping_board(conn) -> dict:
    """发运页数据面：逐匣标可入/阻挡，超限绝不判可入。"""
    bins = list_bins(conn)
    rows = []
    for b in bins:
        if b["status"] != SHADOW_STATUS:
            can_promote = False
            reason = "已升正" if b["status"] == FORMAL_STATUS else "匣已作废"
        elif not b["humidity_ok"]:
            can_promote = False
            reason = (
                f"湿度未达标（{b['humidity_pct']}% ≥ {b['humidity_limit_pct']}%），禁止升正"
            )
        elif not (b["qualified"] and b["is_formal"]):
            can_promote = False
            reason = "抱合检非正式合格，禁止升正"
        else:
            can_promote = True
            reason = ""
        row = dict(b)
        row["can_promote"] = can_promote
        row["block_reason"] = reason
        rows.append(row)
    blocked = sum(1 for r in rows if r["status"] == SHADOW_STATUS and not r["can_promote"])
    pending = sum(1 for r in rows if r["status"] == SHADOW_STATUS)
    return {
        "rows": rows[:40],
        "pending": pending,
        "blocked": blocked,
        "formal_lots": list_lots(conn)[:40],
    }


def lot_board(conn) -> dict:
    rows = list_lots(conn)
    in_stock = sum(1 for r in rows if r["status"] == "在库")
    bins = list_bins(conn)
    shadow_pending = sum(1 for b in bins if b["status"] == SHADOW_STATUS)
    blocked_over_limit = sum(
        1
        for b in bins
        if b["status"] == SHADOW_STATUS and not b["humidity_ok"]
    )
    return {
        "in_stock": in_stock,
        "total": len(rows),
        "shadow_pending": shadow_pending,
        "blocked_over_limit": blocked_over_limit,
        "rows": rows[:40],
        "bins": bins[:40],
    }
