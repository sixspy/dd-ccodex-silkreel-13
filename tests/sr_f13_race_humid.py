"""sr_f13 争用红灯：湿度入仓锁双成必红。

两人同论一匣升正，锁只许一胜；双成都须判红。
并发脚本 race_sr_f13_humid 走进程级双请求，本组走线程级直连服务。
"""
from __future__ import annotations

import threading

import pytest

import support_sr13 as fx


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("SILKREEL_DB", str(tmp_path / "sr13.db"))
    conn = fx.fresh_db(tmp_path / "sr13.db")
    yield conn
    conn.close()


def _compliant_bin(conn, *, bin_code: str = "匣-争-01", lot_code: str = "绞-争-01"):
    good = fx.build_formal_check(conn)
    receipt = fx.add_receipt(
        conn, receipt_code="回-争-" + bin_code[-2:], humidity_pct=fx.COMPLIANT_PCT, lot_code=lot_code
    )
    b = fx.add_bin(
        conn,
        bin_code=bin_code,
        check_id=good["check"]["id"],
        receipt_id=receipt["id"],
        lot_code=lot_code,
    )
    return good, b


def test_double_promotion_must_be_red(conn):
    """两工位同抬一匣：恰一胜一败，双成即红。"""
    from backend import skein_flow

    _, b = _compliant_bin(conn)
    outcomes = []

    def grab(actor: str):
        try:
            lot = skein_flow.promote_bin(conn, b["id"], actor)
            outcomes.append(("won", actor, lot["id"]))
        except Exception as exc:  # 任何拒写都算落败
            outcomes.append(("lost", actor, str(exc)))

    t1 = threading.Thread(target=grab, args=("reeler",))
    t2 = threading.Thread(target=grab, args=("viewer写位",))
    t1.start(); t2.start(); t1.join(); t2.join()

    wins = [o for o in outcomes if o[0] == "won"]
    assert len(wins) == 1, f"湿度入仓锁双成须红，实际结果：{outcomes}"
    assert len(fx.formal_lots(conn)) == 1, "双请求只许落一条正式丝绞"


def test_lock_trace_records_lost_actor(conn):
    """落败工位必须留痕迹，不得静默双写。"""
    from backend import skein_flow, store

    _, b = _compliant_bin(conn, bin_code="匣-争-02", lot_code="绞-争-02")
    skein_flow.promote_bin(conn, b["id"], "reeler")
    with pytest.raises(Exception):
        skein_flow.promote_bin(conn, b["id"], "viewer写位")
    traces = store.fetchall(
        conn,
        "SELECT * FROM mutex_traces WHERE lock_name=? ORDER BY id",
        (fx.LOCK_NAME,),
    )
    assert any(t["outcome"] == "won" for t in traces)
    assert any(t["outcome"] == "lost" for t in traces)


def test_lock_is_released_after_promotion(conn):
    """升正完成须释放湿度入仓锁，避免后续匣永久阻塞。"""
    from backend import skein_flow, store

    good, b1 = _compliant_bin(conn, bin_code="匣-争-03", lot_code="绞-争-03")
    receipt2 = fx.add_receipt(
        conn, receipt_code="回-争-04", humidity_pct=fx.COMPLIANT_PCT, lot_code="绞-争-04"
    )
    b2 = fx.add_bin(
        conn,
        bin_code="匣-争-04",
        check_id=good["check"]["id"],
        receipt_id=receipt2["id"],
        lot_code="绞-争-04",
    )
    skein_flow.promote_bin(conn, b1["id"], "reeler")
    held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (fx.LOCK_NAME,))
    assert held is None, "升正后锁应在库里释放"
    skein_flow.promote_bin(conn, b2["id"], "reeler")


def test_race_script_exists_and_exercises_lock():
    """并发双请求脚本须存在，且明确打湿度入仓锁。"""
    from pathlib import Path

    script = Path("scripts/race_sr_f13_humid.py")
    assert script.is_file(), "须提供并发双请求脚本 race_sr_f13_humid"
    body = script.read_text(encoding="utf-8")
    assert "湿度入仓锁" in body
    assert "promote" in body
