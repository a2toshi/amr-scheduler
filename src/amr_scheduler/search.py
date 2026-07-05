"""順序デコーダに基づく局所探索 (mode="local_search") と ALNS (mode="alns").

イベント駆動 greedy と探索を両立させるための表現:

- 遺伝子型 = レグの優先順位 (order: レグ id の並び) + AMR 希望割当 (amr_pref)。
- デコード = シミュレータの chooser を「順位最小の出現可能レグを選ぶ」に
  差し替えた 1 パス。候補生成が実行可能性 (機械 blocking / SoC / ハンド) を
  内包しているので, どんな順序も必ず実行可能解にデコードされる
  (デッドロック検出時は None → その近傍を棄却するだけ)。
- order に含まれないレグは「自由レグ」として, 最良固定レグより早く降ろせる
  すき間があればそこに ECT で挿入される (ALNS の repair はこれを使う)。

局所探索の近傍は diagnostics.critical_chain で得た「makespan を決めている
レグ集合」の周辺に絞る (無関係なレグを動かしても makespan は変わらないため)。
"""

from __future__ import annotations

import random
import time
from typing import TYPE_CHECKING, Optional

from .diagnostics import critical_chain
from .heuristic import _Candidate, _Simulator
from .scenario import RoutingResult

if TYPE_CHECKING:
    from .heuristic import HeuristicSolver

Output = tuple[int, list[dict], list[dict]]  # (makespan, legs, processes)


def _ect_key(c: _Candidate) -> tuple:
    return (c.dropoff, c.charge_before, c.pickup, c.amr)


def _decode(
    solver: "HeuristicSolver",
    order: list[int],
    amr_pref: dict[int, int],
) -> Optional[tuple[Output, list[int]]]:
    """順序 + AMR 希望をスケジュールへデコードする.

    返り値は (出力, 正規化された順序 = 実際の確定順)。デッドロックは None。
    """
    order_index = {lid: i for i, lid in enumerate(order)}

    def chooser(cands: list[_Candidate]) -> _Candidate:
        ranked_lid: Optional[int] = None
        ranked_rank = float("inf")
        free: list[_Candidate] = []
        for c in cands:
            r = order_index.get(c.leg_id)
            if r is None:
                free.append(c)
            elif r < ranked_rank:
                ranked_rank, ranked_lid = r, c.leg_id
        if ranked_lid is None:
            return min(free, key=_ect_key)  # 全部自由レグ → ECT
        pool = [c for c in cands if c.leg_id == ranked_lid]
        pref = amr_pref.get(ranked_lid)
        if pref is not None:
            pp = [c for c in pool if c.amr == pref]
            if pp:
                pool = pp
        fixed_best = min(pool, key=_ect_key)
        if free:
            free_best = min(free, key=_ect_key)
            if free_best.dropoff < fixed_best.dropoff:
                return free_best  # 自由レグをすき間に挿入 (repair)
        return fixed_best

    sim = _Simulator(solver.scenario, solver.legs, solver.work_legs)
    out = sim.run(chooser=chooser)
    if out is None:
        return None
    return out, [c.leg_id for c in sim.commit_order]


def _order_from_output(out: Output) -> tuple[list[int], dict[int, int]]:
    """既存スケジュールから順序 (pickup 順) と AMR 割当を抽出する."""
    legs_sorted = sorted(out[1], key=lambda lg: (lg["pickup"], lg["dropoff"], lg["leg"]))
    return [lg["leg"] for lg in legs_sorted], {lg["leg"]: lg["amr"] for lg in out[1]}


def _critical_ids(solver: "HeuristicSolver", out: Output) -> list[int]:
    """クリティカルチェーン上のレグ id (重複除去, 後ろ = makespan 側が先頭)."""
    r = RoutingResult("FEASIBLE", out[0], None, None, 0.0, legs=out[1], processes=out[2])
    seen: set[int] = set()
    ids: list[int] = []
    for e in critical_chain(solver.scenario, r):
        if e["leg"] not in seen:
            seen.add(e["leg"])
            ids.append(e["leg"])
    return ids


# -------------------------------------------------- #
# 近傍 (order のコピーを返す)
# -------------------------------------------------- #
def _move_swap(order: list[int], i: int, j: int) -> list[int]:
    new = list(order)
    new[i], new[j] = new[j], new[i]
    return new


def _move_shift_earlier(order: list[int], i: int, k: int) -> list[int]:
    new = list(order)
    lid = new.pop(i)
    new.insert(max(0, i - k), lid)
    return new


def _move_work_block_earlier(
    order: list[int], work_leg_ids: set[int], k: int
) -> list[int]:
    """あるワークの全レグを相対順を保ったまま k ポジション前へ寄せる."""
    positions = [i for i, lid in enumerate(order) if lid in work_leg_ids]
    new = [lid for lid in order if lid not in work_leg_ids]
    for p, lid in zip(positions, (order[i] for i in positions)):
        new.insert(max(0, p - k), lid)
    return new


# -------------------------------------------------- #
# 局所探索
# -------------------------------------------------- #
def _local_search(
    solver: "HeuristicSolver",
    start: Output,
    budget_end: float,
    rng: random.Random,
    log: bool,
) -> Output:
    """クリティカルチェーン周辺に絞った first-improvement 局所探索."""
    scn = solver.scenario
    n_amr = scn.amr_count
    work_leg_sets = [set(ids) for ids in solver.work_legs]

    cur = start
    order, amr_pref = _order_from_output(cur)
    dec = _decode(solver, order, amr_pref)
    if dec is not None and dec[0][0] <= cur[0]:
        cur, order = dec  # 正規化 (半アクティブ再生で同等以下になる)
    best = cur if cur[0] <= start[0] else start
    crit = _critical_ids(solver, cur)
    pos = {lid: i for i, lid in enumerate(order)}
    stall = 0
    iters = 0
    while time.perf_counter() < budget_end:
        iters += 1
        new_pref = amr_pref
        m = rng.random()
        if m < 0.25 and crit:  # swap: 臨界レグ × 任意レグ
            i = pos[rng.choice(crit)]
            j = rng.randrange(len(order))
            if i == j:
                continue
            new_order = _move_swap(order, i, j)
        elif m < 0.45 and crit:  # shift: 臨界レグを前へ
            i = pos[rng.choice(crit)]
            new_order = _move_shift_earlier(order, i, rng.randint(1, 6))
        elif m < 0.60 and crit:  # 臨界ワークのブロック前寄せ
            w = solver.legs[rng.choice(crit)].work_id
            new_order = _move_work_block_earlier(order, work_leg_sets[w], rng.randint(1, 4))
        elif m < 0.72 and n_amr > 1 and crit:  # relocate (レグ): 臨界レグの AMR を変える
            lid = rng.choice(crit)
            new_order = order
            new_pref = dict(amr_pref)
            new_pref[lid] = rng.randrange(n_amr)
        elif m < 0.90 and n_amr > 1 and crit:  # relocate (ワーク): 臨界ワークを丸ごと別 AMR へ
            # レグ単位では協調的な担当替え (例: 遠い一角を1台に専任させる) に
            # 到達できないため, ワークの全レグの希望 AMR を一括で変える
            w = solver.legs[rng.choice(crit)].work_id
            a = rng.randrange(n_amr)
            new_order = order
            new_pref = dict(amr_pref)
            for lid in work_leg_sets[w]:
                new_pref[lid] = a
        else:
            i, j = rng.randrange(len(order)), rng.randrange(len(order))
            if i == j:
                continue
            new_order = _move_swap(order, i, j)

        dec = _decode(solver, new_order, new_pref)
        if dec is None:
            continue
        out, norm_order = dec
        if out[0] < cur[0]:
            cur, order, amr_pref = out, norm_order, {lg["leg"]: lg["amr"] for lg in out[1]}
            pos = {lid: i for i, lid in enumerate(order)}
            crit = _critical_ids(solver, cur)
            stall = 0
            if cur[0] < best[0]:
                best = cur
                if log:
                    print(f"[search:ls] iter={iters} best={best[0]}")
        else:
            stall += 1
            if stall > 300:  # 停滞: 摂動して続行 (悪化受理のキック)
                for _ in range(3):
                    i, j = rng.randrange(len(order)), rng.randrange(len(order))
                    order = _move_swap(order, i, j)
                dec2 = _decode(solver, order, amr_pref)
                if dec2 is not None:
                    cur, order = dec2
                    amr_pref = {lg["leg"]: lg["amr"] for lg in cur[1]}
                    pos = {lid: i for i, lid in enumerate(order)}
                    crit = _critical_ids(solver, cur)
                stall = 0
    return best


# -------------------------------------------------- #
# ALNS (ruin-and-recreate + 適応的破壊オペレータ選択)
# -------------------------------------------------- #
def _alns(
    solver: "HeuristicSolver",
    start: Output,
    budget_end: float,
    rng: random.Random,
    log: bool,
) -> Output:
    scn = solver.scenario
    n_work = len(scn.works)
    work_leg_sets = [set(ids) for ids in solver.work_legs]

    cur = start
    order, amr_pref = _order_from_output(cur)
    best = cur

    def job_wait_by_work(out: Output) -> list[tuple[int, int]]:
        """ワーク毎の「工程完了から搬出までの待ち」合計 (悪い配置の指標)."""
        proc_end = {(p["work"], p["stage"]): p["end"] for p in out[2]}
        waits = [0] * n_work
        for lg in out[1]:
            key = (lg["work"], lg["idx"] - 1)
            if key in proc_end:
                waits[lg["work"]] += lg["pickup"] - proc_end[key]
        return sorted(enumerate(waits), key=lambda t: -t[1])

    ops = ["random_works", "worst_wait_works", "critical_works", "random_amr"]
    w_op = {op: 1.0 for op in ops}

    iters = 0
    while time.perf_counter() < budget_end:
        iters += 1
        # --- 破壊オペレータをルーレット選択 ---
        total = sum(w_op.values())
        r = rng.uniform(0, total)
        acc = 0.0
        op = ops[-1]
        for name in ops:
            acc += w_op[name]
            if r <= acc:
                op = name
                break

        d = rng.randint(1, max(1, min(3, n_work // 3)))
        removed: set[int] = set()
        if op == "random_works":
            for w in rng.sample(range(n_work), min(d, n_work)):
                removed |= work_leg_sets[w]
        elif op == "worst_wait_works":
            for w, _ in job_wait_by_work(cur)[:d]:
                removed |= work_leg_sets[w]
        elif op == "critical_works":
            crit_works = list({solver.legs[lid].work_id for lid in _critical_ids(solver, cur)})
            for w in (rng.sample(crit_works, min(d, len(crit_works))) if crit_works else []):
                removed |= work_leg_sets[w]
        else:  # random_amr: 1 台の担当レグを全部ほどく
            a = rng.randrange(scn.amr_count)
            removed |= {lg["leg"] for lg in cur[1] if lg["amr"] == a}
        if not removed:
            continue

        part_order = [lid for lid in order if lid not in removed]
        part_pref = {lid: a for lid, a in amr_pref.items() if lid not in removed}

        dec = _decode(solver, part_order, part_pref)  # 自由レグは ECT ですき間へ再挿入
        if dec is None:
            w_op[op] = max(0.2, w_op[op] * 0.995)
            continue
        out, norm_order = dec

        # --- 受理判定 (record-to-record: 少し悪くても確率的に受理) ---
        reward = 0.0
        if out[0] < best[0]:
            reward = 3.0
        elif out[0] < cur[0]:
            reward = 1.0
        elif out[0] <= cur[0] * 1.03 and rng.random() < 0.3:
            reward = 0.2
        else:
            w_op[op] = max(0.2, w_op[op] * 0.995)
            continue
        cur, order = out, norm_order
        amr_pref = {lg["leg"]: lg["amr"] for lg in out[1]}
        w_op[op] += reward
        if out[0] < best[0]:
            best = out
            if log:
                print(f"[search:alns] iter={iters} op={op} best={best[0]}")
    return best


# -------------------------------------------------- #
# エントリポイント (HeuristicSolver.solve から呼ばれる)
# -------------------------------------------------- #
def solve_with_search(
    solver: "HeuristicSolver",
    mode: str,
    budget: float,
    seed: int,
    log: bool,
    t0: float,
) -> Optional[Output]:
    """構築 (portfolio) と改善 (local_search / alns) をパルス交互に回す memetic 構成.

    改善近傍が効かないインスタンスでは多スタートの方が CPU 秒あたりの価値が
    高い (実測) ため, 改善に全残余予算を渡さず「構築パルス → ベスト解への
    改善パルス」を交互に繰り返し, 常にグローバルベストを共有する。これで
    どのインスタンスでも portfolio と同等以上になることが構造的に保証される
    (どのパルスもベストを悪化させない)。
    """
    rng = random.Random(seed)
    budget_end = t0 + budget
    pulse = max(0.2, budget * 0.15)  # 1 パルスの長さ

    # 初期構築 (予算の 20%)
    best = solver._run_portfolio(min(budget * 0.2, budget), seed, log, t0)
    if best is None:  # 構築失敗 → 残り予算も構築 (ノイズ多スタート) に注ぎ込む
        return solver._run_multistart(budget, seed, None, log, t0)

    improve = _local_search if mode == "local_search" else _alns
    pulse_id = 0
    while time.perf_counter() < budget_end:
        pulse_id += 1
        # --- 改善パルス: グローバルベストから ---
        imp_end = min(time.perf_counter() + pulse, budget_end)
        cand = improve(solver, best, imp_end, rng, log)
        if cand[0] < best[0]:
            best = cand
            if log:
                print(f"[search:{mode}] pulse={pulse_id} improve best={best[0]}")
        if time.perf_counter() >= budget_end:
            break
        # --- 構築パルス: 多スタートで多様化 (シードはパルス毎に変える) ---
        con_end = min(time.perf_counter() + pulse, budget_end)
        t_now = time.perf_counter()
        cand2 = solver._run_portfolio(con_end - t_now, seed + pulse_id, log, t_now)
        if cand2 is not None and cand2[0] < best[0]:
            best = cand2
            if log:
                print(f"[search:{mode}] pulse={pulse_id} construct best={best[0]}")
    return best
