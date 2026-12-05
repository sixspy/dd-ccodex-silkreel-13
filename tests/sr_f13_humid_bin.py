"""sr_f13 甲/乙路径红灯：湿度超标却装绞入仓。

事故夹具：寅班烘丝房湿度回执未达标，丝绞仍被抬入正式仓。
本组断言「湿度回执未达标禁止抬正式栏」——超标只许影子待入，正式栏零增。
"""
from __future__ import annotations

import pytest

import support_sr13 as fx


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("SILKREEL_DB", str(tmp_path / "sr13.db"))
    conn = fx.fresh_db(tmp_path / "sr13.db")
    yield conn
    conn.close()


def test_incident_fixture_over_limit_receipt_is_not_compliant(conn):
    """夹具本身：湿度 68% 高于 65% 上限，回执必须判未达标。"""
    receipt = fx.add_receipt(
        conn, receipt_code="回-超-01", humidity_pct=fx.OVER_LIMIT_PCT, lot_code="绞-超-01"
    )
    assert receipt["humidity_ok"] == 0, "超限回执不得判达标"
    assert receipt["humidity_pct"] >= fx.HUMIDITY_LIMIT_PCT


def test_over_limit_may_only_wait_in_shadow_bin(conn):
    """湿度超标装绞只许影子待入，正式入仓栏零增。"""
    good = fx.build_formal_check(conn)
    receipt = fx.add_receipt(
        conn, receipt_code="回-超-02", humidity_pct=fx.OVER_LIMIT_PCT, lot_code="绞-超-02"
    )
    before = len(fx.formal_lots(conn))
    b = fx.add_bin(
        conn,
        bin_code="匣-超-02",
        check_id=good["check"]["id"],
        receipt_id=receipt["id"],
        lot_code="绞-超-02",
    )
    assert b["status"] == fx.SHADOW_STATUS

    from backend import skein_flow

    with pytest.raises(Exception) as exc:
        skein_flow.promote_bin(conn, b["id"], "reeler")
    assert "湿度" in str(exc.value), f"应因湿度回执未达标而拒抬正式栏：{exc.value}"
    assert len(fx.formal_lots(conn)) == before, "超标不得增正式入仓栏"


def test_compliant_staging_keeps_formal_column_untouched(conn):
    """达标回执可入影子匣，但正式入仓栏在升正前零改。"""
    good = fx.build_formal_check(conn)
    receipt = fx.add_receipt(
        conn, receipt_code="回-达-03", humidity_pct=fx.COMPLIANT_PCT, lot_code="绞-达-03"
    )
    before = len(fx.formal_lots(conn))
    b = fx.add_bin(
        conn,
        bin_code="匣-达-03",
        check_id=good["check"]["id"],
        receipt_id=receipt["id"],
        lot_code="绞-达-03",
    )
    assert b["status"] == fx.SHADOW_STATUS
    assert len(fx.formal_lots(conn)) == before, "影子匣暂存不得改正式入仓栏"


def test_receipt_must_be_compliant_at_promotion_instant(conn):
    """升正按回执校验：即便入库后回执数值被篡改，也不得抬正式栏。"""
    good = fx.build_formal_check(conn)
    receipt = fx.add_receipt(
        conn, receipt_code="回-篡-04", humidity_pct=fx.COMPLIANT_PCT, lot_code="绞-篡-04"
    )
    before = len(fx.formal_lots(conn))
    b = fx.add_bin(
        conn,
        bin_code="匣-篡-04",
        check_id=good["check"]["id"],
        receipt_id=receipt["id"],
        lot_code="绞-篡-04",
    )
    conn.execute(
        "UPDATE humidity_receipts SET humidity_pct=?, humidity_ok=0 WHERE id=?",
        (fx.OVER_LIMIT_PCT, receipt["id"]),
    )
    conn.commit()
    from backend import skein_flow

    with pytest.raises(Exception) as exc:
        skein_flow.promote_bin(conn, b["id"], "reeler")
    assert "湿度" in str(exc.value)
    assert len(fx.formal_lots(conn)) == before, "升正失败正式栏不得增行"


def test_direct_formal_write_is_refused_for_receipt_tracked_lot(conn):
    """同一丝绞号已落湿度回执：绕开影子匣直写正式栏必须被拒。"""
    good = fx.build_formal_check(conn)
    fx.add_receipt(
        conn, receipt_code="回-直-06", humidity_pct=fx.COMPLIANT_PCT, lot_code="绞-直-06"
    )
    before = len(fx.formal_lots(conn))
    from backend import skein_flow

    with pytest.raises(Exception) as exc:
        skein_flow.store_skein(
            conn,
            lot_code="绞-直-06",
            check_id=good["check"]["id"],
            gross_kg=12.5,
            net_kg=12.0,
            remaining_m=3000.0,
            warehouse_slot="南缫-03-上",
            actor="reeler",
        )
    assert "影子入仓匣" in str(exc.value), f"须引导走影子匣升正：{exc.value}"
    assert len(fx.formal_lots(conn)) == before, "直写被拒后正式栏必须零增"


def test_promotion_is_atomic_writes_bin_and_lot_together(conn):
    """乙路径升正：影子匣抬正与正式丝绞同事务，二者同时可见。"""
    good = fx.build_formal_check(conn)
    receipt = fx.add_receipt(
        conn, receipt_code="回-原-05", humidity_pct=fx.COMPLIANT_PCT, lot_code="绞-原-05"
    )
    b = fx.add_bin(
        conn,
        bin_code="匣-原-05",
        check_id=good["check"]["id"],
        receipt_id=receipt["id"],
        lot_code="绞-原-05",
    )
    from backend import skein_flow, store

    lot = skein_flow.promote_bin(conn, b["id"], "reeler")
    assert lot["status"] == fx.FORMAL_STATUS
    bin_row = store.fetchone(conn, "SELECT * FROM skein_bins WHERE id=?", (b["id"],))
    assert bin_row["status"] == fx.FORMAL_STATUS
    assert bin_row["promoted_lot_id"] == lot["id"]
    assert len(fx.formal_lots(conn)) == 1
