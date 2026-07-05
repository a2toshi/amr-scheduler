"""解の説明: 「なぜこの makespan になったか」を独立に再構成する.

checker / metrics と同じ独立性方針: RoutingResult の legs / processes と
RoutingScenario だけから, makespan を決めているクリティカルチェーン
(束縛の連鎖) を後ろ向きに辿る。

各レグの pickup は次の 3 つの max で決まる:
- amr  : 同一 AMR の直前レグ dropoff + 空走 (+充電/持ち替え)
- job  : 同一ワークの直前工程の加工完了 (ready)
- machine: 搬入先機械が空くのを待つ (前の占有ワークの搬出 + H から逆算)

pickup と一致する束縛を選んで前任レグへ遡ると, t=0 まで続く「詰まりの経路」
が得られる。チェーン上の時間内訳 (走行/荷役/加工/空走/待ち種別) を集計すれば
「makespan の何割が何に費やされたか」が説明できる。
"""

from __future__ import annotations

from typing import Any, Optional

from .scenario import RoutingResult, RoutingScenario


def _amr_bound_arrival(scn: RoutingScenario, prev: dict, cur: dict) -> int:
    """同一 AMR で prev の後に cur を運ぶときの積地到達時刻 (充電/持ち替え込み)."""
    if cur.get("charged_before") and scn.charger is not None:
        # 充電器の順番待ちは charge_arrival に折り込まれている
        arr = cur.get("charge_arrival")
        base = prev["dropoff"] + scn.time(prev["to"], scn.charger)
        start = arr if arr is not None else base
        return max(start, base) + scn.charge_time + scn.time(scn.charger, cur["from"])
    if cur.get("changed_hand") and scn.hand_station is not None:
        return (
            prev["dropoff"] + scn.time(prev["to"], scn.hand_station)
            + scn.hand_change_time + scn.time(scn.hand_station, cur["from"])
        )
    return prev["dropoff"] + scn.time(prev["to"], cur["from"])


def critical_chain(scn: RoutingScenario, result: RoutingResult) -> list[dict[str, Any]]:
    """makespan を決めた束縛の連鎖を後ろ向きに再構成する.

    返り値は最後尾 (makespan レグ) から t=0 側へ並ぶ要素のリスト:
      {"leg": leg_id, "work": w, "bound": "amr"|"job"|"machine"|"start", ...}
    """
    if result.makespan is None or not result.legs:
        return []
    H = scn.handling_time

    leg_by_wi = {(lg["work"], lg["idx"]): lg for lg in result.legs}
    proc_by = {(p["work"], p["stage"]): p for p in result.processes}
    by_amr: dict[int, list[dict]] = {}
    for lg in result.legs:
        by_amr.setdefault(lg["amr"], []).append(lg)
    for lgs in by_amr.values():
        lgs.sort(key=lambda x: x["pickup"])
    amr_prev: dict[int, Optional[dict]] = {}  # leg_id -> 同一AMRの直前レグ
    for lgs in by_amr.values():
        prev = None
        for lg in lgs:
            amr_prev[lg["leg"]] = prev
            prev = lg

    # 機械毎の占有列 (搬出レグの pickup 順)
    dep_by_spot: dict[str, list[dict]] = {}
    for (w, t), p in proc_by.items():
        dep = leg_by_wi.get((w, t + 1))
        if dep is not None:
            dep_by_spot.setdefault(p["spot"], []).append(dep)
    for deps in dep_by_spot.values():
        deps.sort(key=lambda x: x["pickup"])

    # makespan を決めた最終レグから遡る
    last = max(
        (leg_by_wi[(w, len(work.stages))] for w, work in enumerate(scn.works)),
        key=lambda lg: lg["dropoff"],
    )
    chain: list[dict[str, Any]] = []
    cur: Optional[dict] = last
    guard = 0
    while cur is not None and guard < len(result.legs) * 3 + 10:
        guard += 1
        w, s = cur["work"], cur["idx"]
        pickup = cur["pickup"]

        prev_amr = amr_prev.get(cur["leg"])
        amr_arr = _amr_bound_arrival(scn, prev_amr, cur) if prev_amr is not None else scn.time(scn.depot, cur["from"])
        ready = proc_by[(w, s - 1)]["end"] if s > 0 else 0

        # 機械 blocking の下限: 搬入先の直前占有ワークの搬出 pickup + 2H - λ - 2H
        machine_floor = 0
        blocker: Optional[dict] = None
        n_stages = len(scn.works[w].stages)
        if s < n_stages:  # 搬入レグ
            spot = cur["to"]
            lam = scn.time(cur["from"], cur["to"])
            for dep in dep_by_spot.get(spot, []):
                if dep["work"] == w and dep["idx"] == s + 1:
                    continue  # 自分自身の搬出
                floor = dep["pickup"] + H + H - lam - 2 * H  # mf + H - λ - 2H, mf = dep.pickup + H
                if floor <= pickup and floor > machine_floor:
                    machine_floor = floor
                    blocker = dep

        # pickup に一致する束縛を選ぶ (amr > job > machine の順で同値を裁定)
        if prev_amr is not None and pickup == amr_arr:
            bound, nxt = "amr", prev_amr
        elif s > 0 and pickup == ready:
            bound, nxt = "job", leg_by_wi[(w, s - 1)]
        elif blocker is not None and pickup == machine_floor:
            bound, nxt = "machine", blocker
        elif prev_amr is None and pickup == amr_arr:
            bound, nxt = "start", None  # 始発: depot からの移動で決まった
        else:
            bound, nxt = "slack", None  # どの束縛とも一致しない (ノイズ選択などの余裕)
        chain.append({"leg": cur["leg"], "work": w, "idx": s, "pickup": pickup, "bound": bound})
        cur = nxt
    return chain


def explain(scn: RoutingScenario, result: RoutingResult) -> dict[str, Any]:
    """makespan の説明サマリ: クリティカルチェーンと束縛種別の内訳."""
    chain = critical_chain(scn, result)
    counts: dict[str, int] = {}
    for e in chain:
        counts[e["bound"]] = counts.get(e["bound"], 0) + 1
    works = sorted({e["work"] for e in chain})
    return {
        "makespan": result.makespan,
        "chain_length": len(chain),
        "bound_counts": counts,  # amr: 搬送待ち連鎖 / job: 工程直列 / machine: 機械詰まり
        "critical_works": works,
        "critical_leg_ids": [e["leg"] for e in chain],
        "chain": chain,
    }


def critical_leg_ids(scn: RoutingScenario, result: RoutingResult) -> set[int]:
    """クリティカルチェーン上のレグ id 集合 (局所探索の焦点)."""
    return {e["leg"] for e in critical_chain(scn, result)}


def compare(scn: RoutingScenario, before: RoutingResult, after: RoutingResult) -> str:
    """改善前後の説明つき比較 (metrics 差分 + ボトルネック変化) を文字列で返す."""
    from .metrics import compute_metrics

    mb = compute_metrics(scn, before)
    ma = compute_metrics(scn, after)
    if mb is None or ma is None:
        return "比較不能 (どちらかが解なし)"
    eb = explain(scn, before)
    ea = explain(scn, after)
    lines = [
        f"makespan: {mb['makespan']} -> {ma['makespan']} "
        f"({(ma['makespan'] - mb['makespan']) / max(1, mb['makespan']):+.1%})",
        f"空走 (deadhead): {mb['deadhead_total']} -> {ma['deadhead_total']}",
        f"AMR 待ち合計: {mb['amr_wait_total']} -> {ma['amr_wait_total']}",
        f"機械上の滞留: {mb['machine_hold_total']} -> {ma['machine_hold_total']}",
        f"充電回数: {mb['charge_count']} -> {ma['charge_count']}",
        f"ハンド交換回数: {mb['hand_change_count']} -> {ma['hand_change_count']}",
        f"クリティカルチェーンの束縛内訳: {eb['bound_counts']} -> {ea['bound_counts']}",
        f"クリティカルワーク: {eb['critical_works']} -> {ea['critical_works']}",
    ]
    return "\n".join(lines)
