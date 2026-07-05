"""metrics / diagnostics のテスト (RoutingResult だけから再計算する側の検証)."""

from __future__ import annotations

import pytest

from amr_scheduler.diagnostics import compare, critical_chain, explain
from amr_scheduler.heuristic import HeuristicSolver
from amr_scheduler.metrics import compute_metrics
from test_heuristic import battery_scenario, hand_scenario, plain_scenario


@pytest.mark.parametrize("make_scn", [plain_scenario, battery_scenario, hand_scenario])
def test_metrics_sane(make_scn):
    scn = make_scn()
    r = HeuristicSolver(scn).solve(time_limit=0.3)
    m = compute_metrics(scn, r)
    assert m is not None
    assert m["deadhead_total"] >= 0
    assert m["amr_wait_total"] >= 0  # 待ちが負なら遷移の再計算が壊れている
    assert 0.0 <= m["deadhead_ratio"] <= 1.0
    assert 0.0 < m["amr_utilization"] <= 1.0
    assert 0.0 <= m["machine_util_max"] <= 1.0
    assert m["machine_hold_total"] >= 0
    if scn.enable_battery:
        assert m["charge_count"] == sum(1 for lg in r.legs if lg.get("charged_before"))
    if scn.enable_hand_change:
        assert m["hand_change_count"] == sum(1 for lg in r.legs if lg.get("changed_hand"))


def test_metrics_none_when_no_solution():
    scn = plain_scenario()
    from amr_scheduler.scenario import RoutingResult

    assert compute_metrics(scn, RoutingResult("NO_SOLUTION_FOUND", None, None, None, 0.1)) is None


@pytest.mark.parametrize("make_scn", [plain_scenario, battery_scenario, hand_scenario])
def test_critical_chain_traces_to_origin(make_scn):
    """チェーンは makespan レグから始まり, 各要素の束縛が既知種別で, 有限長で止まる."""
    scn = make_scn()
    r = HeuristicSolver(scn).solve(time_limit=0.3)
    chain = critical_chain(scn, r)
    assert chain, "チェーンが空"
    # 先頭は makespan を決めた最終レグ
    assert any(lg["leg"] == chain[0]["leg"] and lg["dropoff"] == r.makespan for lg in r.legs)
    kinds = {e["bound"] for e in chain}
    assert kinds <= {"amr", "job", "machine", "start", "slack"}
    # 終端は起点系 (start) か余裕 (slack) で切れる
    assert chain[-1]["bound"] in ("start", "slack")


def test_explain_and_compare_run():
    scn = plain_scenario()
    solver = HeuristicSolver(scn)
    r1 = solver.solve(time_limit=0.1, rule="ect")
    r2 = solver.solve(time_limit=0.5)
    e = explain(scn, r1)
    assert e["chain_length"] == len(e["chain"]) > 0
    text = compare(scn, r1, r2)
    assert "makespan" in text and "空走" in text
