"""解の品質指標 (makespan 以外の説明変数) を RoutingResult から独立に算出する.

checker.py と同じ独立性方針: ソルバ内部を覗かず, `RoutingResult` の legs /
processes と `RoutingScenario` だけから再計算する。どのエンジンの解でも同じ
指標で比較できる。

指標の定義:
- deadhead_total: 各 AMR の「前レグ降地 → (寄り道) → 次レグ積地」の必要走行時間の合計.
  充電迂回 (charger 経由) / ハンド交換 (station 経由) の走行は含むが,
  充電時間 ct・持ち替え時間 hct は含まない (走行ではないので)。始発の
  depot → 初回積地も含む。
- deadhead_ratio: deadhead_total / (deadhead_total + loaded_drive_total)。
  「AMR の走行のうち空走が占める割合」。
- amr_wait_total: 各 AMR 遷移で「必要走行 + 充電/持ち替え時間」を差し引いても
  残る待ち時間の合計 (部品待ち・機械待ち・充電器の順番待ちを含む)。
- amr_utilization: Σ(λ + 2H) / (amr_count × makespan)。積載走行と荷役だけを
  「生産的」とみなした保守的な稼働率。
- machine_util_max / machine_util_mean: 各機械の Σ加工時間 / makespan。
- machine_hold_total: 加工完了後, 搬出レグの積込開始まで機械上で待った時間の
  合計 (機械 blocking の実害)。
- charge_count / hand_change_count: 充電・持ち替えの回数。
"""

from __future__ import annotations

from typing import Any, Optional

from .scenario import RoutingResult, RoutingScenario


def compute_metrics(scn: RoutingScenario, result: RoutingResult) -> Optional[dict[str, Any]]:
    """解の品質指標を dict で返す. 解なし (makespan=None) は None."""
    if result.makespan is None:
        return None
    ms = result.makespan
    H = scn.handling_time

    loaded_drive = 0
    handling = 0
    for lg in result.legs:
        loaded_drive += scn.time(lg["from"], lg["to"])
        handling += 2 * H

    # --- AMR 遷移の空走と待ち ---
    by_amr: dict[int, list[dict]] = {}
    for lg in result.legs:
        by_amr.setdefault(lg["amr"], []).append(lg)

    deadhead = 0
    wait = 0
    charge_count = 0
    hand_change_count = 0
    for lgs in by_amr.values():
        lgs.sort(key=lambda x: x["pickup"])
        first = lgs[0]
        travel0 = scn.time(scn.depot, first["from"])
        deadhead += travel0
        wait += first["pickup"] - travel0  # 始発は t=0 に depot 発とみなす
        for prev, cur in zip(lgs, lgs[1:]):
            service = 0
            if cur.get("charged_before") and scn.charger is not None:
                travel = scn.time(prev["to"], scn.charger) + scn.time(scn.charger, cur["from"])
                service = scn.charge_time
                charge_count += 1
            elif cur.get("changed_hand") and scn.hand_station is not None:
                travel = scn.time(prev["to"], scn.hand_station) + scn.time(scn.hand_station, cur["from"])
                service = scn.hand_change_time
                hand_change_count += 1
            else:
                travel = scn.time(prev["to"], cur["from"])
            deadhead += travel
            wait += cur["pickup"] - (prev["dropoff"] + travel + service)

    # --- 機械稼働と機械上の滞留 ---
    leg_by_wi = {(lg["work"], lg["idx"]): lg for lg in result.legs}
    machine_busy: dict[str, int] = {}
    machine_hold = 0
    for p in result.processes:
        machine_busy[p["spot"]] = machine_busy.get(p["spot"], 0) + (p["end"] - p["start"])
        dep = leg_by_wi.get((p["work"], p["stage"] + 1))
        if dep is not None:
            machine_hold += dep["pickup"] - p["end"]

    n_amr = scn.amr_count
    utils = [b / ms for b in machine_busy.values()] if ms > 0 and machine_busy else []
    return {
        "makespan": ms,
        "gap_to_lb": result.gap,
        "runtime_s": result.runtime_s,
        "loaded_drive_total": loaded_drive,
        "handling_total": handling,
        "deadhead_total": deadhead,
        "deadhead_ratio": deadhead / max(1, deadhead + loaded_drive),
        "amr_wait_total": wait,
        "amr_utilization": (loaded_drive + handling) / max(1, n_amr * ms),
        "machine_util_max": max(utils) if utils else 0.0,
        "machine_util_mean": sum(utils) / len(utils) if utils else 0.0,
        "machine_hold_total": machine_hold,
        "charge_count": charge_count,
        "hand_change_count": hand_change_count,
    }
