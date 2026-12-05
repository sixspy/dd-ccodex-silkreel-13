"""sr_f13 测试夹具：烘丝湿度回执与影子入仓匣。

命中事故「湿度超标却装绞入仓」。源模块未落地前，夹具在调用时自然失败。
"""
from __future__ import annotations

from pathlib import Path

from backend import (
    bath_stub,
    bobbin_flow,
    cohesion_flow,
    cook_flow,
    denier_seal_flow,
    denier_stub,
    store,
)

HUMIDITY_LIMIT_PCT = 65.0
OVER_LIMIT_PCT = 68.0
COMPLIANT_PCT = 55.0
SHADOW_STATUS = "影子待入"
FORMAL_STATUS = "在库"
LOCK_NAME = "湿度入仓锁"


def fresh_db(path):
    return store.bootstrap(Path(path))


def build_formal_check(conn, *, actor: str = "reeler", suffix: str = "夹具") -> dict:
    """在种子库（批 2 已锁）上搭出合格正式抱合检。"""
    bath_stub.patch(conn, linked=True, last_temp_c=96.8)
    denier_stub.patch(conn, linked=True, last_denier=21.2)
    session = cook_flow.open_session(
        conn,
        session_code=f"煮-寅-{suffix}",
        batch_id=2,
        bath_lane="甲列",
        target_cycles=3,
        note="寅班夹具",
        actor=actor,
    )
    cook_flow.close_session(conn, session["id"], actor)
    curve = denier_seal_flow.open_curve(
        conn,
        curve_code=f"纤-寅-{suffix}",
        session_id=session["id"],
        spindle_lane="甲列",
        as_shadow=False,
        actor=actor,
    )
    for den, ten in ((21.0, 3.2), (21.5, 3.1), (21.3, 3.0)):
        denier_seal_flow.add_point(
            conn,
            curve["id"],
            denier=den,
            tension_cn=ten,
            use_stub=False,
            actor=actor,
        )
    denier_seal_flow.seal_curve(conn, curve["id"], actor)
    spool = bobbin_flow.wind_spool(
        conn,
        spool_code=f"筒-寅-{suffix}",
        session_id=session["id"],
        curve_id=curve["id"],
        gross_g=520.0,
        tare_g=45.0,
        length_m=3200.0,
        actor=actor,
    )
    check = cohesion_flow.record_check(
        conn,
        check_code=f"抱-寅-{suffix}",
        spool_id=spool["id"],
        curve_id=curve["id"],
        cohesion_n=29.0,
        cut_mm=0.55,
        as_shadow=False,
        actor=actor,
    )
    return {"session": session, "curve": curve, "spool": spool, "check": check}


def add_receipt(
    conn,
    *,
    receipt_code: str,
    humidity_pct: float,
    lot_code: str,
    shift: str = "寅班",
    actor: str = "reeler",
) -> dict:
    from backend import dry_flow

    return dry_flow.record_receipt(
        conn,
        receipt_code=receipt_code,
        dry_room="寅班烘丝房",
        shift=shift,
        humidity_pct=humidity_pct,
        lot_code=lot_code,
        note="夹具",
        actor=actor,
    )


def add_bin(
    conn,
    *,
    bin_code: str,
    check_id: int,
    receipt_id: int,
    lot_code: str,
    actor: str = "reeler",
) -> dict:
    from backend import skein_flow

    return skein_flow.stage_bin(
        conn,
        bin_code=bin_code,
        lot_code=lot_code,
        check_id=check_id,
        humidity_receipt_id=receipt_id,
        gross_kg=12.5,
        net_kg=12.0,
        remaining_m=3000.0,
        warehouse_slot="南缫-03-上",
        actor=actor,
    )


def formal_lots(conn) -> list[dict]:
    return store.fetchall(conn, "SELECT * FROM skein_lots ORDER BY id")
