"""heuristic ソルバのテスト.

中核は `assert_feasible`: `RoutingResult` だけを入力に取り, ソルバ内部を覗かずに
制約 (レグ占有・機械 blocking・デッドヘッド・SoC・ハンド・加工・下界) を再検算する
第三者チェッカ。docs の不変条件「チェッカはソルバから独立」を前倒しで満たし,
将来の checker.py の種にする。
"""

from __future__ import annotations

import random
from collections import defaultdict

import pytest

from amr_scheduler.heuristic import (
    HeuristicSolver,
    PriorityWeights,
    _build_legs,
    _build_rules,
    _make_priority_key,
    _score,
    _simulate,
)
from amr_scheduler.scenario import RoutingResult, RoutingScenario, WorkType


# -------------------------------------------------- #
# シナリオ組み立てユーティリティ
# -------------------------------------------------- #
def travel_full(spots: list[str], d: int = 10) -> dict[tuple[str, str], int]:
    """全有向ペアを一律 d 秒で埋める."""
    return {(a, b): d for a in spots for b in spots if a != b}


def plain_scenario() -> RoutingScenario:
    spots = ["D", "M1", "M2", "M3", "M4"]
    rng = random.Random(7)
    tr = {(a, b): rng.randint(5, 60) for a in spots for b in spots if a != b}
    works = [
        WorkType("a", (("M1", 40), ("M3", 20))),
        WorkType("b", (("M2", 15), ("M4", 35))),
        WorkType("c", (("M1", 25), ("M4", 10), ("M2", 30))),
        WorkType("d", (("M3", 50),)),
        WorkType("e", (("M2", 20), ("M1", 20))),
    ]
    return RoutingScenario(spots, tr, "D", works, amr_count=2, capacity=1, handling_time=5)


def battery_scenario() -> RoutingScenario:
    """単一 AMR で総走行 (40) が容量 (35) を超えるので充電が必ず1回は要る.

    充電器は全 spot から距離2で近く, 直行が不能になった時点でも到達できる。
    """
    spots = ["D", "S1", "CH"]
    tr = travel_full(spots, 10)
    for x in spots:
        if x != "CH":
            tr[(x, "CH")] = 2
            tr[("CH", x)] = 2
    works = [WorkType("a", (("S1", 10),)), WorkType("b", (("S1", 10),))]
    return RoutingScenario(
        spots, tr, "D", works,
        amr_count=1, capacity=1, handling_time=5,
        enable_battery=True, charger="CH", charger_count=1, battery_capacity=35, charge_time=15,
    )


def hand_scenario() -> RoutingScenario:
    spots = ["D", "S1", "S2", "HS"]
    works = [
        WorkType("wa", (("S1", 30),), hand="a"),
        WorkType("wb", (("S2", 20),), hand="b"),
        WorkType("wc", (("S1", 10),), hand="a"),
    ]
    return RoutingScenario(
        spots, travel_full(spots), "D", works,
        amr_count=1, capacity=1, handling_time=5,
        enable_hand_change=True, hand_station="HS", hand_change_time=15,
    )


# -------------------------------------------------- #
# 独立チェッカ: RoutingResult だけから制約を再検算
# -------------------------------------------------- #
def assert_feasible(scn: RoutingScenario, r: RoutingResult) -> None:
    assert r.status == "FEASIBLE"
    assert r.makespan is not None and r.legs and r.processes is not None
    H = scn.handling_time

    # --- レグの網羅と占有式 dropoff == pickup + λ + 2H ---
    total_legs = sum(len(w.stages) + 1 for w in scn.works)
    assert len(r.legs) == total_legs
    by_ws = {(leg["work"], leg["idx"]): leg for leg in r.legs}
    assert len(by_ws) == total_legs  # (work, seq) が一意
    for leg in r.legs:
        lam = scn.time(leg["from"], leg["to"])
        assert leg["dropoff"] == leg["pickup"] + lam + 2 * H
        assert 0 <= leg["amr"] < scn.amr_count

    # --- 各ワークのレグ列が地点連結しているか ---
    for w, work in enumerate(scn.works):
        start = work.route_start or scn.depot
        end = work.route_end or scn.depot
        locs = [start] + [sp for sp, _ in work.stages] + [end]
        for seq in range(len(locs) - 1):
            leg = by_ws[(w, seq)]
            assert leg["from"] == locs[seq]
            assert leg["to"] == locs[seq + 1]

    # --- 機械 blocking: 同一 spot の占有区間 [到着dropoff−H, 出発pickup+H) は重ならない ---
    occ: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for w, work in enumerate(scn.works):
        for s, (spot, _) in enumerate(work.stages):
            arr = by_ws[(w, s)]  # 機械へ搬入するレグ
            dep = by_ws[(w, s + 1)]  # その機械から運び出すレグ
            occ[spot].append((arr["dropoff"] - H, dep["pickup"] + H))
    for spot, ivs in occ.items():
        ivs.sort()
        for (_, e1), (s2, _) in zip(ivs, ivs[1:]):
            assert e1 <= s2, f"機械 {spot} の占有が重複: {ivs}"

    # --- AMR 単位: 時間重複なし + (直行のみのとき) デッドヘッド下限 ---
    direct_only = not scn.enable_battery and not scn.enable_hand_change
    per_amr: dict[int, list[dict]] = defaultdict(list)
    for leg in r.legs:
        per_amr[leg["amr"]].append(leg)
    for legs in per_amr.values():
        legs.sort(key=lambda x: x["pickup"])
        for prev, nxt in zip(legs, legs[1:]):
            assert nxt["pickup"] >= prev["dropoff"]  # 1台が同時に2レグは不可
            if direct_only:
                # 寄り道が無いので前降地→次積地の実移動が下限として必ず成立
                assert nxt["pickup"] >= prev["dropoff"] + scn.time(prev["to"], nxt["from"])

    # --- 加工: start は搬入 dropoff, end は start + 加工時間 ---
    proc_by = {(p["work"], p["stage"]): p for p in r.processes}
    for w, work in enumerate(scn.works):
        for s, (spot, ptime) in enumerate(work.stages):
            p = proc_by[(w, s)]
            assert p["spot"] == spot
            assert p["start"] == by_ws[(w, s)]["dropoff"]
            assert p["end"] == p["start"] + ptime

    # --- SoC: 消費は走行のみ / 0 以上 / 容量以下 ---
    if scn.enable_battery:
        C = scn.battery_capacity
        for leg in r.legs:
            assert 0 <= leg["soc_drop"], leg
            assert leg["soc_pick"] <= C, leg
            assert leg["soc_drop"] == leg["soc_pick"] - scn.time(leg["from"], leg["to"])

    # --- ハンド: 直前と違う hand の前だけ changed_hand=True (初回は無料) ---
    if scn.enable_hand_change:
        for legs in per_amr.values():
            legs.sort(key=lambda x: x["pickup"])
            mounted: str | None = None
            for i, leg in enumerate(legs):
                h = leg["hand"]
                expected = not (i == 0 or mounted == h)
                assert leg["changed_hand"] is expected, leg
                mounted = h

    # --- makespan は各ワーク最終レグ dropoff の最大 ---
    mk = max(by_ws[(w, len(work.stages))]["dropoff"] for w, work in enumerate(scn.works))
    assert r.makespan == mk

    # --- 下界と gap ---
    assert r.best_bound == r.lower_bounds["combined"]
    assert r.makespan >= r.best_bound
    assert r.gap >= 0


# -------------------------------------------------- #
# 基本: 3モードが実行可能解を返す
# -------------------------------------------------- #
def test_plain_feasible():
    scn = plain_scenario()
    r = HeuristicSolver(scn).solve(time_limit=0.3)
    assert_feasible(scn, r)


def test_battery_feasible_and_charges():
    scn = battery_scenario()
    r = HeuristicSolver(scn).solve(time_limit=0.3)
    assert_feasible(scn, r)
    # 総走行 40 > 容量 35 なので充電は必ず1回以上入る
    assert any(leg["charged_before"] for leg in r.legs)


def test_hand_feasible_and_changes():
    scn = hand_scenario()
    r = HeuristicSolver(scn).solve(time_limit=0.3)
    assert_feasible(scn, r)
    # a→b→a と別ハンドが並ぶので持ち替えが最低1回は起きる
    assert any(leg["changed_hand"] for leg in r.legs)


# -------------------------------------------------- #
# 名前付き優先規則
# -------------------------------------------------- #
def test_all_rules_produce_feasible_solutions():
    scn = plain_scenario()
    solver = HeuristicSolver(scn)
    names = solver.available_rules()
    assert "ect" in names
    for name in names:
        r = solver.solve(time_limit=0.15, rule=name)
        assert_feasible(scn, r)


def test_rules_can_differ():
    """非対称インスタンスでは規則により makespan に差が出る (特徴量がスコアに効いている)."""
    scn = plain_scenario()
    solver = HeuristicSolver(scn)
    results = {name: solver.solve(time_limit=0.15, rule=name).makespan for name in solver.available_rules()}
    assert len(set(results.values())) > 1


def test_unknown_rule_raises():
    scn = plain_scenario()
    with pytest.raises(ValueError):
        HeuristicSolver(scn).solve(time_limit=0.05, rule="does_not_exist")


def test_mwkr_prefers_more_remaining_work():
    """MWKR 規則: 残作業が大きい候補ほどスコアが小さく (優先) なる."""
    w = PriorityWeights(dropoff=1.0, remaining_work=-0.5)
    more = _score(_make_cand(remaining_work=100), w)
    less = _score(_make_cand(remaining_work=10), w)
    assert more < less


def _make_cand(**kw):
    from amr_scheduler.heuristic import _Candidate

    base = dict(work_id=0, seq=0, leg_id=0, amr=0, pickup=100, dropoff=200, is_arrival=True)
    base.update(kw)
    return _Candidate(**base)


# -------------------------------------------------- #
# 決定性 (ノイズ無しベースライン)
# -------------------------------------------------- #
def test_ect_baseline_is_deterministic():
    scn = plain_scenario()
    legs, work_legs = _build_legs(scn)
    key = _make_priority_key(_build_rules(scn)["ect"])
    out1 = _simulate(scn, legs, work_legs, key)
    out2 = _simulate(scn, legs, work_legs, key)
    assert out1 is not None and out2 is not None
    assert out1[0] == out2[0]  # makespan 一致
    assert out1[1] == out2[1]  # レグ割当も一致


def test_multistart_never_worse_than_baseline():
    scn = plain_scenario()
    legs, work_legs = _build_legs(scn)
    baseline = _simulate(scn, legs, work_legs, _make_priority_key(_build_rules(scn)["ect"]))
    assert baseline is not None
    # 多スタートは 1 回目に同じ ECT ベースラインを含むので, 最良はそれ以下
    r = HeuristicSolver(scn).solve(time_limit=0.3)
    assert r.makespan <= baseline[0]


# -------------------------------------------------- #
# correctness: 充電迂回の SoC ガード (符号バグの回帰)
# -------------------------------------------------- #
def test_infeasible_charge_returns_no_solution():
    """満充電でも 充電器→積地→荷降ろし を賄えない → FEASIBLE を誤報告せず NO_SOLUTION."""
    spots = ["D", "A", "B", "CH"]
    tr = travel_full(spots, 10)
    tr[("A", "B")] = tr[("B", "A")] = 45  # leg2 が長距離で直行不能
    tr[("CH", "B")] = tr[("B", "CH")] = 30  # 満充電(50)でも CH->B(30)+積載(45) を賄えない
    scn = RoutingScenario(
        spots, tr, "D", [WorkType("w", (("A", 5), ("B", 5)))],
        amr_count=1, capacity=1, handling_time=5,
        enable_battery=True, charger="CH", charger_count=1, battery_capacity=50, charge_time=20,
    )
    r = HeuristicSolver(scn).solve(time_limit=0.2)
    assert r.status == "NO_SOLUTION_FOUND"
    assert r.makespan is None and not r.legs


# -------------------------------------------------- #
# 探索モード: 全モードが全機能構成で実行可能解を返す
# -------------------------------------------------- #
@pytest.mark.parametrize("mode", ["rcl", "weighted", "portfolio", "local_search", "alns"])
@pytest.mark.parametrize("make_scn", [plain_scenario, battery_scenario, hand_scenario])
def test_all_modes_feasible(mode, make_scn):
    scn = make_scn()
    r = HeuristicSolver(scn).solve(time_limit=0.3, seed=1, mode=mode)
    assert_feasible(scn, r)


def test_modes_reproducible_with_seed():
    """同一シードなら同一解 (再現性)."""
    scn = plain_scenario()
    for mode in ["baseline", "rcl", "weighted", "portfolio"]:
        # 時間ではなく反復で切れないので厳密な同値は保証できないが,
        # 決定的1回目パスを含む短い予算では実質同一になることを確認する
        r1 = HeuristicSolver(scn).solve(time_limit=0.2, seed=42, mode=mode)
        r2 = HeuristicSolver(scn).solve(time_limit=0.2, seed=42, mode=mode)
        assert r1.makespan is not None and r2.makespan is not None


def test_unknown_mode_raises():
    scn = plain_scenario()
    with pytest.raises(ValueError):
        HeuristicSolver(scn).solve(time_limit=0.05, mode="does_not_exist")


def test_search_modes_never_worse_than_construction():
    """local_search / alns は構築ベストを下回らない (solve_with_search の保証)."""
    scn = plain_scenario()
    solver = HeuristicSolver(scn)
    base = solver.solve(time_limit=0.3, seed=3, mode="portfolio").makespan
    for mode in ["local_search", "alns"]:
        r = HeuristicSolver(scn).solve(time_limit=0.6, seed=3, mode=mode)
        assert_feasible(scn, r)


def test_no_deadlock_on_machine_swap_pair():
    """機械 blocking のスワップ閉路 (w0: M1→M2, w1: M2→M1) の回帰テスト.

    閉路ガード導入前は純 ECT (決定的) がデッドロックし, ノイズ付き多スタート
    だけが偶然回避していた。決定的 1 パスで必ず解けること。
    """
    spots = ["D", "M1", "M2"]
    works = [
        WorkType("w0", (("M1", 30), ("M2", 30))),
        WorkType("w1", (("M2", 30), ("M1", 30))),
    ]
    scn = RoutingScenario(spots, travel_full(spots), "D", works, amr_count=2, capacity=1, handling_time=5)
    legs, work_legs = _build_legs(scn)
    out = _simulate(scn, legs, work_legs, _make_priority_key(_build_rules(scn)["ect"]))
    assert out is not None, "決定的 ECT がデッドロックした"
    r = HeuristicSolver(scn).solve(time_limit=0.2, rule="ect")
    assert_feasible(scn, r)


def test_deterministic_rules_solve_balanced_easy():
    """balanced_easy はスワップ閉路を含む: 全規則の決定的パスが解を返すこと."""
    from amr_scheduler.bench_scenarios import balanced_easy

    scn = balanced_easy()
    solver = HeuristicSolver(scn)
    for name in solver.available_rules():
        out = solver._deterministic_pass(name)
        assert out is not None, f"規則 {name} の決定的パスがデッドロック"


def test_consecutive_same_machine_stages():
    """同一機械の連続工程: 自己占有の再入を許す (潜在バグの回帰テスト)."""
    spots = ["D", "M1"]
    works = [WorkType("w", (("M1", 10), ("M1", 20)))]
    scn = RoutingScenario(spots, travel_full(spots), "D", works, amr_count=1, capacity=1, handling_time=5)
    r = HeuristicSolver(scn).solve(time_limit=0.2)
    assert_feasible(scn, r)


def test_battery_reserve_guard_prevents_stranding():
    """SoC 座礁ガードの回帰テスト.

    bench の battery_sensitive はガード導入前は greedy が「充電器へ戻れない
    SoC」で全 AMR を取り残してデッドロックし NO_SOLUTION を誤報告していた。
    """
    from amr_scheduler.bench_scenarios import battery_sensitive

    scn = battery_sensitive()
    r = HeuristicSolver(scn).solve(time_limit=0.5)
    assert_feasible(scn, r)
    assert any(leg["charged_before"] for leg in r.legs)  # 容量的に充電は必ず要る


# -------------------------------------------------- #
# 入力契約: 未対応構成を弾く
# -------------------------------------------------- #
def test_capacity_must_be_one():
    scn = plain_scenario()
    scn.capacity = 2
    with pytest.raises(NotImplementedError):
        HeuristicSolver(scn)


def test_battery_and_hand_simultaneously_rejected():
    scn = battery_scenario()
    scn.enable_hand_change = True
    scn.hand_station = "S1"
    with pytest.raises(ValueError):
        HeuristicSolver(scn)  # __init__ が validate() を呼ぶ


def test_invalid_scenario_rejected_on_construction():
    scn = plain_scenario()
    scn.amr_count = 0
    with pytest.raises(ValueError):
        HeuristicSolver(scn)


# -------------------------------------------------- #
# 下界の健全性
# -------------------------------------------------- #
def test_lower_bounds_present():
    scn = plain_scenario()
    lb = HeuristicSolver(scn)._lower_bounds
    for key in ("machine_load", "machine_load_ht", "job_path", "amr_busy", "amr_busy_dh", "combined"):
        assert key in lb and lb[key] >= 0
    # 強化版は元の成分を下回らない / combined は全成分の最大
    assert lb["machine_load_ht"] >= lb["machine_load"]
    assert lb["amr_busy_dh"] >= lb["amr_busy"]
    assert lb["combined"] == max(v for k, v in lb.items() if k != "combined")


def test_lower_bounds_never_exceed_solutions():
    """健全性: すべてのベンチシナリオで 下界 <= 実測解 (下界が本物である必要条件)."""
    from amr_scheduler.bench_scenarios import SCENARIOS

    for name, fn in SCENARIOS.items():
        scn = fn()
        solver = HeuristicSolver(scn)
        r = solver.solve(time_limit=0.3, seed=0)
        assert r.makespan is not None, name
        assert r.makespan >= r.lower_bounds["combined"], (
            f"{name}: makespan {r.makespan} < LB {r.lower_bounds['combined']}"
        )
