"""sr_f13 乙路径红灯：丝绞发运页把超标刷成「可入」假绿。

乙口径：影子入仓匣暂存，正式入仓栏升正前零改，确认后原子升正。
发运页与总览页都不得把未达标回执渲染成可入绿标，也不得借总览绿灯代放。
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


def _bin_state(conn, bin_code: str) -> dict:
    from backend import store

    row = store.fetchone(conn, "SELECT * FROM skein_bins WHERE bin_code=?", (bin_code,))
    assert row, f"影子匣 {bin_code} 应已落库"
    return row


def test_shipping_board_never_paints_over_limit_bin_green(conn):
    """发运板逐匣给出可入判定：超限匣必须 blocked 且原因含湿度。"""
    good = fx.build_formal_check(conn)
    receipt = fx.add_receipt(
        conn, receipt_code="回-假绿-01", humidity_pct=fx.OVER_LIMIT_PCT, lot_code="绞-假绿-01"
    )
    # 超标仍许影子待入（乙口径），但一旦入了匣就绝不可判可入
    fx.add_bin(
        conn,
        bin_code="匣-假绿-01",
        check_id=good["check"]["id"],
        receipt_id=receipt["id"],
        lot_code="绞-假绿-01",
    )

    from backend import skein_flow

    board = skein_flow.shipping_board(conn)
    row = next(r for r in board["rows"] if r["bin_code"] == "匣-假绿-01")
    assert row["can_promote"] is False
    assert "湿度" in row["block_reason"]


def test_dashboard_does_not_count_shadow_bins_as_in_stock(conn):
    """总览「在库丝绞」只许计正式栏；影子匣不得借绿灯代放。"""
    good = fx.build_formal_check(conn)
    receipt = fx.add_receipt(
        conn, receipt_code="回-总览-02", humidity_pct=fx.COMPLIANT_PCT, lot_code="绞-总览-02"
    )
    fx.add_bin(
        conn,
        bin_code="匣-总览-02",
        check_id=good["check"]["id"],
        receipt_id=receipt["id"],
        lot_code="绞-总览-02",
    )
    from backend import reports

    dash = reports.dashboard(conn)
    assert dash["skein"]["in_stock"] == 0
    assert dash["skein"]["shadow_pending"] == 1
    assert dash["skein"]["blocked_over_limit"] == 0


def test_skein_page_renders_blocked_state_not_fake_green():
    """发运页源码须显示「未达标禁止升正」的阻挡态，不得把超限行染绿。"""
    from pathlib import Path

    src = Path("frontend/skein.html").read_text(encoding="utf-8")
    assert "湿度未达标" in src
    assert "can_promote" in src
    assert "badge ok" not in src.split("湿度未达标")[1][:200]


def test_over_limit_bin_visible_on_shipping_page_as_blocked(conn):
    """发运页数据面：超限匣在列表可见但 blocked，库位不显示为空闲可入。"""
    good = fx.build_formal_check(conn)
    receipt = fx.add_receipt(
        conn, receipt_code="回-阻挡-03", humidity_pct=fx.OVER_LIMIT_PCT, lot_code="绞-阻挡-03"
    )
    fx.add_bin(
        conn,
        bin_code="匣-阻挡-03",
        check_id=good["check"]["id"],
        receipt_id=receipt["id"],
        lot_code="绞-阻挡-03",
    )
    from backend import reports

    dash = reports.dashboard(conn)
    assert "南缫-03-上" not in dash["warehouse_slots_free"]
    assert dash["skein"]["blocked_over_limit"] == 1
